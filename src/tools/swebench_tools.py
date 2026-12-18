from typing import Literal

from src.core.exceptions import ToolError
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.paths import resolve_path


#: Searching inside these is noise: binary objects, vendored code and
#: compiled bytecode, none of which the LLM can act on.
EXCLUDED_DIRS = (".git", ".venv", "__pycache__")
MAX_LINES_TO_READ = 200


def truncate(
    text: str,
    max_lines: int,
    keep: Literal["head", "tail"] = "head",
) -> str:
    """Cut a long output down, saying how much was left out.

    The LLM must know that something is missing and how much, so that
    it can narrow its request instead of reasoning on a silent partial
    answer.

    Args:
        text: The full output.
        max_lines: How many lines to keep.
        keep: "head" for search and read tools, "tail" for command and
            test output, where the errors and the summary are.

    Returns:
        parts: a string with the truncated text and a mention of
        the troncature.
    """
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text

    kept = (
        lines[len(lines) - max_lines:] if keep == "tail"
        else lines[:max_lines]
    )
    information = f"[Truncated: showing {max_lines} of {len(lines)} lines]"
    parts = [information, *kept] if keep == "tail" else [*kept, information]
    return "\n".join(parts)


def read_file(
        runner: LocalRunner | DockerManager,
        testbed_path: str,
        llm_filepath: str,
        start_line: int,
        end_line: int
        ) -> str:
    """Read a range of lines from a file, numbered as in the file.

    The range is inclusive: start_line=1, end_line=3 returns three
    lines. The numbers are those of the file, not of the extract, so
    they can be used to come back to the same place later.

    Args:
        runner: Where the command runs, container or host.
        testbed_path: Real repository root, for resolve_path().
        llm_filepath: Path as the model wrote it, under /testbed or
            relative to the repository.
        start_line: First line to read, counted from 1.
        end_line: Last line to read, included.

    Returns:
        The lines, one per line, as "<number>: <content>". Fewer lines
        than asked for when the file is shorter.

    Raises:
        ToolError: If the range is not valid, wider than
            MAX_LINES_TO_READ lines, outside the repository, or if the
            file cannot be read.
    """

    if start_line < 1:
        raise ToolError(
                        "Start line must be 1 or more."
                        )
    if end_line < start_line:
        raise ToolError(
            "end_line must not be before start_line."
            )
    if end_line - start_line + 1 > MAX_LINES_TO_READ:
        raise ToolError(
            f"Reading {end_line - start_line + 1} lines at once is too "
            f"much; the limit is {MAX_LINES_TO_READ}. Narrow the range."
            )

    resolved_path = resolve_path(llm_filepath, testbed_path)

    command_result = runner.exec_argv(
        ["sed", "-n", f"{start_line},{end_line}p", resolved_path]
    )

    if not command_result.success:
        raise ToolError(
            f"Could not read {llm_filepath}."
        )

    numbered_lines_list = [
        f"{start_line + offset}: {line}"
        for offset, line in enumerate(command_result.stdout.splitlines())
    ]

    return "\n".join(numbered_lines_list)
