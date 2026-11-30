"""Construction du prompt systeme et formatage des observations.

Le sujet impose (Section V.1) :

- un prompt systeme documentant les outils disponibles, montrant les
  creneaux de reponse structures (Thought / Code / Observation) et des
  exemples de boucles de raisonnement efficaces ;
- un retour *explicite* au LLM dans cinq situations : aucun bloc de code,
  bloc malforme interprete quand meme, timeout avec sortie partielle, sortie
  tronquee, edition introduisant une erreur de syntaxe ou de lint.

``PromptManager`` centralise ces deux responsabilites pour que la boucle
n'ait aucune chaine de caracteres en dur.
"""

from __future__ import annotations

from typing import Any, List, Sequence

_FRAMEWORK_EXPLANATION = """\
You are a code agent. You solve the task by writing Python code that runs \
in a sandbox, observing the real result, then adapting.

Work in a strict loop, one step per message:

Thought: one or two sentences about what you want to learn or change next.
```python
# exactly one block of Python code
```<end_code>

Then STOP and wait. The sandbox runs your code and replies with an \
Observation containing the real output. Never write the Observation \
yourself: anything you imagine is wrong, only the sandbox knows.

Rules that matter:
- Exactly one Python code block per message. Extra blocks are ignored.
- Use print() to see values. A bare expression on the last line is also \
echoed, like in a REPL.
- Variables, imports and functions persist from one step to the next, \
unless the Observation tells you the sandbox was restarted.
- Think in small steps: inspect, then act, then verify.
"""

_FINAL_ANSWER_DOC = """\
## Submitting your answer

`final_answer(value)` is always available. It is not a tool from the MCP \
server: the sandbox provides it. Calling it ends the task immediately, so \
call it only once you have verified your solution.
"""

_SANDBOX_RULES_TEMPLATE = """\
## Sandbox limits

- Authorized imports only: {imports}
- Readable and writable directories only: {directories}
- No network access of any kind.
- A single code block must finish within {timeout} seconds.
- Memory is capped at {memory} MB.
- Output longer than {max_chars} characters is truncated.

Anything outside these limits is refused before your code runs, and you \
are told why.
"""

_MBPP_EXAMPLE = """\
## Example of an effective loop

Task: write a function that returns the n-th hexagonal number.

Thought: I will write the function and check it against the given \
assertions before submitting anything.
```python
def hexagonal_num(n):
    return n * (2 * n - 1)

for n, expected in [(10, 190), (5, 45), (7, 91)]:
    print(n, hexagonal_num(n), hexagonal_num(n) == expected)
```<end_code>

Observation:
10 190 True
5 45 True
7 91 True

Thought: The three assertions pass, so I can submit the function source.
```python
final_answer('''def hexagonal_num(n):
    return n * (2 * n - 1)''')
```<end_code>
"""

_SWEBENCH_EXAMPLE = """\
## Example of an effective loop

Thought: I do not know where the failing function lives yet, so I search \
before reading anything.
```python
print(search_code(pattern="def is_valid_email"))
```<end_code>

Observation:
/testbed/src/mail.py:65 def is_valid_email(mail: str) -> bool:

Thought: Now I read the surrounding lines to understand the current regex.
```python
print(read_file(filepath="/testbed/src/mail.py", start_line=60, \
end_line=72))
```<end_code>

Observation:
65: def is_valid_email(mail: str) -> bool:
67:     pattern = r'^[a-zA-Z0-9_.-]+@...'

Thought: The pattern rejects '+'. I fix it, then run the tests before \
submitting the patch.
```python
print(edit_file(filepath="/testbed/src/mail.py",
                old_str="[a-zA-Z0-9_.-]+@",
                new_str="[a-zA-Z0-9_.+-]+@"))
print(run_tests())
```<end_code>
"""


