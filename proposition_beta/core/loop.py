"""Boucle agentique Thought -> Code -> Observation (Section V.1 du sujet).

La boucle ne cree aucune de ses dependances : client LLM, bac a sable,
extracteur et gestionnaire de prompts lui sont injectes. Elle est donc
agnostique du benchmark, et testable avec de simples doublures.

Gestion des budgets durs (Section VI.1) — principe directeur : **on
contraint ce qui peut l'etre, on ne predit que le reste**.

================  ============  ==================================
Budget            Contraignable  Mecanisme
================  ============  ==================================
Temps             oui           ``asyncio.wait_for`` sur l'appel,
                                echeance absolue venue du processus
Tokens de sortie  oui           parametre ``max_tokens`` de requete,
                                avec reserve pour ``final_answer``
Tokens d'entree   non           prediction + elagage de l'historique
================  ============  ==================================

Une prediction ne protege de rien : elle est verifiee *entre* deux tours,
alors que le depassement se produit *pendant*. Elle n'est donc conservee
que la ou l'API n'offre aucun levier, c'est a dire sur l'entree.

Autres garanties :

- la boucle ne leve jamais d'exception metier ; tout echec devient un
  ``SolutionOutput`` avec ``error`` renseigne, car un crash pendant
  l'evaluation vaut un echec ;
- chaque anomalie est renvoyee au modele en observation plutot que
  d'interrompre la resolution ;
- le modele est prevenu quand il entame son dernier tour utile ;
- ``KeyboardInterrupt`` et ``SystemExit`` traversent la boucle sans etre
  captures, pour que l'appelant puisse nettoyer (conteneur Docker).
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, NamedTuple, Optional, Protocol

from pydantic import BaseModel, Field

from src.core.exceptions import AgentSmithException, CodeExtractionError
from src.core.extraction import CodeExtractor
from src.core.logger import get_logger
from src.models.models_private import ExecutionResult, LLMResponse
from src.models.models_public import SolutionOutput, StepMetrics
from proposition_beta.core.prompt import PromptManager

logger = get_logger(__name__)

#: Sequences d'arret : sans elles, beaucoup de modeles enchainent sur une
#: observation imaginaire au lieu d'attendre le resultat reel.
DEFAULT_STOP_SEQUENCES: List[str] = [
    "<end_code>",
    "</tool_call>",
    "\nObservation:",
]


class BenchmarkLimits(BaseModel):
    """Limites dures d'un benchmark (Section VI.1)."""

    max_iterations: int = Field(..., description="Iterations autorisees")
    max_input_tokens: int = Field(..., description="Tokens d'entree cumules")
    max_output_tokens: int = Field(..., description="Tokens de sortie cumul")
    max_total_seconds: float = Field(..., description="Temps mural total")
    max_output_tokens_per_step: int = Field(
        ...,
        description=(
            "Plafond envoye a l'API pour une reponse. Contraint la sortie "
            "au lieu de la predire, tokens de raisonnement compris"
        ),
    )
    final_answer_reserve_tokens: int = Field(
        ...,
        description=(
            "Tokens de sortie gardes pour que le dernier tour puisse "
            "encore appeler final_answer()"
        ),
    )
    history_window: int = Field(
        ...,
        description=(
            "Nombre d'echanges recents conserves integralement ; au dela "
            "les plus anciens sont elagues pour casser la croissance "
            "quadratique du cumul d'entree"
        ),
    )
    time_safety_margin: float = Field(
        default=15.0,
        description="Marge gardee pour ecrire solution.json et nettoyer",
    )
    llm_request_timeout: float = Field(
        ...,
        description=(
            "Plafond d'un appel au modele, impose par asyncio.wait_for. "
            "Appartient au benchmark et non au constructeur : une valeur "
            "generique contredit le budget total. 60 s sur les 120 s de "
            "MBPP declarerait qu'un seul appel peut consommer la moitie "
            "de la tache, et le planificateur en concluerait a juste titre "
            "qu'aucune iteration ne tient"
        ),
    )
    sandbox_timeout_seconds: float = Field(
        ...,
        description=(
            "Duree maximale d'une execution de code, a reserver dans le "
            "budget temps. Doit correspondre au "
            "max_execution_time_seconds de la SandboxConfig utilisee"
        ),
    )
    min_llm_timeout: float = Field(
        default=8.0,
        description=(
            "Plancher sous lequel on ne lance plus d'appel. Le temps "
            "restant peut autoriser une etape tout en ne laissant que "
            "quelques secondes au modele : l'appel expirerait, consommant "
            "le dernier tour pour rien. Mieux vaut s'arreter et soumettre "
            "le dernier code fonctionnel"
        ),
    )
    input_token_safety_ratio: float = Field(
        default=1.25,
        description=(
            "Facteur applique au cout d'entree de la derniere etape pour "
            "estimer la suivante. Ne s'applique qu'a l'entree : la taille "
            "d'une reponse ne croit pas avec l'historique, et la sortie "
            "est de toute facon contrainte par max_tokens"
        ),
    )

    @classmethod
    def mbpp(cls) -> "BenchmarkLimits":
        """Limites MBPP : 10 iterations, 6k/1.5k tokens, 120 s.

        Le plafond d'entree est le vrai facteur limitant : comme tout le
        contexte est renvoye a chaque appel, 6 000 tokens cumules sont
        atteints vers la cinquieme iteration, bien avant la dixieme.

        Les timeouts se deduisent du budget, pas l'inverse. 120 s pour 10
        iterations autorisees font 12 s par iteration en moyenne : un
        plafond d'appel de 20 s laisse de la marge aux tours difficiles
        sans rendre la premiere iteration infaisable. Cote bac a sable,
        une solution MBPP et ses tests s'executent en millisecondes ; 5 s
        couvrent largement une boucle accidentelle.
        """
        return cls(
            max_iterations=10,
            max_input_tokens=6_000,
            max_output_tokens=1_500,
            max_total_seconds=120.0,
            max_output_tokens_per_step=400,
            final_answer_reserve_tokens=150,
            history_window=3,
            time_safety_margin=10.0,
            llm_request_timeout=20.0,
            sandbox_timeout_seconds=5.0,
            min_llm_timeout=8.0,
        )

    @classmethod
    def swebench(cls) -> "BenchmarkLimits":
        """Limites SWE-bench : 30 iterations, 300k/10k tokens, 900 s.

        Ici le bac a sable execute de vraies suites de tests, d'ou les 30 s
        du sujet. Avec 45 s par appel, une etape coute au pire 75 s, soit
        une dizaine d'etapes dans les 900 s. ``max_iterations=30`` est donc
        un **plafond, pas un objectif** : les maxima du sujet ne peuvent pas
        etre atteints simultanement, et le temps est la contrainte qui
        mord la premiere.
        """
        return cls(
            max_iterations=30,
            max_input_tokens=300_000,
            max_output_tokens=10_000,
            max_total_seconds=900.0,
            max_output_tokens_per_step=1_200,
            final_answer_reserve_tokens=400,
            history_window=8,
            time_safety_margin=45.0,
            llm_request_timeout=45.0,
            sandbox_timeout_seconds=30.0,
            min_llm_timeout=15.0,
        )


