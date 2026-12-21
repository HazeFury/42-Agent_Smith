"""Tools that change the repository or run things in it (V.5.1, V.5.3)."""

import tempfile
from pathlib import Path

from src.core.exceptions import ToolError
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.paths import resolve_path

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
