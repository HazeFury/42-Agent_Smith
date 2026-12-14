# TODO: ajouter les docstrings du module, de PromptManager et de
# build_system_prompt.

# TODO: completer le prompt systeme (section V.1 du sujet). Chaque ligne
# est renvoyee a chaque tour : surveiller le budget de 6 000 tokens (MBPP).
# 1. documenter les outils disponibles ; ajouter dans le prompt:
# Tool calls return a value but display nothing. You only see what you \
# print: use print(read_file(filepath="main.py")).
# 2. donner un exemple complet Thought, Code, Observation ;
# 3. donner des exemples de raisonnement sur plusieurs tours ;
# 4. adapter la consigne finale a SWE-bench, qui attend
#    final_answer(get_patch()) et non le code d'une fonction ;
# 5. annoncer les imports autorises et les limites (iterations, temps).
SYSTEM_PROMPT = '''You solve Python programming tasks.

Reply with one short Thought (2 sentences max), then exactly ONE code \
block, then stop. Any additional block is ignored.

In that single block: store your solution in a string, run it, check it \
against ALL the given tests, then submit it:

Thought: Add the two numbers.
```python
solution = r\'\'\'
def add(a, b):
    return a + b
\'\'\'
exec(solution)
assert add(2, 3) == 5, add(2, 3)
assert add(-1, 1) == 0, add(-1, 1)
final_answer(solution)
```<end_code>

If an assert or an error occurs, nothing is submitted: read the \
Observation, change your code (never resend it unchanged) and reply with \
one full block again.

The tests are the specification, even if they contradict the description or \
the usual meaning of its words. After a failed assert, try a different \
general rule that gives the expected values.

Never write a condition on a test input (such as if s == "abc"): your \
function is also checked on hidden inputs.

Keep the code short: no docstrings, no comments, no triple double quotes, \
no extra examples.'''

MAX_OBSERVATION_CHARS = 1000

MANUAL_START = "=== FUNCTIONS MANUAL ==="
MANUAL_END = "=== END OF FUNCTIONS MANUAL ==="


class PromptManager:
    """Build the messages sent to the LLM."""

    # TODO: recevoir les regles de la sandbox et les integrer au prompt
    # systeme.
    def __init__(self, manual: str = "") -> None:
        """Store the manual of the sandbox functions.

        Args:
            manual: Text from SandboxRunner.manual; empty for no manual.
        """
        self.manual = manual

    def build_system_prompt(self) -> str:
        """Return the system prompt, followed by the manual if any."""
        if not self.manual:
            return SYSTEM_PROMPT
        return (
            f"{SYSTEM_PROMPT}\n\n{MANUAL_START}\n"
            f"{self.manual}\n{MANUAL_END}"
        )

    # TODO: verifier que les outils d'edition signalent les erreurs de
    # syntaxe et de lint dans leur sortie, comme l'exige le sujet.
    def format_observation(
            self, sandbox_output: str, feedback: str = "") -> str:
        """Build the message sent back to the LLM after an execution.

        Args:
            sandbox_output: Sandbox output, which already reports
                errors, timeouts and truncation.
            feedback: Warning about how the response was interpreted.
        """
        if not sandbox_output.strip():
            sandbox_output = (
                "(no output and nothing submitted: "
                "reply with one block that tests your code "
                "and calls final_answer)"
            )
        sandbox_output = self.shorten_long_observation(
            sandbox_output, MAX_OBSERVATION_CHARS)
        observation = f"Observation:\n{sandbox_output}"
        if feedback:
            observation = f"{observation}\n{feedback}"
        return observation

    def format_extraction_failure(self, reason: str) -> str:
        """Build the message sent when no code could be executed."""
        return f"Observation:\n{reason}"

    @staticmethod
    def shorten_long_observation(
            text: str, max_observation_chars: int) -> str:
        """Keep the head and the tail of a text longer than max_chars."""
        if len(text) <= max_observation_chars:
            return text
        head = text[:max_observation_chars//3]
        tail = text[-(max_observation_chars // 3 * 2):]
        removed = len(text) - max_observation_chars
        return f"{head}\n[...{removed} characters removed...]\n{tail}"
