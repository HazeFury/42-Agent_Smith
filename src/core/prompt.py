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

In that single block: store your solution in a string, run it, print what \
it returns on every given test, check it against ALL the given tests, then \
submit it:

Thought: Add the two numbers.
```python
solution = r\'\'\'
def add(a, b):
    return a + b
\'\'\'
exec(solution)
print([add(2, 3), add(-1, 1)])
assert add(2, 3) == 5
assert add(-1, 1) == 0
final_answer(solution)
```<end_code>

If an assert or an error occurs, nothing is submitted: the printed values \
are what your code really returns, so compare them to the expected ones, \
change your code (never resend it unchanged) and reply with one full block \
again.

Copy the given asserts exactly: never edit, drop or replace one to make it \
pass. If one fails, your function is wrong, not the test.

A hidden test also checks your function. The given tests settle what the \
description leaves unclear, but they never cancel a case it states (what to \
return otherwise, or when there is no result): handle it. After a failed \
assert, try a different general rule that gives the expected values.

Never write a condition on a test input (such as if s == "abc"): your \
function is also checked on hidden inputs.

Keep the code short: no docstrings, no comments, no triple double quotes, \
no extra examples.'''

MAX_OBSERVATION_CHARS = 1000
TRACEBACK_HEADER = "Traceback (most recent call last):"
# How Python names a frame of the code the sandbox compiled.
SANDBOX_FRAME = 'File "<sandbox>", line '


def keep_sandbox_frames(text: str) -> str:
    """Drop the traceback frames that precede the generated code.

    A traceback starts with the frames of the sandbox worker. They point
    to a file the LLM never saw and cannot fix, and they cost input
    tokens at every turn, so everything between the traceback header and
    the first <sandbox> frame is dropped.

    What follows that frame is kept, including the frames of the code
    the generated solution runs through exec(), which Python reports
    under "<string>": they name the failing function and its line.

    Args:
        text: Sandbox output, with or without a traceback.

    Returns:
        The text without the worker frames.
    """
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        kept.append(line)
        index += 1
        if line.rstrip() != TRACEBACK_HEADER:
            continue
        # The worker frames sit between the header and the first frame
        # of the generated code, so jump over them. When there is no
        # such frame the index stays put and nothing is dropped: the
        # error is not in the generated code then, and the worker frames
        # are what says where it is.
        for ahead in range(index, len(lines)):
            if lines[ahead].lstrip().startswith(SANDBOX_FRAME):
                index = ahead
                break
    return "".join(kept)


class PromptManager:
    # TODO: recevoir le manuel des outils MCP et les regles de la sandbox,
    # et les integrer au prompt systeme.
    def build_system_prompt(self) -> str:
        return SYSTEM_PROMPT

    # TODO: verifier que les outils d'edition signalent les erreurs de
    # syntaxe et de lint dans leur sortie, comme l'exige le sujet.
    def format_observation(
            self, sandbox_output: str, feedback: str = "") -> str:
        """Build the message sent back to the LLM after an execution.

        The runner frames of a traceback are dropped: they describe the
        plumbing, which the LLM cannot act on, and they cost input
        tokens on every turn.

        Args:
            sandbox_output: Sandbox output, which already reports
                errors, timeouts and truncation.
            feedback: Warning about how the response was interpreted.
        """
        sandbox_output = keep_sandbox_frames(sandbox_output)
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
