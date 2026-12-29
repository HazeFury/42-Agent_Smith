"""Tools that search in the code (subject, V.5.2)."""

from pathlib import PurePosixPath

from src.core.exceptions import ToolError
from src.models.models_private import CommandResult
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import EXCLUDED_DIRS, truncate
from src.tools.swebench_tools.paths import resolve_path

MAX_LINES_TO_SEARCH = 200
# grep returns 1 when it finds nothing, and 2 or more for a real error.
GREP_NO_MATCH = 1
# With one of these characters, a file name is a pattern.
GLOB_CHARACTERS = "*?["


def _grep(
    runner: LocalRunner | DockerManager,
    testbed_path: str,
    grep_args: list[str],
    nothing_found: str,
    could_not_run: str,
    search_root: str | None = None,
) -> str:
    """Run grep and write its result in the format of the subject.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        grep_args: Options and pattern of grep.
        nothing_found: Sentence returned if there is no match.
        could_not_run: Message of the error if grep fails.
        search_root: Real path to search. None means the whole repository.

    Returns:
        One "<path>:<line> <content>" per match, or ``nothing_found``.

    Raises:
        ToolError: If grep fails.
    """
    argv = list(grep_args)
    for excluded in EXCLUDED_DIRS:
        argv += [f"--exclude-dir={excluded}"]
    # Only one place to search: with two, each match would appear twice.
    argv += [search_root or testbed_path]

    result: CommandResult = runner.exec_argv(argv)

    if result.exit_code == GREP_NO_MATCH:
        return nothing_found
    if not result.success:
        raise ToolError(could_not_run)

    matches = []
    for line in result.stdout.splitlines():
        # maxsplit=2, because the text of the line may contain colons too.
        path, number, content = line.split(":", 2)
        matches.append(f"{path}:{number} {content}")

    return truncate("\n".join(matches), MAX_LINES_TO_SEARCH)


def _split_file_pattern(file_pattern: str) -> tuple[str, str]:
    """Split a pattern into the place to search and the file names to keep.

    grep can only filter on file names, not on paths.

    Example:
        "*.py"             -> (".", "*.py")
        "src/mail.py"      -> ("src/mail.py", "*")
        "src/**/test_*.py" -> ("src", "test_*.py")
    """
    if "/" not in file_pattern:
        return ".", file_pattern
    path = PurePosixPath(file_pattern)
    for index, part in enumerate(path.parts):
        if any(character in part for character in GLOB_CHARACTERS):
            return str(PurePosixPath(*path.parts[:index])), path.name
    return str(path), "*"


def search_code(
    runner: LocalRunner | DockerManager,
    testbed_path: str,
    pattern: str,
    file_pattern: str = "*",
) -> str:
    """Search the repository for the lines that match a pattern.

    The directories .git, .venv and __pycache__ are ignored.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        pattern: Regular expression to search for.
        file_pattern: Where to search: file names such as "*.py", a path, or
            both, such as "src/*.py". Subdirectories are included.

    Returns:
        One "<path>:<line> <content>" per match, or a sentence if there is
        none. A long result is cut to MAX_LINES_TO_SEARCH lines.

    Raises:
        ToolError: If the path does not exist or is outside the repository, or
            if the pattern is not valid.
    """
    where, name_pattern = _split_file_pattern(file_pattern)
    search_root = resolve_path(where, testbed_path)
    # With "no match", the LLM would think that the text does not exist.
    if not runner.exec_argv(["test", "-e", search_root]).success:
        raise ToolError(
            f"{where} does not exist in the repository. Use list_files, or "
            f"search everywhere with a file name pattern like *.py."
        )

    # --with-filename: with a single file, grep does not print the path.
    argv = ["grep", "--recursive", "--line-number", "--with-filename"]
    argv += [f"--include={name_pattern}"]
    # -e, because a pattern may start with "-".
    argv += ["-e", pattern]
    return _grep(
        runner=runner,
        testbed_path=testbed_path,
        grep_args=argv,
        nothing_found=f"No match for {pattern} in {file_pattern}.",
        could_not_run=f"Could not search for {pattern} in {file_pattern}.",
        search_root=search_root,
        )


def search_function_or_class_definition_in_code(
        runner: LocalRunner | DockerManager,
        testbed_path: str,
        name: str
        ) -> str:
    """Find where a function or a class is defined.

    Only the Python files are searched. Methods and async functions are found
    too.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        name: Exact name, such as "validate_email". Not a pattern.

    Returns:
        One "<path>:<line> <content>" per definition, or a sentence if there is
        none.

    Raises:
        ToolError: If the name is not valid, or if the search fails.
    """
    if not name.isidentifier():
        raise ToolError(
            f"{name} is not a function or class name. Give a plain "
            f"name, like validate_email, not a pattern or a path."
        )

    pattern = (
        r"^[[:space:]]*(async[[:space:]]+)?(def|class)[[:space:]]+"
        f"{name}"
        r"\b"
        )
    # --extended-regexp is needed for patterns such as "(def|class)".
    argv = ["grep", "--recursive", "--line-number", "--extended-regexp"]
    argv += ["--include=*.py"]
    # -e, because a pattern may start with "-".
    argv += ["-e", pattern]

    return _grep(
        runner=runner,
        testbed_path=testbed_path,
        grep_args=argv,
        nothing_found=f"No definition of {name} found in the repository. "
                      f"It may come from a dependency; search_code shows "
                      f"where it is used.",
        could_not_run=f"Could not search for {name} in /testbed."
    )


def find_references(
        runner: LocalRunner | DockerManager,
        testbed_path: str,
        name: str,
        filepath: str,
        line: int,
        ) -> str:
    """Find where a function or a class is used.

    Only the Python files are searched. This is a text search: it also returns
    the name inside a comment or a string, and the uses of another function
    with the same name.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        name: Exact name of the function or class. Not a pattern.
        filepath: File of its definition.
        line: Line of its definition, which is left out of the result.

    Returns:
        One "<path>:<line> <content>" per use, or a sentence if there is none.

    Raises:
        ToolError: If the name is not valid, if the file is outside the
            repository, or if the search fails.
    """
    if not name.isidentifier():
        raise ToolError(
            f"{name} is not a function or class name. Give a plain "
            f"name, like validate_email, not a pattern or a path."
        )

    pattern = r"\b" f"{name}" r"\b"
    nothing_found = f"No reference to {name} found outside its definition."

    argv = ["grep", "--recursive", "--line-number"]
    argv += ["--include=*.py"]
    argv += ["-e", pattern]

    found = _grep(
        runner=runner,
        testbed_path=testbed_path,
        grep_args=argv,
        nothing_found=nothing_found,
        could_not_run=f"Could not search for references to {name}.",
    )

    # Same path format as in the results of grep.
    definition = resolve_path(filepath, testbed_path)

    # The last space matters: ":1" would also match ":12" and ":100".
    kept = [
        match
        for match in found.splitlines()
        if not match.startswith(f"{definition}:{line} ")
    ]

    return "\n".join(kept) if kept else nothing_found
