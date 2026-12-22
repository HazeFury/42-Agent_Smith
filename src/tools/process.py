"""Single entry point turning a subprocess run into a `CommandResult`.

Every external command of the SWE-bench tools (docker, bash, git) goes
through `run_subprocess` here, so that the three things a caller reads
back are produced in exactly one place:

- `stdout` / `stderr`, always decoded as UTF-8 with invalid bytes
  replaced, and kept even when the command failed or was killed;
- `exit_code`, with `TIMEOUT_EXIT_CODE` (124, the status GNU coreutils'
  `timeout` uses) when this process killed the command itself;
- `timed_out`, the one flag that distinguishes "took too long" from
  "ran and returned non-zero".

Shared by `run_docker_command` (container mode) and `LocalRunner` (host
mode): because both build their result here, a timeout, a partial
output and an exit code mean the same thing whichever mode is used, and
neither mode raises on a command that simply fails.
"""

import subprocess

from src.core.logger import get_logger
from src.models.models_private import CommandResult

logger = get_logger(__name__)

#: Exit status GNU coreutils' `timeout` returns when it killed the
#: command for exceeding its limit. Reused here for a command this
#: process killed itself, so that both paths report a timeout the same
#: way.
TIMEOUT_EXIT_CODE = 124


def run_subprocess(
    argv: list[str],
    timeout: float,
    cwd: str | None = None,
    stdin: bytes = b"",
) -> CommandResult:
    """Run a program, capture its output, never raise on failure.

    Args:
        argv: Program and its arguments, as a list: no shell is
            involved, so a filename with a space or a `;` is safe.
        timeout: Seconds before this process kills the command.
        cwd: Directory to run it from. None means the current one.
        stdin: What the command reads on its standard input. Empty by
            default, so that a command waiting for input ends at once.

    Returns:
        The command's output, its exit status, and whether it was
        killed for exceeding its time.

    Raises:
        FileNotFoundError: If argv[0] does not exist. Left to the
            caller, which alone knows what was missing.
    """
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            check=False,
            timeout=timeout,
            cwd=cwd,
            input=stdin,
        )
    except subprocess.TimeoutExpired as err:
        # Quand une commande est tuee, on recupere ce qu'elle avait
        # deja dit, en se protegeant des deux facons dont cette
        # recuperation peut echouer : l'absence totale de donnees
        # (or b"", b = bytes) et des donnees coupees en plein milieu
        #  errors="replace" évite un plantage si un caractère est illisible.
        partial_out = (err.stdout or b"").decode("utf-8", errors="replace")
        partial_err = (err.stderr or b"").decode("utf-8", errors="replace")
        notice = f"{' '.join(argv)} was killed after {timeout}s."
        logger.error(f"{notice} Partial stderr: {partial_err.strip()}")
        return CommandResult(
            stdout=partial_out,
            stderr=f"{notice}\n{partial_err}" if partial_err else notice,
            exit_code=TIMEOUT_EXIT_CODE,
            timed_out=True,
        )

    stdout = completed.stdout.decode("utf-8", errors="replace")
    stderr = completed.stderr.decode("utf-8", errors="replace")

    if completed.returncode != 0:
        # debug, not warning: here a non-zero code is usually normal. A
        # grep with no match, an `image inspect` on a missing image and a
        # failing test all exit non-zero, and the caller wants to know.
        # As warnings they hide the only real one (the pull) and fill the
        # logs over 30 iterations. To see them:
        # AGENT_SMITH_LOG_LEVEL=DEBUG
        logger.debug(
            f"{' '.join(argv)} failed "
            f"(exit {completed.returncode}): {stderr.strip()}"
        )

    return CommandResult(
        stdout=stdout, stderr=stderr, exit_code=completed.returncode
    )
