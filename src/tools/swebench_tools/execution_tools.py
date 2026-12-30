"""Tools that run commands in the repository (subject, V.5.3)."""

import re
import tempfile
from pathlib import Path

from src.core.exceptions import AgentSmithException, ToolError
from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import truncate
from src.tools.swebench_tools.paths import PROMPT_ROOT, resolve_path

# The tests of a big project can take several minutes.
RUN_TESTS_TIMEOUT_SECONDS = 300.0

# Shorter than the tests: a blocked command only wastes time.
RUN_COMMAND_TIMEOUT_SECONDS = 100.0

# Commands that can destroy the work, with advice for the LLM. This only
# prevents mistakes: the real protection is the container. A simple `rm file`
# is allowed, so that the LLM can delete its own test scripts.
DESTRUCTIVE_COMMANDS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), advice)
    for pattern, advice in (
        (
            r"\brm\s+(?:-\S*\s+)*(?:-[a-zA-Z]*[rR][a-zA-Z]*|--recursive)\b",
            "recursive rm. Delete a single file by name, or use edit_file.",
        ),
        (
            r"\bgit\s+reset\s+(?:\S+\s+)*--hard\b",
            "git reset --hard would erase every edit made so far.",
        ),
        (
            r"\bgit\s+clean\b",
            "git clean would delete the files created so far.",
        ),
        (
            r"\bgit\s+(?:checkout|restore)\s+(?:\S+\s+)*(?:--\s+)?\.(?:\s|$)",
            "this would discard every edit. Undo one file with "
            "`git checkout -- <file>`.",
        ),
        (
            r"\bgit\s+stash\b",
            "git stash hides the edits, and get_patch would come back empty.",
        ),
        (
            r"\b(?:sudo|mkfs\S*|shutdown|reboot|halt|poweroff)\b",
            "this is outside the task.",
        ),
        (
            r"\bdd\s+[^|;&]*\bof=/dev/",
            "writing to a device is outside the task.",
        ),
        (
            r">\s*/dev/(?:sd|nvme|hd)",
            "writing to a device is outside the task.",
        ),
    )
)

# Outside /testbed, or get_patch would add this file to the patch.
EVAL_SCRIPT_PATH = "/tmp/eval.sh"
START_MARKER = ">>>>> Start Test Output"
END_MARKER = ">>>>> End Test Output"
MAX_LINES_TO_REPORT = 200


def run_tests(
    runner: LocalRunner | DockerManager,
    eval_script: str,
    inner_timeout: float = RUN_TESTS_TIMEOUT_SECONDS,
) -> str:
    """Run the evaluation script of the task and report the tests.

    Only the output of the tests is returned. The rest of the script prints
    thousands of lines that would waste the tokens of the LLM.

    Args:
        runner: Runs the commands, in the container or on the host.
        eval_script: Text of the script.
        inner_timeout: Seconds before the tests are stopped.

    Returns:
        The end of the test output, where the failures and the summary are. A
        message comes first if the tests took too long or were not found.
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir) / "eval.sh"
        tmp_path.write_text(eval_script, encoding="utf-8")
        runner.copy_in(tmp_path, EVAL_SCRIPT_PATH)

    # 2>&1 is needed: the markers are written on stderr (by `set -x`) and the
    # tests on stdout. Together, they stay in order.
    # No conda here: the script starts it by itself.
    script_result = runner.exec_shell(
        f"bash {EVAL_SCRIPT_PATH} 2>&1",
        inner_timeout=inner_timeout,
        use_conda=False,
    )
    output = script_result.stdout

    # Checked before the markers: after a timeout, the end marker is missing,
    # and the LLM must know the real reason.
    if script_result.timed_out:
        return (
            f"Tests did not finish within {inner_timeout:.0f}s. The "
            f"output so far:\n"
            + truncate(output, MAX_LINES_TO_REPORT, keep="tail")
        )

    # A marker is only a part of its line: `+ : '>>>>> Start Test Output'`. So
    # the text is cut by whole lines.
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
            "output:\n" + truncate(output, MAX_LINES_TO_REPORT, keep="tail")
        )

    # The errors and the summary are at the end.
    return truncate(inside.strip(), MAX_LINES_TO_REPORT, keep="tail")


def get_patch(runner: LocalRunner | DockerManager) -> str:
    """Return all the changes of the repository as a patch.

    ``git add -A`` comes first: without it, the new files would be missing. The
    patch is never shortened, because it is the final answer.

    Args:
        runner: Runs the commands, in the container or on the host.

    Returns:
        The patch, or a sentence if nothing was changed.

    Raises:
        ToolError: If git fails.
    """
    result = runner.exec_shell(
        "git add -A && git -c core.fileMode=false diff HEAD",
        use_conda=False,
    )

    # Checked before the empty patch: when git fails, it prints nothing too.
    if not result.success:
        raise ToolError(f"Could not read the patch: {result.stderr.strip()}")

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
    """Run a shell command in the repository.

    A command that fails is not an error: its exit code is in the result.

    Args:
        runner: Runs the commands, in the container or on the host.
        testbed_path: Real root of the repository.
        command: Command to run. Pipes, ``&&`` and redirections work.
        workdir: Directory to run it from.
        inner_timeout: Seconds before the command is stopped.

    Returns:
        Three parts: exit_code, stdout and stderr. Only the end of a long
        output is kept.

    Raises:
        ToolError: If the command is forbidden, or if ``workdir`` does not
            exist or is outside the repository.
    """
    for pattern, advice in DESTRUCTIVE_COMMANDS:
        if pattern.search(command):
            raise ToolError(f"Command refused: {advice}")

    real_workdir = resolve_path(workdir, testbed_path)

    try:
        # Conda is on by default: the LLM may run Python here.
        result = runner.exec_shell(
            command, workdir=real_workdir, inner_timeout=inner_timeout
        )
    except AgentSmithException as err:
        # The LLM reads a ToolError, so it can try another directory.
        raise ToolError(str(err)) from err

    # The LLM could read 124 as a normal error, so say it in words.
    exit_line = (
        f"timed out after {inner_timeout:g}s"
        if result.timed_out
        else str(result.exit_code)
    )
    # Cut each output separately, to keep the titles and the exit code.
    stdout = truncate(result.stdout, MAX_LINES_TO_REPORT, keep="tail").rstrip(
        "\n"
    )
    stderr = truncate(result.stderr, MAX_LINES_TO_REPORT, keep="tail").rstrip(
        "\n"
    )

    # Without "(empty)", the LLM could think that something is missing.
    return (
        f"--- exit_code ---\n{exit_line}\n"
        f"--- stdout ---\n{stdout or '(empty)'}\n"
        f"--- stderr ---\n{stderr or '(empty)'}"
    )
