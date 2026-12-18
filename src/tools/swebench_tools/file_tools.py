from src.core.exceptions import ToolError
from src.models.models_private import CommandResult
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import EXCLUDED_DIRS, truncate
from src.tools.swebench_tools.paths import resolve_path, to_prompt_path


MAX_LINES_TO_READ = 200
MAX_LINES_TO_LIST = 200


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

    command_result: CommandResult = runner.exec_argv(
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


def list_files(
    runner: LocalRunner | DockerManager,
    testbed_path: str,
    llm_directory: str,
    pattern: str = "*",
) -> str:
    """List the files of a directory, in a stable order.

    The search goes through sub-directories. Directories are not
    listed, only files. .git, .venv and __pycache__ are left out:
    searching them returns binary objects and copies, which the model
    cannot act on.

    Args:
        runner: Where the command runs, container or host.
        testbed_path: Real repository root, for resolve_path().
        llm_directory: Directory as the model wrote it, under /testbed
            or relative to the repository.
        pattern: Shell pattern a file name must match, such as
            "*.py". "*" matches every file.

    Returns:
        One path per line, under /testbed, sorted, so that two calls
        can be compared. A sentence when nothing matches. Cut down to
        MAX_LINES_TO_LIST lines, with a marker saying how many were
        left out.

    Raises:
        ToolError: If the directory is outside the repository, or
            cannot be read.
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

    known_by_llm_paths = [
        to_prompt_path(line, testbed_path)
        for line in command_result.stdout.splitlines()
    ]
    sorted_known_paths = sorted(known_by_llm_paths)

    if not sorted_known_paths:
        return f"No file matching {pattern} in directory {llm_directory}."
    return truncate("\n".join(sorted_known_paths), MAX_LINES_TO_LIST)
