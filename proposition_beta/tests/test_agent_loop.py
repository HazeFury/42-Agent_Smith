"""Boucle agentique : iterations, budgets, observations, metriques."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

import pytest

from proposition_beta.core.loop import AgentLoop, BenchmarkLimits
from proposition_beta.core.prompt import PromptManager
from proposition_beta.sandbox.result import SandboxExecutionResult
from src.core.exceptions import AgentSmithException
from src.core.extraction import CodeExtractor
from src.models.models_private import LLMResponse


class FakeLLM:
    """Client conforme : il honore ``max_tokens`` comme un vrai fournisseur.

    Un fournisseur tronque la generation au plafond demande ; la doublure
    plafonne donc son compte de tokens de sortie de la meme facon.
    """

    def __init__(
        self,
        replies: List[str],
        input_tokens: int = 100,
        output_tokens: int = 40,
        failure: Optional[Exception] = None,
        latency: float = 0.0,
    ) -> None:
        """Memoriser le script de reponses."""
        self.replies = list(replies)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.failure = failure
        self.latency = latency
        self.calls: List[List[Dict[str, Any]]] = []
        self.max_tokens_seen: List[Optional[int]] = []

    async def generate(
        self,
        messages: List[Dict[str, Any]],
        stop_sequences: Optional[List[str]] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        """Rendre la prochaine reponse du script."""
        self.calls.append([dict(message) for message in messages])
        self.max_tokens_seen.append(max_tokens)
        if self.latency:
            await asyncio.sleep(self.latency)
        if self.failure is not None:
            raise self.failure
        text = self.replies.pop(0) if self.replies else "nothing to say"
        produced = self.output_tokens
        if max_tokens is not None:
            produced = min(produced, max_tokens)
        return LLMResponse(
            text=text,
            input_tokens=self.input_tokens,
            output_tokens=produced,
            request_time_ms=12.0,
            api_url="https://fake.test/v1",
            model_name="fake/model",
        )


class LegacyLLM(FakeLLM):
    """Client ancien : sa signature ignore ``max_tokens``."""

    async def generate(  # type: ignore[override]
        self,
        messages: List[Dict[str, Any]],
        stop_sequences: Optional[List[str]] = None,
    ) -> LLMResponse:
        """Rendre une reponse sans tenir compte d'un quelconque plafond."""
        return await FakeLLM.generate(self, messages, stop_sequences)


class FakeSandbox:
    """Bac a sable enregistrant le code recu et rejouant des resultats."""

    def __init__(self, results: List[SandboxExecutionResult]) -> None:
        """Memoriser les resultats a rejouer."""
        self.results = list(results)
        self.executed: List[str] = []

    def execute(self, code: str) -> SandboxExecutionResult:
        """Rendre le prochain resultat prepare."""
        self.executed.append(code)
        if self.results:
            return self.results.pop(0)
        return SandboxExecutionResult(output="", success=True)


def ok(output: str = "done") -> SandboxExecutionResult:
    """Resultat d'execution reussie."""
    return SandboxExecutionResult(output=output, stdout=output, success=True)


def final(answer: str) -> SandboxExecutionResult:
    """Resultat portant une reponse finale."""
    return SandboxExecutionResult(
        output="", success=True, is_final_answer=True,
        final_answer_value=answer,
    )


def block(code: str) -> str:
    """Emballer du code dans un bloc Markdown Python."""
    return f"Thought: let's go\n```python\n{code}\n```<end_code>"


def build_loop(
    llm: Any,
    sandbox: Any,
    limits: Optional[BenchmarkLimits] = None,
    **kwargs: Any,
) -> AgentLoop:
    """Assembler une boucle avec les vraies briques d'extraction."""
    return AgentLoop(
        llm=llm,
        sandbox=sandbox,
        extractor=CodeExtractor(),
        prompt_manager=PromptManager("mbpp"),
        limits=limits or BenchmarkLimits.mbpp(),
        **kwargs,
    )


