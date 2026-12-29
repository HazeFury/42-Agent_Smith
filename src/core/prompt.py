"""Messages sent to the LLM: system prompt, manual and observations."""

# Only general rules. The tools are described in the manual
# (src/mcp/dynamic_manual.py), and each benchmark adds its own method and
# examples.
SYSTEM_PROMPT = """You solve programming tasks by writing Python code.

Reply with one short Thought (2 sentences max), then exactly ONE code \
block, then stop. Any additional block is ignored:

Thought: what you do and why.
```python
# your code
```<end_code>

You only see what your code prints. When the task is solved and checked, \
call final_answer(result). Never submit an unchecked result."""

MAX_OBSERVATION_CHARS = 1000
EMPTY_OUTPUT_HINT = (
    "(no output and nothing submitted: "
    "reply with one block that tests your code "
    "and calls final_answer)"
)
TRACEBACK_HEADER = "Traceback (most recent call last):"
# How Python names a line of the generated code in a traceback.
SANDBOX_FRAME = 'File "<sandbox>", line '


def keep_sandbox_frames(text: str) -> str:
    """Remove the lines of a traceback that come from the sandbox itself.

    The LLM cannot fix them, and they cost tokens at every step. The lines
    about the generated code are kept.

    Args:
        text: Output of the sandbox, with or without a traceback.

    Returns:
        The text without the lines of the sandbox.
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
        # Skip the lines of the sandbox, up to the generated code. If there is
        # no generated code in the traceback, keep everything.
        for ahead in range(index, len(lines)):
            if lines[ahead].lstrip().startswith(SANDBOX_FRAME):
                index = ahead
                break
    return "".join(kept)


MANUAL_START = "=== FUNCTIONS MANUAL ==="
MANUAL_END = "=== END OF FUNCTIONS MANUAL ==="


class PromptManager:
    """Build the messages sent to the LLM."""

    def __init__(
        self,
        manual: str = "",
        max_observation_chars: int = MAX_OBSERVATION_CHARS,
        empty_output_hint: str = EMPTY_OUTPUT_HINT,
        instructions: str = "",
    ) -> None:
        """Store the texts and the limits.

        Args:
            manual: Description of the sandbox functions. Empty for none.
            max_observation_chars: Maximum length of an observation. A longer
                one loses its middle.
            empty_output_hint: Observation sent when the code printed nothing.
            instructions: Rules and examples of the benchmark. Empty for none.
        """
        self.manual = manual
        self.max_observation_chars = max_observation_chars
        self.empty_output_hint = empty_output_hint
        self.instructions = instructions

    def build_system_prompt(self) -> str:
        """Return the common prompt, then the instructions and the manual."""
        sections = [SYSTEM_PROMPT]
        if self.instructions:
            sections.append(self.instructions)
        if self.manual:
            sections.append(f"{MANUAL_START}\n{self.manual}\n{MANUAL_END}")
        return "\n\n".join(sections)

    def format_observation(
        self, sandbox_output: str, feedback: str = ""
    ) -> str:
        """Build the message sent to the LLM after an execution.

        Args:
            sandbox_output: Output of the sandbox, errors included.
            feedback: Warning about the format of the last answer.

        Returns:
            The message, without the sandbox lines and shortened if needed.
        """
        sandbox_output = keep_sandbox_frames(sandbox_output)
        if not sandbox_output.strip():
            sandbox_output = self.empty_output_hint
        sandbox_output = self.shorten_long_observation(
            sandbox_output, self.max_observation_chars
        )
        observation = f"Observation:\n{sandbox_output}"
        if feedback:
            observation = f"{observation}\n{feedback}"
        return observation

    def format_extraction_failure(self, reason: str) -> str:
        """Build the message sent when no code could be run."""
        return f"Observation:\n{reason}"

    @staticmethod
    def shorten_long_observation(text: str, max_observation_chars: int) -> str:
        """Keep the start and the end of a text that is too long."""
        if len(text) <= max_observation_chars:
            return text
        head = text[: max_observation_chars // 3]
        tail = text[-(max_observation_chars // 3 * 2) :]
        removed = len(text) - max_observation_chars
        return f"{head}\n[...{removed} characters removed...]\n{tail}"
