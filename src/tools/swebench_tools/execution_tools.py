"""Tools that change the repository or run things in it (V.5.1, V.5.3)."""

import re
import tempfile
from pathlib import Path

from src.core.exceptions import AgentSmithException, ToolError
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import truncate
from src.tools.swebench_tools.paths import PROMPT_ROOT, resolve_path

#: Tests of a large repository take minutes, not seconds. The agent
#: passes its own value, so that the budget of a run stays in one place.
RUN_TESTS_TIMEOUT_SECONDS = 300.0

#: Shorter than the tests: what the model runs here is meant to answer
#: quickly, and a command that hangs costs it a step for nothing.
RUN_COMMAND_TIMEOUT_SECONDS = 100.0

#: Commands that destroy work or leave the repository, as (pattern,
#: advice). A first barrier, not a sandbox: a pattern on text can be
#: dodged (`sh -c`, a script), and the disposable container remains
#: what really limits the damage. What it catches is the honest
#: mistake, the one a model makes while trying to "start clean". Plain
#: `rm file` and `rm -f file` stay allowed: the model deletes its own
#: scratch scripts in /tmp.
DESTRUCTIVE_COMMANDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), advice)
    for pattern, advice in (
        (r"\brm\s+(?:-\S*\s+)*(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\b",
         "recursive rm. Delete a single file by name, or use edit_file."),
        (r"\bgit\s+reset\s+(?:\S+\s+)*--hard\b",
         "git reset --hard would erase every edit made so far."),
        (r"\bgit\s+clean\b",
         "git clean would delete the files created so far."),
        (r"\bgit\s+(?:checkout|restore)\s+(?:\S+\s+)*(?:--\s+)?\.(?:\s|$)",
         "this would discard every edit. Undo one file with "
         "`git checkout -- <file>`."),
        (r"\bgit\s+stash\b",
         "git stash hides the edits, and get_patch would come back "
         "empty."),
        (r"\b(?:sudo|mkfs\S*|shutdown|reboot|halt|poweroff)\b",
         "this is outside the task."),
        (r"\bdd\s+[^|;&]*\bof=/dev/",
         "writing to a device is outside the task."),
        (r">\s*/dev/(?:sd|nvme|hd)",
         "writing to a device is outside the task."),
    )
)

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
#: Where the eval_script is put before being run. Outside /testbed on
#: purpose: get_patch does `git add -A`, so a file left in the
#: repository would end up in the patch that gets graded.
EVAL_SCRIPT_PATH = "/tmp/eval.sh"
START_MARKER = ">>>>> Start Test Output"
END_MARKER = ">>>>> End Test Output"
MAX_LINES_TO_REPORT = 200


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


