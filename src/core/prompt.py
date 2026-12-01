# TODO: ajouter les docstrings du module, de PromptManager et de
# build_system_prompt.

# TODO: completer le prompt systeme (section V.1 du sujet). Chaque ligne
# est renvoyee a chaque tour : surveiller le budget de 6 000 tokens (MBPP).
# 1. documenter les outils disponibles ;
# 2. donner un exemple complet Thought, Code, Observation ;
# 3. donner des exemples de raisonnement sur plusieurs tours ;
# 4. adapter la consigne finale a SWE-bench, qui attend
#    final_answer(get_patch()) et non le code d'une fonction ;
# 5. annoncer les imports autorises et les limites (iterations, temps) ;
# 6. eviter qu'une docstring en triples guillemets casse l'appel
#    final_answer, par exemple en demandant des commentaires avec #.
SYSTEM_PROMPT = '''You solve Python programming tasks step by step.

Each turn, write a short Thought, then exactly one Python code block, \
then stop:

Thought: <your reasoning>
```python
<your code>
```<end_code>

You will then receive the result of your code as an Observation.
Use print() to see values.

When your solution is ready, submit the complete function code as a string:

```python
final_answer("""def add(a, b):
    return a + b""")
```<end_code>'''


class PromptManager:
    # TODO: recevoir le manuel des outils MCP et les regles de la sandbox,
    # et les integrer au prompt systeme.
    def build_system_prompt(self) -> str:
        return SYSTEM_PROMPT

    # TODO: verifier que les outils d'edition signalent les erreurs de
    # syntaxe et de lint dans leur sortie, comme l'exige le sujet.
    def format_observation(self, output: str, feedback: str = "") -> str:
        """Build the message sent back to the LLM after an execution.

        Args:
            output: Sandbox output, which already reports errors, timeouts
                and truncation.
            feedback: Warning about how the response was interpreted.
        """
        if not output.strip():
            output = "(no output: use print() to see values)"
        parts = [f"Observation:\n{output}"]
        if feedback:
            parts.append(feedback)
        return "\n".join(parts)

    def format_extraction_failure(self, reason: str) -> str:
        """Build the message sent when no code could be executed."""
        return f"Observation:\n{reason}"
