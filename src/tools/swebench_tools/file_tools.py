import tempfile
from pathlib import Path

from src.core.exceptions import ToolError
from src.models.models_private import CommandResult
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import EXCLUDED_DIRS, truncate
from src.tools.swebench_tools.paths import resolve_path, to_prompt_path


MAX_LINES_TO_READ = 200
MAX_LINES_TO_LIST = 200

#: Parses the file named by its first argument, prints "line N: why" and
#: exits non-zero if Python could not read it. Parsed, not imported: the
#: file comes from the model, and importing it would run it. ast.parse
#: also writes no __pycache__, where py_compile would leave one in the
#: repository.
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


def edit_file(
        runner: LocalRunner | DockerManager,
        testbed_path: str,
        filepath: str,
        old_str: str,
        new_str: str,
        ) -> str:
    """Replace one exact piece of text in a file.

    The text is replaced literally, so brackets, dots and backslashes
    stand for themselves. It must appear exactly once: appearing twice
    is refused rather than guessed, since editing the wrong one would
    change code that was never read.

    A Python file is parsed after the edit. A broken file is reported
    but kept, so that it can be repaired by a second call.

    Args:
        runner: Where the command runs, container or host.
        testbed_path: Real repository root.
        filepath: The file to change, under /testbed.
        old_str: The text to replace, copied exactly, spaces included.
        new_str: What to put in its place. Empty deletes old_str.

    Returns:
        A line saying the edit was made, and the syntax error it
        introduced if it introduced one.

    Raises:
        ToolError: If the file cannot be read, if old_str is absent or
            appears more than once, or if the write fails.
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
            # !r prints the repr: quoted, with "\n" and "\t" written
            # out. The usual cause of a miss is invisible, a trailing
            # space or a tab taken for spaces, and plain {old_str}
            # would hide it.
            f"{old_str!r} is not in {filepath}. Read the file again: "
            f"the text must match exactly, spaces included."
        )
    if occurrences > 1:
        raise ToolError(
            f"{old_str!r} appears {occurrences} times in {filepath}. "
            f"Give more surrounding lines to point at one place."
        )

    new_content = content.replace(old_str, new_str)

    # Through a file because docker cp carries a file, not text, which
    # also keeps new_str out of any command line. A directory rather
    # than a temporary file: it cleans itself up even when the copy
    # fails, and the file inside keeps the usual mode, where a
    # temporary file would force 0600 onto the repository.
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir) / Path(real_path).name
        tmp_path.write_text(new_content, encoding="utf-8")
        runner.copy_in(tmp_path, real_path)

    # Only Python files: a perfectly good .rst or .cfg does not parse,
    # and the model would be sent to fix an error it did not make.
    if not real_path.endswith(".py"):
        return f"Edited {filepath}."

    checked = runner.exec_argv(["python3", "-c", SYNTAX_CHECK, real_path])
    if not checked.success:
        # Said, not undone: the file really did change, and telling the
        # model otherwise would send it to repeat an edit whose old_str
        # is already gone.
        return (
            f"Edited {filepath}, but it introduced a SyntaxError: "
            f"{checked.stderr.strip()}. Fix it with another edit_file."
        )
    return f"Edited {filepath}."
