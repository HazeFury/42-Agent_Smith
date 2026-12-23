from pathlib import PurePosixPath

from src.core.exceptions import ToolError
from src.models.models_private import CommandResult
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import EXCLUDED_DIRS, truncate
from src.tools.swebench_tools.paths import resolve_path, to_prompt_path

MAX_LINES_TO_SEARCH = 200
#: grep says "I found nothing" with 1, and "I could not run" with 2 or
#: more. Finding nothing is an answer, not a failure.
GREP_NO_MATCH = 1
#: What makes a file name a pattern instead of a plain name.
GLOB_CHARACTERS = "*?["


def _grep(
    runner: LocalRunner | DockerManager,
    testbed_path: str,
    grep_args: list[str],
    nothing_found: str,
    could_not_run: str,
    search_root: str | None = None,
) -> str:
    """Run one grep and turn its output into the format of V.5.2.

    The three search tools differ only by their pattern: the exit
    codes, the path translation and the truncation are the same, and
    live here so that they cannot drift apart.

    search_root is the real path of the file or directory to search;
    None searches the whole repository.
    """
    argv = list(grep_args)
    for excluded in EXCLUDED_DIRS:
        argv += [f"--exclude-dir={excluded}"]
    # The place to search comes last, once: given twice, grep walks it
    # twice and every match is reported twice.
    argv += [search_root or testbed_path]

    result: CommandResult = runner.exec_argv(argv)

    if result.exit_code == GREP_NO_MATCH:
        return nothing_found
    if not result.success:
        raise ToolError(could_not_run)

    matches = []
    for line in result.stdout.splitlines():
        # grep writes "<path>:<line>:<content>"; the subject asks for
        # "<path>:<line> <content>". maxsplit=2 keeps the colons the
        # content may hold.
        path, number, content = line.split(":", 2)
        matches.append(
            f"{to_prompt_path(path, testbed_path)}:{number} {content}"
        )

    return truncate("\n".join(matches), MAX_LINES_TO_SEARCH)


def _split_file_pattern(file_pattern: str) -> tuple[str, str]:
    """Separate where to search from which file names to keep.

    grep --include compares file names only, never paths. The path in
    front of the first "*" is therefore the place to search, and the
    last part is the file name pattern:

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
    """Search the repository for lines matching a pattern.

    The whole repository is searched, unless file_pattern narrows it.
    .git, .venv and __pycache__ are left out.

    Args:
        runner: Where the command runs, container or host.
        testbed_path: Real repository root.
        pattern: What to look for inside the files, as a regular
            expression, like grep: "." is any character, "^" the start
            of a line.
        file_pattern: Which files to look in: a file name pattern,
            like "*.py", the path of a file or a directory, or both,
            like "src/*.py". Not a regular expression. "*" looks
            everywhere. Subdirectories are always included.

    Returns:
        One match per line, as "<path>:<line> <content>", with paths
        under /testbed. A sentence when nothing matches. Cut down to
        MAX_LINES_TO_SEARCH lines, with a marker saying how many were
        left out.

    Raises:
        ToolError: If the path does not exist or leaves the repository,
            or if the search itself cannot run.
    """
    where, name_pattern = _split_file_pattern(file_pattern)
    search_root = resolve_path(where, testbed_path)
    # Said apart from "no match": the model would otherwise conclude that
    # the text is absent from a file it only misnamed.
    if not runner.exec_argv(["test", "-e", search_root]).success:
        raise ToolError(
            f"{where} does not exist in the repository. Use list_files, or "
            f"search everywhere with a file name pattern like *.py."
        )

    # --with-filename: grep leaves the path out when given a single file.
    argv = ["grep", "--recursive", "--line-number", "--with-filename"]
    argv += [f"--include={name_pattern}"]
    # -e: a pattern starting with "-" is a pattern, not an option.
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

    Only Python files are searched, and the whole repository is
    searched: a definition can be anywhere. Methods inside a class and
    async functions are found too. A name that only looks alike is not
    returned: searching "validate" does not give "validate_email".

    Args:
        runner: Where the command runs, container or host.
        testbed_path: Real repository root.
        name: A plain function or class name, like "validate_email".
            Not a pattern: "foo.bar" and "a[" are refused.

    Returns:
        One line per definition, as "<path>:<line> <content>", with
        paths under /testbed. A sentence when the name is defined
        nowhere, which often means it comes from a dependency.

    Raises:
        ToolError: If name is not a plain name, or if the search
            itself cannot run.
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
    # --extended-regexp: without it "(def|class)" is taken literally,
    # and grep quietly finds nothing at all.
    argv = ["grep", "--recursive", "--line-number", "--extended-regexp"]
    argv += ["--include=*.py"]
    # -e: a pattern starting with "-" is a pattern, not an option.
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

    Only Python files are searched. Calls, imports and uses as a value
    are all returned: they are all places that break if the symbol
    changes. The definition the caller points at is left out, since it
    is not a use of itself.

    Two limits, both of a text search. A same-named definition
    elsewhere is returned, which is usually an override and worth
    seeing. The name inside a string or a comment is returned too, as
    grep cannot tell code from text.

    Args:
        runner: Where the command runs, container or host.
        testbed_path: Real repository root.
        name: A plain function or class name. Not a pattern.
        filepath: The file the definition is in, as
            search_function_or_class_definition_in_code showed it.
        line: Its line in that file. Together with filepath it only
            says which line to leave out: a text search cannot tell two
            same-named symbols apart, so uses of both are returned.

    Returns:
        One line per use, as "<path>:<line> <content>", with paths
        under /testbed. A sentence when the name is used nowhere else.

    Raises:
        ToolError: If name is not a plain name, if filepath is outside
            the repository, or if the search itself cannot run.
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

    real_path = resolve_path(filepath, testbed_path)
    definition = to_prompt_path(real_path, testbed_path)

    # The trailing space matters: without it, ":1 " would also drop
    # ":12" and ":100".
    kept = [
        match
        for match in found.splitlines()
        if not match.startswith(f"{definition}:{line} ")
    ]

    return "\n".join(kept) if kept else nothing_found