class TestNominalLoop:
    """Deroulement normal."""

    def test_stops_on_final_answer(self) -> None:
        """La boucle s'arrete des que ``final_answer`` est capturee."""
        llm = FakeLLM([
            block("print('exploring')"),
            block("final_answer('def add(a, b): return a + b')"),
            block("print('should never run')"),
        ])
        sandbox = FakeSandbox([ok("exploring"), final("def add(a, b): ...")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("11", "mbpp", "Write add()"))

        assert output.success is True
        assert output.iterations == 2
        assert len(sandbox.executed) == 2
        assert output.solution == "def add(a, b): ..."
        assert output.error is None

    def test_observation_is_fed_back_to_the_model(self) -> None:
        """Le resultat du bac a sable revient dans le contexte suivant."""
        llm = FakeLLM([block("print(2 + 2)"), block("final_answer('ok')")])
        sandbox = FakeSandbox([ok("4"), final("ok")])
        loop = build_loop(llm, sandbox)

        asyncio.run(loop.run("1", "mbpp", "Add numbers"))

        second_call = llm.calls[1]
        assert second_call[-1]["role"] == "user"
        assert "Observation:" in second_call[-1]["content"]
        assert "4" in second_call[-1]["content"]

    def test_metrics_are_accumulated(self) -> None:
        """Les totaux correspondent a la somme des etapes."""
        llm = FakeLLM(
            [block("print(1)"), block("final_answer('x')")],
            input_tokens=120,
            output_tokens=30,
        )
        sandbox = FakeSandbox([ok("1"), final("x")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("7", "mbpp", "Task"))

        assert output.total_input_tokens == 240
        assert output.total_output_tokens == 60
        assert output.total_requests == 2
        assert [step.step for step in output.steps] == [1, 2]
        assert output.total_time_seconds >= 0.0

    def test_step_metrics_carry_provenance(self) -> None:
        """Chaque etape porte les champs exiges pour l'audit."""
        llm = FakeLLM([block("final_answer('x')")])
        sandbox = FakeSandbox([final("x")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("7", "mbpp", "Task"))
        step = output.steps[0]

        assert step.api_url == "https://fake.test/v1"
        assert step.model_name == "fake/model"
        assert "final_answer" in step.llm_output
        assert step.sandbox_input.strip() == "final_answer('x')"
        assert step.retries == 0
        assert output.system_prompt.startswith("You are a code agent")


class TestMalformedResponses:
    """Le sujet exige un retour explicite, jamais un crash."""

    def test_missing_code_block_is_reported_not_raised(self) -> None:
        """Une reponse sans code produit une observation corrective."""
        llm = FakeLLM([
            "I think the answer is 42, no code here.",
            block("final_answer('42')"),
        ])
        sandbox = FakeSandbox([final("42")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("3", "mbpp", "Task"))

        assert output.success is True
        assert output.iterations == 2
        assert [c.strip() for c in sandbox.executed] == ["final_answer('42')"]
        first_observation = output.steps[0].sandbox_output
        assert "No executable code" in first_observation
        assert "Nothing was executed" in first_observation

    def test_unclosed_block_warns_the_model(self) -> None:
        """Un bloc non ferme est interprete, et le modele en est averti."""
        llm = FakeLLM(["Thought: oops\n```python\nprint('hi')\n<end_code>"])
        sandbox = FakeSandbox([ok("hi")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("4", "mbpp", "Task"))

        assert "no closing ``` fence" in output.steps[0].sandbox_output

    def test_timeout_notice_reaches_the_model(self) -> None:
        """Un timeout est annonce avec la mention de sortie partielle."""
        timed_out = SandboxExecutionResult(
            output="partial", success=False, timed_out=True,
            partial_output=True, error="timeout",
        )
        llm = FakeLLM([block("while True: pass"), block("final_answer('x')")])
        sandbox = FakeSandbox([timed_out, final("x")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("5", "mbpp", "Task"))

        assert "output below is partial" in output.steps[0].sandbox_output

    def test_namespace_reset_notice(self) -> None:
        """La perte du namespace est signalee explicitement."""
        crashed = SandboxExecutionResult(
            output="boom", success=False, namespace_reset=True,
            error="worker died",
        )
        llm = FakeLLM([block("x = 1"), block("final_answer('x')")])
        sandbox = FakeSandbox([crashed, final("x")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("6", "mbpp", "Task"))

        assert "sandbox was restarted" in output.steps[0].sandbox_output


class TestHardLimits:
    """Limites de la Section VI.1, jamais depassees."""

    def test_iteration_limit_is_respected(self) -> None:
        """La boucle ne depasse pas ``max_iterations``."""
        llm = FakeLLM([block("print('again')")] * 50, input_tokens=1,
                      output_tokens=1)
        sandbox = FakeSandbox([ok("again")] * 50)
        loop = build_loop(llm, sandbox, max_iterations=4)

        output = asyncio.run(loop.run("8", "mbpp", "Task"))

        assert output.iterations == 4
        assert output.success is False
        assert "maximum of 4 iterations" in (output.error or "")

    def test_input_token_budget_stops_before_overflow(self) -> None:
        """La boucle s'arrete avant de franchir le plafond d'entree."""
        llm = FakeLLM([block("print('x')")] * 50, input_tokens=2_000,
                      output_tokens=10)
        sandbox = FakeSandbox([ok("x")] * 50)
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("9", "mbpp", "Task"))

        assert output.total_input_tokens <= 6_000
        assert "input tokens" in (output.error or "")

    def test_output_budget_is_enforced_not_predicted(self) -> None:
        """Un modele bavard est borne a la source par ``max_tokens``.

        Le plafond est envoye a l'API : meme en demandant 600 tokens par
        tour, la boucle ne peut pas depasser les 1 500 du sujet.
        """
        llm = FakeLLM([block("print('x')")] * 50, input_tokens=10,
                      output_tokens=600)
        sandbox = FakeSandbox([ok("x")] * 50)
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("10", "mbpp", "Task"))

        assert output.total_output_tokens <= 1_500
        caps = [cap for cap in llm.max_tokens_seen if cap is not None]
        assert caps, "aucun plafond n'a ete transmis au fournisseur"
        assert max(caps) <= 400  # max_output_tokens_per_step

    def test_short_turns_do_not_cut_the_loop_early(self) -> None:
        """Une etape courte ne doit plus faire couper par extrapolation.

        Ancien defaut : 700 tokens generes puis 800 restants donnaient une
        prediction de 875 et coupaient la boucle, alors qu'un
        ``final_answer`` n'en coutait que quelques dizaines.
        """
        llm = FakeLLM(
            [block("print('x')"), block("final_answer('def f(): return 1')")],
            input_tokens=10,
            output_tokens=700,
        )
        sandbox = FakeSandbox([ok("x"), final("def f(): return 1")])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("10b", "mbpp", "Task"))

        assert output.success is True
        assert output.iterations == 2

    def test_reserve_keeps_room_for_the_final_answer(self) -> None:
        """La reserve de sortie est preservee jusqu'au dernier tour."""
        llm = FakeLLM([block("print('x')")] * 50, input_tokens=10,
                      output_tokens=600)
        sandbox = FakeSandbox([ok("x")] * 50)
        loop = build_loop(llm, sandbox)

        asyncio.run(loop.run("10c", "mbpp", "Task"))

        # Tant que la reserve n'est pas entamee, le plafond la protege.
        assert all(
            cap is not None and cap <= 400 for cap in llm.max_tokens_seen
        )

    def test_legacy_client_degrades_with_a_warning(self) -> None:
        """Un client sans ``max_tokens`` reste utilisable, sans garantie.

        Le budget de sortie redevient alors une simple estimation : on
        documente la perte plutot que de la masquer.
        """
        llm = LegacyLLM([block("print('x')")] * 50, input_tokens=10,
                        output_tokens=600)
        sandbox = FakeSandbox([ok("x")] * 50)
        loop = build_loop(llm, sandbox)

        assert loop._supports_max_tokens is False
        output = asyncio.run(loop.run("10d", "mbpp", "Task"))
        assert "output tokens" in (output.error or "")

    def test_mbpp_and_swebench_presets_match_the_subject(self) -> None:
        """Les presets reprennent exactement les tableaux du sujet."""
        mbpp = BenchmarkLimits.mbpp()
        swe = BenchmarkLimits.swebench()

        assert (mbpp.max_iterations, mbpp.max_input_tokens) == (10, 6_000)
        assert (mbpp.max_output_tokens, mbpp.max_total_seconds) == (
            1_500, 120.0
        )
        assert (swe.max_iterations, swe.max_input_tokens) == (30, 300_000)
        assert (swe.max_output_tokens, swe.max_total_seconds) == (
            10_000, 900.0
        )
        assert mbpp.final_answer_reserve_tokens > 0
        assert mbpp.max_output_tokens_per_step < mbpp.max_output_tokens


class TestTimeBudget:
    """Le temps est contraint pendant l'etape, pas seulement entre deux.

    Ces tests manquaient : avec des doublures instantanees, une garde qui
    ne garde rien passe inapercue.
    """

    def test_slow_provider_cannot_bust_the_budget(self) -> None:
        """Un appel plus long que le temps restant est coupe net.

        Scenario reel : budget de 120 s, fournisseur a 52 s par appel. Le
        simple controle entre deux tours laissait filer 156 s.
        """
        llm = FakeLLM([block("print('x')")] * 50, input_tokens=10,
                      output_tokens=10, latency=0.30)
        sandbox = FakeSandbox([ok("x")] * 50)
        limits = BenchmarkLimits.mbpp().model_copy(update={
            "max_total_seconds": 1.0,
            "time_safety_margin": 0.10,
        })
        loop = build_loop(
            llm, sandbox, limits,
            sandbox_timeout_seconds=0.10,
            llm_request_timeout=0.25,
        )

        started = time.perf_counter()
        output = asyncio.run(loop.run("20", "mbpp", "Task"))
        elapsed = time.perf_counter() - started

        assert elapsed <= 1.0, f"budget depasse: {elapsed:.2f}s"
        assert output.success is False

    def test_single_call_longer_than_the_whole_budget(self) -> None:
        """Un appel interminable n'immobilise pas la boucle."""
        llm = FakeLLM([block("print('x')")], input_tokens=10,
                      output_tokens=10, latency=10.0)
        sandbox = FakeSandbox([ok("x")])
        limits = BenchmarkLimits.mbpp().model_copy(update={
            "max_total_seconds": 1.0,
            "time_safety_margin": 0.10,
        })
        loop = build_loop(
            llm, sandbox, limits,
            sandbox_timeout_seconds=0.10,
            llm_request_timeout=0.30,
        )

        started = time.perf_counter()
        output = asyncio.run(loop.run("21", "mbpp", "Task"))
        elapsed = time.perf_counter() - started

        assert elapsed < 2.0
        assert "did not answer within" in (output.error or "")

    def test_absolute_deadline_accounts_for_startup(self) -> None:
        """L'echeance vient du processus, pas de l'entree dans la boucle.

        Le budget de la moulinette couvre aussi le demarrage de
        l'interpreteur, du worker et du conteneur Docker.
        """
        llm = FakeLLM([block("print('x')")] * 5, input_tokens=10,
                      output_tokens=10)
        sandbox = FakeSandbox([ok("x")] * 5)
        limits = BenchmarkLimits.mbpp().model_copy(update={
            "max_total_seconds": 120.0,
            "time_safety_margin": 1.0,
        })
        loop = build_loop(
            llm, sandbox, limits, sandbox_timeout_seconds=1.0
        )

        # 118 s ont deja ete consommees avant d'entrer dans la boucle.
        spent_deadline = time.monotonic() + 2.0
        output = asyncio.run(
            loop.run("22", "mbpp", "Task", deadline=spent_deadline)
        )

        assert output.iterations == 0
        assert "not enough time" in (output.error or "")


class TestLastStepNotice:
    """Le modele est prevenu avant d'etre coupe."""

    def test_model_is_told_when_it_is_the_last_step(self) -> None:
        """Un avertissement precede la derniere iteration utile."""
        llm = FakeLLM([block("print('x')")] * 5, input_tokens=10,
                      output_tokens=10)
        sandbox = FakeSandbox([ok("x")] * 5)
        loop = build_loop(llm, sandbox, max_iterations=2)

        asyncio.run(loop.run("23", "mbpp", "Task"))

        last_call = llm.calls[-1]
        assert any(
            "LAST step" in str(message["content"]) for message in last_call
        )

    def test_notice_is_sent_only_once(self) -> None:
        """L'avertissement ne se repete pas a chaque tour."""
        llm = FakeLLM([block("print('x')")] * 5, input_tokens=10,
                      output_tokens=10)
        sandbox = FakeSandbox([ok("x")] * 5)
        loop = build_loop(llm, sandbox, max_iterations=3)

        asyncio.run(loop.run("24", "mbpp", "Task"))

        notices = sum(
            "LAST step" in str(message["content"])
            for message in llm.calls[-1]
        )
        assert notices == 1


class TestHistoryPruning:
    """Casser la croissance quadratique du cumul d'entree."""

    def test_old_exchanges_are_dropped_beyond_the_window(self) -> None:
        """Au dela de la fenetre, les plus anciens tours sont elagues."""
        llm = FakeLLM([block("print('x')")] * 12, input_tokens=1,
                      output_tokens=1)
        sandbox = FakeSandbox([ok("x")] * 12)
        limits = BenchmarkLimits.mbpp().model_copy(
            update={"history_window": 2}
        )
        loop = build_loop(llm, sandbox, limits, max_iterations=8)

        asyncio.run(loop.run("25", "mbpp", "Task"))

        last_call = llm.calls[-1]
        assert len(last_call) <= 2 + 1 + 2 * 2 + 1
        assert any(
            "earlier step(s) were removed" in str(message["content"])
            for message in last_call
        )

    def test_system_prompt_and_task_always_survive(self) -> None:
        """L'enonce de la tache n'est jamais elague."""
        llm = FakeLLM([block("print('x')")] * 12, input_tokens=1,
                      output_tokens=1)
        sandbox = FakeSandbox([ok("x")] * 12)
        limits = BenchmarkLimits.mbpp().model_copy(
            update={"history_window": 1}
        )
        loop = build_loop(llm, sandbox, limits, max_iterations=8)

        asyncio.run(loop.run("26", "mbpp", "Keep this statement"))

        last_call = llm.calls[-1]
        assert last_call[0]["role"] == "system"
        assert last_call[1]["content"] == "Keep this statement"

    def test_pruning_can_be_disabled(self) -> None:
        """L'elagage est desactivable pour une etude d'ablation."""
        llm = FakeLLM([block("print('x')")] * 12, input_tokens=1,
                      output_tokens=1)
        sandbox = FakeSandbox([ok("x")] * 12)
        loop = build_loop(llm, sandbox, max_iterations=6,
                          prune_history=False)

        asyncio.run(loop.run("27", "mbpp", "Task"))

        last_call = llm.calls[-1]
        assert not any(
            "earlier step(s) were removed" in str(message["content"])
            for message in last_call
        )
        # systeme + enonce + 5 echanges complets + avis de dernier tour
        assert len(last_call) == 2 + 2 * 5 + 1


class TestFailureHandling:
    """Aucune exception metier ne doit sortir de la boucle."""

    def test_llm_failure_produces_a_solution_output(self) -> None:
        """Une panne du fournisseur devient un echec structure."""
        llm = FakeLLM([], failure=AgentSmithException("provider is down"))
        sandbox = FakeSandbox([])
        loop = build_loop(llm, sandbox)

        output = asyncio.run(loop.run("12", "mbpp", "Task"))

        assert output.success is False
        assert "provider is down" in (output.error or "")
        assert output.iterations == 0

    def test_last_working_code_is_submitted_as_fallback(self) -> None:
        """Sans reponse finale, le dernier code valide est propose."""
        llm = FakeLLM([block("def add(a, b):\n    return a + b")] * 3,
                      input_tokens=1, output_tokens=1)
        sandbox = FakeSandbox([ok("ok")] * 3)
        loop = build_loop(llm, sandbox, max_iterations=2)

        output = asyncio.run(loop.run("13", "mbpp", "Task"))

        assert output.success is False
        assert "def add(a, b)" in output.solution

    def test_fallback_can_be_disabled(self) -> None:
        """L'option de repli est desactivable pour une ablation."""
        llm = FakeLLM([block("def add(a, b):\n    return a + b")] * 3,
                      input_tokens=1, output_tokens=1)
        sandbox = FakeSandbox([ok("ok")] * 3)
        loop = build_loop(
            llm, sandbox, max_iterations=2,
            submit_last_code_on_failure=False,
        )

        output = asyncio.run(loop.run("14", "mbpp", "Task"))

        assert output.solution == ""

    def test_control_signals_are_not_swallowed(self) -> None:
        """``KeyboardInterrupt`` traverse la boucle pour le nettoyage."""

        class InterruptingSandbox:
            """Bac a sable simulant une interruption utilisateur."""

            def execute(self, code: str) -> SandboxExecutionResult:
                """Lever le signal de controle."""
                raise KeyboardInterrupt()

        llm = FakeLLM([block("print('x')")])
        loop = build_loop(llm, InterruptingSandbox())

        with pytest.raises(KeyboardInterrupt):
            asyncio.run(loop.run("15", "mbpp", "Task"))


class TestMultiFormatSupport:
    """L'extraction multi-formats doit traverser la boucle."""

    @pytest.mark.parametrize(
        "reply,expected",
        [
            (
                '<tool_call>{"name": "read_file", "arguments": '
                '{"filepath": "/testbed/a.py"}}</tool_call>',
                "result = read_file(filepath='/testbed/a.py')",
            ),
            (
                '<invoke name="read_file"><parameter name="filepath">'
                "/testbed/a.py</parameter></invoke>",
                "result = read_file(filepath='/testbed/a.py')",
            ),
            (
                'Action: read_file\nAction Input: '
                '{"filepath": "/testbed/a.py"}',
                "result = read_file(filepath='/testbed/a.py')",
            ),
        ],
    )
    def test_non_python_formats_become_python(
        self, reply: str, expected: str
    ) -> None:
        """XML, Hermes et ReAct arrivent au bac a sable en Python."""
        llm = FakeLLM([reply])
        sandbox = FakeSandbox([ok("content")])
        loop = build_loop(llm, sandbox, max_iterations=1)

        asyncio.run(loop.run("16", "swebench", "Task"))

        assert sandbox.executed == [expected]


class TestPromptCompliance:
    """Contenu du prompt systeme exige par la Section V.1.6."""

    def test_system_prompt_documents_slots_and_examples(self) -> None:
        """Creneaux de reponse, exemples et final_answer sont presents."""
        manager = PromptManager("mbpp")
        prompt = manager.build_system_prompt(
            tool_manual="## Tools\n\n- run_tests(code, test_list)"
        )

        assert "Thought:" in prompt
        assert "```python" in prompt
        assert "<end_code>" in prompt
        assert "Observation" in prompt
        assert "final_answer" in prompt
        assert "run_tests(code, test_list)" in prompt

    def test_swebench_prompt_uses_the_swebench_example(self) -> None:
        """L'exemple de boucle s'adapte au benchmark."""
        prompt = PromptManager("swebench").build_system_prompt()
        assert "search_code" in prompt and "/testbed" in prompt

    def test_sandbox_rules_are_rendered(self) -> None:
        """Les limites reelles sont injectees dans le prompt."""
        from proposition_beta.sandbox import SandboxConfig

        rules = PromptManager.describe_sandbox(
            SandboxConfig(max_execution_time_seconds=7, max_memory_mb=128)
        )
        assert "7 seconds" in rules and "128 MB" in rules
        assert "No network access" in rules