class PromptManager:
    """Assemble les prompts systeme et les observations."""

    def __init__(
        self,
        benchmark: str = "mbpp",
        framework_explanation: str = _FRAMEWORK_EXPLANATION,
    ) -> None:
        """Preparer le gestionnaire pour un benchmark donne.

        Args:
            benchmark: ``"mbpp"`` ou ``"swebench"``; selectionne l'exemple
                de boucle le plus pertinent.
            framework_explanation: Bloc d'explication du cadre, surchargeable
                pour une etude d'ablation.
        """
        self.benchmark = benchmark
        self._framework_explanation = framework_explanation

    def build_system_prompt(
        self,
        tool_manual: str = "",
        sandbox_rules: str = "",
    ) -> str:
        """Composer le prompt systeme complet.

        Args:
            tool_manual: Manuel des outils, genere dynamiquement a partir
                des schemas du serveur MCP connecte.
            sandbox_rules: Rappel des limites, voir ``describe_sandbox``.

        Returns:
            Le prompt systeme, a stocker tel quel dans
            ``SolutionOutput.system_prompt``.
        """
        sections: List[str] = [self._framework_explanation]
        if sandbox_rules:
            sections.append(sandbox_rules)
        if tool_manual:
            sections.append(tool_manual)
        else:
            sections.append(
                "## Tools\n\nNo MCP server is connected: only plain Python "
                "and `final_answer` are available."
            )
        sections.append(_FINAL_ANSWER_DOC)
        sections.append(
            _SWEBENCH_EXAMPLE
            if self.benchmark == "swebench"
            else _MBPP_EXAMPLE
        )
        return "\n\n".join(section.strip() for section in sections)

    @staticmethod
    def describe_sandbox(config: Any) -> str:
        """Rendre les limites du bac a sable lisibles par le modele."""
        imports = ", ".join(config.authorized_imports) or "none"
        directories = ", ".join(config.allowed_directories) or "none"
        return _SANDBOX_RULES_TEMPLATE.format(
            imports=imports,
            directories=directories,
            timeout=config.max_execution_time_seconds,
            memory=config.max_memory_mb,
            max_chars=getattr(config, "max_output_chars", 4000),
        )

    @staticmethod
    def build_mbpp_prompt(
        task_definition: str,
        function_definition: str,
        test_list: Sequence[str],
    ) -> str:
        """Formuler une tache MBPP pour le modele."""
        tests = "\n".join(test_list)
        return (
            f"Task: {task_definition}\n\n"
            f"Required signature:\n{function_definition}\n\n"
            f"Your solution must satisfy these assertions:\n{tests}\n\n"
            "Verify them yourself in the sandbox, then submit the complete "
            "function source with final_answer()."
        )

    @staticmethod
    def build_swebench_prompt(
        problem_statement: str,
        repo: str = "",
        hints_text: str = "",
    ) -> str:
        """Formuler une tache SWE-bench pour le modele."""
        parts = [
            f"Repository: {repo}" if repo else "",
            "The working copy is at /testbed.",
            "",
            "Issue to fix:",
            problem_statement,
        ]
        if hints_text:
            parts += ["", "Hints:", hints_text]
        parts += [
            "",
            "Explore the code, make the smallest fix that solves the issue, "
            "run the tests, then submit with final_answer(get_patch()).",
        ]
        return "\n".join(parts)

    def format_observation(
        self,
        result: Any,
        extraction_feedback: str = "",
    ) -> str:
        """Composer l'observation renvoyee au modele apres une execution.

        Chaque anomalie donne lieu a une mention explicite : le sujet
        interdit de laisser le modele deviner ce qui s'est passe.

        Args:
            result: Resultat rendu par le bac a sable.
            extraction_feedback: Message de ``CodeExtractionResult.feedback``
                quand la reponse etait malformee mais a ete interpretee.

        Returns:
            Le texte a injecter comme message utilisateur.
        """
        notices: List[str] = []
        if extraction_feedback:
            notices.append(extraction_feedback)

        if getattr(result, "namespace_reset", False):
            notices.append(
                "Warning: the sandbox was restarted. Every variable, import "
                "and function defined in previous steps is gone. Redefine "
                "what you still need."
            )
        if getattr(result, "timed_out", False):
            notices.append(
                "Warning: execution was stopped by the time limit. The "
                "output below is partial, and any work done after the cut "
                "was lost. Split the computation into smaller steps."
            )
        if getattr(result, "truncated", False):
            notices.append(
                "Warning: the output was truncated because it exceeded the "
                "size limit. Print less, or filter before printing."
            )
        if getattr(result, "syntax_error", False):
            notices.append(
                "Warning: your code did not compile, so nothing ran at all "
                "and the sandbox state is unchanged."
            )
        if getattr(result, "security_violation", False):
            notices.append(
                "Warning: a sandbox rule refused your code before it ran. "
                "Stay within the authorized imports and directories."
            )

        body = result.output or "(no output)"
        header = "\n".join(notices)
        if header:
            return f"{header}\n\nObservation:\n{body}"
        return f"Observation:\n{body}"

    @staticmethod
    def format_extraction_failure(message: str) -> str:
        """Composer l'observation quand aucun code n'a pu etre extrait."""
        return (
            f"{message}\n\n"
            "Nothing was executed, so the sandbox state is unchanged. "
            "Answer again with a short Thought followed by exactly one "
            "```python code block```<end_code>."
        )

    @staticmethod
    def format_last_step_notice(reason: str) -> str:
        """Prevenir le modele qu'il entame son dernier tour utile.

        Sans cet avertissement, un modele a mi-raisonnement se fait couper
        par une limite et la tache est perdue alors qu'une soumission
        immediate aurait pu passer.
        """
        return (
            f"This is your LAST step: {reason} Do not explore further. "
            "Submit your best answer right now with final_answer(), in a "
            "single short code block."
        )

    @staticmethod
    def format_history_notice(dropped_steps: int) -> str:
        """Signaler l'elagage de l'historique le plus ancien."""
        return (
            f"[{dropped_steps} earlier step(s) were removed from this "
            "conversation to stay within the context budget. The task "
            "statement above and the most recent steps are intact; if you "
            "need an older result, recompute or re-read it.]"
        )

    @staticmethod
    def format_llm_failure(message: str) -> str:
        """Composer l'observation quand l'appel au modele a echoue."""
        return (
            f"The previous request to the model failed ({message}). "
            "Continue from the last successful observation."
        )