class LLMClient(Protocol):
    """Contrat minimal attendu d'un client de modele."""

    async def generate(
        self,
        messages: List[Dict[str, Any]],
        stop_sequences: Optional[List[str]] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        """Produire une reponse a partir de l'historique de conversation."""
        ...


class Sandbox(Protocol):
    """Contrat minimal attendu d'un bac a sable."""

    def execute(self, code: str) -> ExecutionResult:
        """Executer du code et rendre un resultat observable."""
        ...


class _StepPlan(NamedTuple):
    """Decision prise avant une iteration, au vu des budgets restants."""

    stop_reason: Optional[str]
    last_chance: bool
    max_tokens: Optional[int]
    llm_timeout: Optional[float]


class AgentLoop:
    """Orchestrateur Thought -> Code -> Observation."""

    def __init__(
        self,
        llm: LLMClient,
        sandbox: Sandbox,
        extractor: CodeExtractor,
        prompt_manager: PromptManager,
        limits: Optional[BenchmarkLimits] = None,
        max_iterations: Optional[int] = None,
        stop_sequences: Optional[List[str]] = None,
        submit_last_code_on_failure: bool = True,
        sandbox_timeout_seconds: Optional[float] = None,
        llm_request_timeout: Optional[float] = None,
        prune_history: bool = True,
    ) -> None:
        """Injecter les collaborateurs et les budgets.

        Args:
            llm: Client de modele.
            sandbox: Bac a sable d'execution.
            extractor: Extracteur de code multi-formats.
            prompt_manager: Fabrique de prompts et d'observations.
            limits: Limites dures ; MBPP par defaut.
            max_iterations: Surcharge explicite du nombre d'iterations,
                comme l'exige le sujet (parametre configurable).
            stop_sequences: Sequences d'arret envoyees au modele.
            submit_last_code_on_failure: Soumettre le dernier code execute
                avec succes quand la boucle s'arrete sans ``final_answer``.
                ``success`` reste ``False`` : c'est une chance de plus de
                valider la tache, pas une affirmation.
            sandbox_timeout_seconds: Surcharge de la duree maximale d'une
                execution. Par defaut celle du benchmark ; a passer si la
                ``SandboxConfig`` reellement utilisee differe, car les deux
                valeurs doivent coincider.
            llm_request_timeout: Surcharge du plafond d'un appel au modele.
                Par defaut celui du benchmark ; doit correspondre au
                timeout HTTP du client.
            prune_history: Elaguer les echanges les plus anciens au dela
                de ``history_window``.
        """
        self.llm = llm
        self.sandbox = sandbox
        self.extractor = extractor
        self.prompt_manager = prompt_manager
        self.limits = limits or BenchmarkLimits.mbpp()
        if max_iterations is not None:
            self.limits.max_iterations = max_iterations
        self.stop_sequences = (
            stop_sequences
            if stop_sequences is not None
            else list(DEFAULT_STOP_SEQUENCES)
        )
        self.submit_last_code_on_failure = submit_last_code_on_failure
        # Les timeouts viennent du benchmark : une valeur generique
        # contredirait le budget total. Le constructeur ne sert qu'a
        # surcharger.
        self.sandbox_timeout_seconds = (
            sandbox_timeout_seconds
            if sandbox_timeout_seconds is not None
            else self.limits.sandbox_timeout_seconds
        )
        self.llm_request_timeout = (
            llm_request_timeout
            if llm_request_timeout is not None
            else self.limits.llm_request_timeout
        )
        self.prune_history = prune_history

    async def run(
        self,
        task_id: str,
        benchmark: str,
        user_prompt: str,
        started_at: float,
        tool_manual: str = "",
        sandbox_rules: str = "",
    ) -> SolutionOutput:
        """Derouler la boucle jusqu'a la reponse finale ou une limite.

        Args:
            task_id: Identifiant de la tache (MBPP ``task_id`` ou
                ``instance_id`` SWE-bench).
            benchmark: ``"mbpp"`` ou ``"swebench"``.
            user_prompt: Enonce de la tache.
            started_at: Instant de demarrage du **processus**, en base
                ``time.monotonic()``, a capturer comme premiere instruction
                du point d'entree, avant les imports du projet.

                Le parametre est **obligatoire**, et c'est deliberé : la
                moulinette lance ``time.monotonic()`` juste avant son
                ``Popen`` (``moulinette/moulinette/__main__.py``), donc le
                budget couvre aussi le demarrage de l'interpreteur, les
                imports, le worker et le conteneur Docker. Une valeur par
                defaut aurait rendu l'oubli silencieux : le temps disponible
                serait surestime et ``total_time_seconds`` sous-estime, alors
                que le sujet le definit comme le temps ecoule *from agent
                start to finish*. Sans defaut, l'oubli est une erreur de
                typage, detectee avant l'execution.
            tool_manual: Manuel des outils issu du serveur MCP connecte.
            sandbox_rules: Rappel des limites du bac a sable.

        Note:
            L'echeance n'est pas un parametre separe : elle vaut
            ``started_at + max_total_seconds``. Deux parametres a tenir
            coherents seraient une source d'erreur, et un appelant qui veut
            un mur plus proche abaisse ``max_total_seconds`` dans ses
            limites.
        """
        sheet = _TaskWorksheet(
            task_id=task_id,
            benchmark=benchmark,
            system_prompt=self.prompt_manager.build_system_prompt(
                tool_manual=tool_manual,
                sandbox_rules=sandbox_rules,
            ),
            started_at=started_at,
            deadline=started_at + self.limits.max_total_seconds,
        )
        sheet.messages = [
            {"role": "system", "content": sheet.system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        for iteration in range(1, self.limits.max_iterations + 1):
            plan = self._plan_step(iteration, sheet)
            if plan.stop_reason is not None:
                sheet.error = plan.stop_reason
                break
            if not await self._run_iteration(iteration, sheet, plan):
                break
        else:
            sheet.error = (
                f"Reached the maximum of {
                    self.limits.max_iterations} iterations "
                "without a final answer."
            )

        return self._build_output(sheet)

    # --------------------------------------------------------- iterations

    async def _run_iteration(
        self,
        iteration: int,
        sheet: _TaskWorksheet,
        plan: _StepPlan,
    ) -> bool:
        """Executer une iteration complete.

        Returns:
            ``True`` s'il faut continuer, ``False`` pour arreter la boucle.
        """
        if plan.last_chance and not sheet.warned_last_step:
            sheet.warned_last_step = True
            sheet.messages.append({
                "role": "user",
                "content": self.prompt_manager.format_last_step_notice(
                    "you are about to run out of budget."
                ),
            })

        if self.prune_history:
            self._prune_history(sheet)

        response = await self._generate(iteration, sheet, plan)
        if response is None:
            return False

        retries = int(getattr(response, "retries", 0) or 0)
        sheet.total_requests += 1 + retries
        sheet.total_input_tokens += response.input_tokens
        sheet.total_output_tokens += response.output_tokens
        sheet.last_input_tokens = response.input_tokens
        sheet.messages.append(
            {"role": "assistant", "content": response.text}
        )

        try:
            extraction = self.extractor.extract(response.text)
        except CodeExtractionError as err:
            observation = self.prompt_manager.format_extraction_failure(
                str(err)
            )
            sheet.record(iteration, response, "", observation, retries)
            sheet.messages.append({"role": "user", "content": observation})
            return True

        # ``execute`` bloque : on le deporte pour ne pas figer la boucle
        # d'evenements, qui doit rester libre pour les appels d'outils
        # asynchrones. Sa duree est bornee par le timeout du bac a sable,
        # deja reserve dans le budget par ``_plan_step``.
        result = await asyncio.to_thread(self.sandbox.execute, extraction.code)

        observation = self.prompt_manager.format_observation(
            result, extraction.feedback()
        )
        sheet.record(
            iteration, response, extraction.code, observation, retries
        )
        sheet.messages.append({"role": "user", "content": observation})

        if result.success and extraction.code.strip():
            sheet.last_working_code = extraction.code

        if result.is_final_answer:
            sheet.success = True
            sheet.solution = result.final_answer_value or ""
            return False
        return True

    async def _generate(
        self,
        iteration: int,
        sheet: _TaskWorksheet,
        plan: _StepPlan,
    ) -> Optional[LLMResponse]:
        """Appeler le modele sous echeance, ou rendre ``None`` en cas d'echec.

        L'echeance est le coupe-circuit qui manquait : verifier le budget
        entre deux tours ne protege pas d'un appel unique trop long.
        """
        call = self.llm.generate(
            sheet.messages, self.stop_sequences, plan.max_tokens
        )
        try:
            if plan.llm_timeout is None:
                return await call
            return await asyncio.wait_for(call, timeout=plan.llm_timeout)
        except asyncio.TimeoutError:
            logger.error(
                "LLM call exceeded %.0fs at step %d.",
                plan.llm_timeout or 0.0,
                iteration,
            )
            sheet.error = (
                f"The model did not answer within "
                f"{plan.llm_timeout:.0f}s, which is all the time left in "
                "the budget."
            )
            return None
        except AgentSmithException as err:
            logger.error("LLM call failed at step %d: %s", iteration, err)
            sheet.error = f"LLM call failed: {err}"
            return None

    def _prune_history(self, sheet: _TaskWorksheet) -> None:
        """Elaguer les echanges les plus anciens au dela de la fenetre.

        Le cumul de tokens d'entree est quadratique : tout le contexte est
        renvoye a chaque appel. Sans elagage, le plafond MBPP de 6 000
        tokens tombe vers la cinquieme iteration, quel que soit
        ``max_iterations``. On conserve toujours le prompt systeme et
        l'enonce, qui portent la tache.
        """
        head = 2  # prompt systeme + enonce
        window = self.limits.history_window * 2
        if len(sheet.messages) <= head + window:
            return

        dropped = len(sheet.messages) - head - window
        sheet.dropped_messages += dropped
        notice = {
            "role": "user",
            "content": self.prompt_manager.format_history_notice(
                sheet.dropped_messages
            ),
        }
        sheet.messages = (
            sheet.messages[:head] + [notice] + sheet.messages[-window:]
        )

    # ------------------------------------------------------------- budgets

    def _plan_step(self, iteration: int, sheet: _TaskWorksheet) -> _StepPlan:
        """Decider si l'iteration peut avoir lieu, et sous quelles bornes.

        On s'arrete *avant* le depassement : une tache hors limites est
        invalidee par la moulinette, mieux vaut rendre ce que l'on a.
        """
        limits = self.limits
        last_chance = iteration >= self.limits.max_iterations

        # --- temps : on reserve de quoi finir l'etape puis nettoyer -----
        remaining = sheet.deadline - time.monotonic()
        sandbox_and_cleanup_reserve = (
            limits.time_safety_margin + self.sandbox_timeout_seconds
        )
        llm_timeout = min(
            remaining - sandbox_and_cleanup_reserve,
            self.llm_request_timeout,
        )
        # Le plancher compte autant que la reserve : il resterait de quoi
        # lancer une etape, mais si peu que l'appel expirerait. Un appel
        # condamne gache le dernier tour et ne rend rien ; on prefere
        # soumettre le dernier code fonctionnel.
        if llm_timeout < limits.min_llm_timeout:
            return _StepPlan(
                f"Stopped with {max(remaining, 0.0):.0f}s left: not enough "
                f"time for a useful model call plus cleanup "
                f"({max(llm_timeout, 0.0):.0f}s available for the call, "
                f"{limits.min_llm_timeout:.0f}s minimum, "
                f"{sandbox_and_cleanup_reserve:.0f}s reserved).",
                last_chance,
                None,
                None,
            )
        step_cost = self.llm_request_timeout + self.sandbox_timeout_seconds
        if remaining - step_cost <= sandbox_and_cleanup_reserve:
            last_chance = True

        # --- entree : seul budget non contraignable, donc estime --------
        next_input = int(
            sheet.last_input_tokens * limits.input_token_safety_ratio
        )
        projected = sheet.total_input_tokens + next_input
        if projected > limits.max_input_tokens:
            return _StepPlan(
                f"Stopped at {sheet.total_input_tokens} input tokens: one "
                f"more step would exceed the {limits.max_input_tokens} "
                "token budget.",
                last_chance,
                None,
                None,
            )
        if projected + next_input > limits.max_input_tokens:
            last_chance = True

        # --- sortie : contrainte a la source, pas devinee ---------------
        remaining_output = (
            limits.max_output_tokens - sheet.total_output_tokens
        )
        if remaining_output <= 0:
            return _StepPlan(
                f"Stopped at {sheet.total_output_tokens} output tokens: "
                f"the {limits.max_output_tokens} token budget is spent.",
                last_chance,
                None,
                None,
            )
        if remaining_output <= limits.final_answer_reserve_tokens:
            # Il reste juste de quoi soumettre : on ne coupe pas, on
            # depense la reserve en prevenant le modele.
            last_chance = True
            max_tokens = remaining_output
        else:
            max_tokens = min(
                limits.max_output_tokens_per_step,
                remaining_output - limits.final_answer_reserve_tokens,
            )

        return _StepPlan(None, last_chance, max_tokens, llm_timeout)

    # -------------------------------------------------------------- sortie

    def _build_output(self, sheet: _TaskWorksheet) -> SolutionOutput:
        """Assembler le ``SolutionOutput`` final."""
        solution = sheet.solution
        if not sheet.success and self.submit_last_code_on_failure:
            solution = sheet.last_working_code

        if sheet.error and not sheet.success:
            logger.warning("Task %s unsolved: %s", sheet.task_id, sheet.error)

        return SolutionOutput(
            task_id=sheet.task_id,
            benchmark=sheet.benchmark,
            success=sheet.success,
            solution=solution,
            iterations=len(sheet.steps),
            total_requests=sheet.total_requests,
            total_input_tokens=sheet.total_input_tokens,
            total_output_tokens=sheet.total_output_tokens,
            total_time_seconds=time.monotonic() - sheet.started_at,
            steps=sheet.steps,
            system_prompt=sheet.system_prompt,
            error=None if sheet.success else sheet.error,
        )


class _TaskWorksheet:
    """Feuille de travail d'une tache, isolee pour garder la boucle lisible.

    Comme une feuille d'exercice, elle se lit en trois parties :

    - **l'enonce**, fige a la construction : ``task_id``, ``benchmark``,
      ``system_prompt``, ``started_at``, ``deadline`` ;
    - **le brouillon et les comptes**, qui grossissent a chaque tour :
      ``messages``, ``steps``, et les compteurs de requetes et de tokens ;
    - **la reponse encadree**, remplie quand elle est connue : ``success``,
      ``solution``, ``last_working_code``, ``error``.

    ``_build_output`` recopie la troisieme partie dans un ``SolutionOutput``,
    qui est la version figee et publique de cette feuille. Le brouillon et
    l'enonce n'y figurent pas : ce sont des moyens, pas des resultats.
    """

    def __init__(
        self,
        task_id: str,
        benchmark: str,
        system_prompt: str,
        started_at: float,
        deadline: float,
    ) -> None:
        """Inscrire l'enonce et remettre les compteurs a zero.

        ``started_at`` et ``deadline`` partagent la base ``time.monotonic()``
        afin que ``deadline - time.monotonic()`` et
        ``time.monotonic() - started_at`` soient tous deux licites.
        """
        self.task_id = task_id
        self.benchmark = benchmark
        self.system_prompt = system_prompt
        self.started_at = started_at
        self.deadline = deadline
        self.messages: List[Dict[str, Any]] = []
        self.steps: List[StepMetrics] = []
        self.total_requests = 0
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.last_input_tokens = 0
        self.dropped_messages = 0
        self.success = False
        self.warned_last_step = False
        self.solution = ""
        self.last_working_code = ""
        self.error: Optional[str] = None

    def record(
        self,
        iteration: int,
        response: LLMResponse,
        code: str,
        observation: str,
        retries: int,
    ) -> None:
        """Consigner une etape au format attendu par la moulinette."""
        self.steps.append(
            StepMetrics(
                step=iteration,
                input_tokens=response.input_tokens,
                output_tokens=response.output_tokens,
                request_time_ms=response.request_time_ms,
                api_url=response.api_url,
                model_name=response.model_name,
                llm_output=response.text,
                sandbox_input=code,
                sandbox_output=observation,
                retries=retries,
            )
        )