def run_tests(
        runner: LocalRunner | DockerManager,
        eval_script: str,
        inner_timeout: float = RUN_TESTS_TIMEOUT_SECONDS,
        ) -> str:
    """Run the evaluation script of the task and report the tests.

    The script runs whole: it restores the test files before and
    after, so only a real fix makes the tests pass. Only the test
    output is reported. The rest is thousands of lines of conda, git
    and command traces, and an observation is paid again at every
    later step.

    Args:
        runner: Where the command runs, container or host.
        eval_script: The script of the task, as text.
        inner_timeout: How long to let the tests run.

    Returns:
        The test output, cut from the end if long, where the failures
        and the summary are. A raw tail with a note when the script
        timed out or printed no markers.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir) / "eval.sh"
        tmp_path.write_text(eval_script, encoding="utf-8")
        runner.copy_in(tmp_path, EVAL_SCRIPT_PATH)

    # 2>&1 is required: the script writes its markers with `:`, which
    # prints nothing, so they appear only in the trace `set -x` sends
    # to stderr, while the tests write on stdout. Merged, both end up
    # in one stream, in order.
    #
    # A redirection needs a shell. No conda: the script activates its
    # own environment in its first lines, and a CONDA_ACTIVATE prefix
    # would have to succeed before bash even reads it.
    script_result = runner.exec_shell(
        f"bash {EVAL_SCRIPT_PATH} 2>&1",
        inner_timeout=inner_timeout,
        use_conda=False,
    )
    output = script_result.stdout

    # Before the markers: a run cut in half has the first and not the
    # second, and "markers not found" would hide the real cause. Tests
    # believed failed send the model to fix code that works.
    if script_result.timed_out:
        return (
            f"Tests did not finish within {inner_timeout:.0f}s. The "
            f"output so far:\n"
            + truncate(output, MAX_LINES_TO_REPORT, keep="tail")
        )

    # Whole lines: a marker arrives wrapped in its trace,
    # `+ : '>>>>> Start Test Output'`, so cutting on the marker alone
    # would leave the `+ : '` and the closing quote. A later start
    # marker drops what an earlier one collected.
    collected: list[str] = []
    started = False
    inside = None
    for line in output.splitlines():
        if START_MARKER in line:
            collected, started = [], True
        elif END_MARKER in line and started:
            inside = "\n".join(collected)
            break
        elif started:
            collected.append(line)

    if inside is None:
        return (
            "Test output markers not found, showing the end of the raw "
            "output:\n"
            + truncate(output, MAX_LINES_TO_REPORT, keep="tail")
        )

    # keep="tail": a test run ends with its failures and its summary.
    return truncate(inside.strip(), MAX_LINES_TO_REPORT, keep="tail")


def get_patch(runner: LocalRunner | DockerManager) -> str:
    """Return the agent's work as a patch, the way it will be graded.

    `git add -A` first: without it a file the agent created is left
    out of the diff, and nothing says so. core.fileMode=false drops
    the permission noise Docker adds. The output is never cut: it is
    the answer itself.

    Args:
        runner: Where the command runs, container or host.

    Returns:
        The patch, or a sentence when nothing has been changed yet.

    Raises:
        ToolError: If git could not run.
    """
    result = runner.exec_shell(
        "git add -A && git -c core.fileMode=false diff HEAD",
        use_conda=False,
    )

    # Before the empty check: a git that failed also prints nothing,
    # and "the patch is empty" would send the agent to redo work it
    # has already done.
    if not result.success:
        raise ToolError(
            f"Could not read the patch: {result.stderr.strip()}"
        )

    if not result.stdout.strip():
        return (
            "The patch is empty: nothing has been changed in the "
            "repository yet. Use edit_file before asking for it."
        )
    return result.stdout


def run_command(
        runner: LocalRunner | DockerManager,
        testbed_path: str,
        command: str,
        workdir: str = PROMPT_ROOT,
        inner_timeout: float = RUN_COMMAND_TIMEOUT_SECONDS,
        ) -> str:
    """Run a shell command in the repository and report all of it.

    The way out when the other tools are not enough: a real shell, so
    `&&`, pipes and redirections all work. A command that fails is not
    an error here, it is the answer: its exit code is reported like the
    rest.

    Args:
        runner: Where the command runs, container or host.
        testbed_path: Real repository root.
        command: The shell command to run.
        workdir: Where to run it, under /testbed.
        inner_timeout: How long to let it run.

    Returns:
        Three sections: exit_code, stdout and stderr. Each stream is
        cut from its end if long, the three headings always stay.

    Raises:
        ToolError: If the command is on the blocklist, if workdir is
            outside the repository or does not exist.
    """
    # Before anything runs, and a ToolError: the model reads the reason
    # as an observation and takes another way.
    for pattern, advice in DESTRUCTIVE_COMMANDS:
        if pattern.search(command):
            raise ToolError(f"Command refused: {advice}")

    real_workdir = resolve_path(workdir, testbed_path)

    try:
        # Conda stays on, the default: this is the one tool where the
        # model runs Python with no script to set the environment up.
        result = runner.exec_shell(
            command, workdir=real_workdir, inner_timeout=inner_timeout
        )
    except AgentSmithException as err:
        # A missing workdir stops the whole step as an AgentSmithError.
        # The model can recover from it by naming another one, so it
        # arrives as an observation instead.
        raise ToolError(str(err)) from err

    # 124 is the exit code of a command killed for being too long, a
    # GNU convention the model would read as a plain failure.
    exit_line = (
        f"timed out after {inner_timeout:g}s"
        if result.timed_out
        else str(result.exit_code)
    )
    # Each stream on its own, never the whole block: cutting the block
    # from the end would drop the headings and the exit code with them.
    # rstrip: a stream ends with a newline, which would show up as a
    # blank line between two sections. Only the end, so that indented
    # output keeps its shape.
    stdout = truncate(
        result.stdout, MAX_LINES_TO_REPORT, keep="tail"
    ).rstrip("\n")
    stderr = truncate(
        result.stderr, MAX_LINES_TO_REPORT, keep="tail"
    ).rstrip("\n")

    # "(empty)" rather than nothing: a blank section reads like a tool
    # that lost something.
    return (
        f"--- exit_code ---\n{exit_line}\n"
        f"--- stdout ---\n{stdout or '(empty)'}\n"
        f"--- stderr ---\n{stderr or '(empty)'}"
    )
