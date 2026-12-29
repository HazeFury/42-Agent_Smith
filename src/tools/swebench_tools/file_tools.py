"""Tools that read, list and edit files (subject, V.5.1)."""

import tempfile
from pathlib import Path

from src.core.exceptions import ToolError
from src.models.models_private import CommandResult
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import EXCLUDED_DIRS, truncate
from src.tools.swebench_tools.paths import resolve_path


MAX_LINES_TO_READ = 200
MAX_LINES_TO_LIST = 200

# Reads the file without running it, and prints the line of the syntax error if
# there is one.
SYNTAX_CHECK = (
    "import ast, sys\n"
    "try:\n"
    "    ast.parse(open(sys.argv[1]).read(), sys.argv[1])\n"
    "except SyntaxError as err:\n"
    '    sys.exit(f"line {err.lineno}: {err.msg}")\n'
)


def read_file(
        runner: LocalRunner | DockerManager,
        testbed_path: str,
        llm_filepath: str,
        start_line: int,
        end_line: int
        ) -> str:
    """Read some lines of a file, with their numbers.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        llm_filepath: File to read, as written by the LLM.
        start_line: First line to read, counted from 1.
        end_line: Last line to read, included.

    Returns:
        One "<number>: <content>" per line. A sentence if the file ends before
        start_line.

    Raises:
        ToolError: If the lines are not valid or more than MAX_LINES_TO_READ,
            or if the file cannot be read or is outside the repository.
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

    command_result: CommandResult = runner.exec_argv(
        ["sed", "-n", f"{start_line},{end_line}p", resolved_path]
    )

    if not command_result.success:
        raise ToolError(
            f"Could not read {llm_filepath}."
        )

    # With an empty result, the LLM would think that it forgot print().
    if not command_result.stdout:
        return f"{llm_filepath} has no line {start_line}: the file is shorter."

    numbered_lines_list = [
        f"{start_line + offset}: {line}"
        for offset, line in enumerate(command_result.stdout.splitlines())
    ]

    return "\n".join(numbered_lines_list)


def list_files(
    runner: LocalRunner | DockerManager,
    testbed_path: str,
    llm_directory: str,
    pattern: str = "*",
) -> str:
    """List the files of a directory and its subdirectories.

    The directories .git, .venv and __pycache__ are ignored.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        llm_directory: Directory to list, as written by the LLM.
        pattern: Pattern of the file names, such as "*.py".

    Returns:
        One absolute path per line, sorted, or a sentence if nothing matches. A
        long list is cut to MAX_LINES_TO_LIST lines.

    Raises:
        ToolError: If the directory cannot be read or is outside the
            repository.
    """
    resolved_dir = resolve_path(llm_directory, testbed_path)

    argv = ["find", resolved_dir, "-type", "f", "-name", pattern]
    for excluded in EXCLUDED_DIRS:
        argv += ["-not", "-path", f"*/{excluded}/*"]

    command_result = runner.exec_argv(argv)

    if not command_result.success:
        raise ToolError(
            f"Could not list {llm_directory}."
        )

    sorted_paths = sorted(command_result.stdout.splitlines())

    if not sorted_paths:
        return f"No file matching {pattern} in directory {llm_directory}."
    return truncate("\n".join(sorted_paths), MAX_LINES_TO_LIST)


def edit_file(
        runner: LocalRunner | DockerManager,
        testbed_path: str,
        filepath: str,
        old_str: str,
        new_str: str,
        ) -> str:
    """Replace a text that appears exactly once in a file.

    If the text appears twice, the edit is refused, because the wrong place
    could be changed. If the edit breaks a Python file, the file stays broken
    and the error is reported, so that the LLM can fix it.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        filepath: File to change, as written by the LLM.
        old_str: Text to replace, copied exactly. It is not a pattern.
        new_str: New text. An empty text deletes old_str.

    Returns:
        A message, with the syntax error if there is one.

    Raises:
        ToolError: If the file cannot be read, or if old_str does not appear
            exactly once.
        AgentSmithException: If the file cannot be written.
    """
    real_path = resolve_path(
        filepath_llm=filepath, testbed_path=testbed_path
    )
    read = runner.exec_argv(["cat", real_path])
    if not read.success:
        raise ToolError(f"Could not read {filepath}.")
    content = read.stdout

    occurrences = content.count(old_str)
    if occurrences == 0:
        raise ToolError(
            # !r shows the invisible characters, such as tabs and spaces at the
            # end of a line. They are often why the text is not found.
            f"{old_str!r} is not in {filepath}. Read the file again: "
            f"the text must match exactly, spaces included."
        )
    if occurrences > 1:
        raise ToolError(
            f"{old_str!r} appears {occurrences} times in {filepath}. "
            f"Give more surrounding lines to point at one place."
        )

    new_content = content.replace(old_str, new_str)

    # copy_in needs a file. The temporary directory is always deleted, and the
    # file inside keeps normal permissions.
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir) / Path(real_path).name
        tmp_path.write_text(new_content, encoding="utf-8")
        runner.copy_in(tmp_path, real_path)

    if not real_path.endswith(".py"):
        return f"Edited {filepath}."

    checked = runner.exec_argv(["python3", "-c", SYNTAX_CHECK, real_path])
    if not checked.success:
        # The file did change: the LLM must know it, or it would try the same
        # edit again.
        return (
            f"Edited {filepath}, but it introduced a SyntaxError: "
            f"{checked.stderr.strip()}. Fix it with another edit_file."
        )
    return f"Edited {filepath}."
