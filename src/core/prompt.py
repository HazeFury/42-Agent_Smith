"""Messages sent to the LLM: system prompt, manual and observations."""

# Ce qui reste a faire sur le prompt systeme (section V.1 du sujet) :
# - des exemples de raisonnement sur plusieurs tours ;
# - l'annonce des imports autorises et des limites, le jour ou la sandbox
#   les appliquera : SandboxConfig n'est pas encore honore, donc il n'y a
#   rien a annoncer.
# Faits ailleurs, volontairement : les outils sont documentes par le
# manuel genere depuis le serveur MCP (src/mcp/dynamic_manual.py), et
# l'exemple complet Thought/Code/Observation vit dans MBPP_INSTRUCTIONS,
# du cote du benchmark.
# Generic on purpose: no benchmark and no tool name. The tools come from the
# manual, the instructions of a benchmark from its user prompt.
SYSTEM_PROMPT = '''You solve programming tasks by writing Python code.

Reply with one short Thought (2 sentences max), then exactly ONE code \
block, then stop. Any additional block is ignored:

Thought: what you do and why.
```python
# your code
```<end_code>

You only see what your code prints. When the task is solved and checked, \
call final_answer(result). Never submit an unchecked result.'''

MAX_OBSERVATION_CHARS = 1000
EMPTY_OUTPUT_HINT = (
    "(no output and nothing submitted: "
    "reply with one block that tests your code "
    "and calls final_answer)"
)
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


MANUAL_START = "=== FUNCTIONS MANUAL ==="
MANUAL_END = "=== END OF FUNCTIONS MANUAL ==="


class PromptManager:
    """Build the messages sent to the LLM."""

    # TODO: recevoir les regles de la sandbox et les integrer au prompt
    # systeme.
    def __init__(
        self,
        manual: str = "",
        max_observation_chars: int = MAX_OBSERVATION_CHARS,
        empty_output_hint: str = EMPTY_OUTPUT_HINT,
    ) -> None:
        """Store the manual and the settings of the observations.

        Args:
            manual: Text from SandboxRunner.manual; empty for no manual.
            max_observation_chars: Length above which an observation loses
                its middle.
            empty_output_hint: Observation of a code that printed nothing.
        """
        self.manual = manual
        self.max_observation_chars = max_observation_chars
        self.empty_output_hint = empty_output_hint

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
            sandbox_output = self.empty_output_hint
        sandbox_output = self.shorten_long_observation(
            sandbox_output, self.max_observation_chars)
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
