"""Run an external command and return its result as a `CommandResult`.

All the SWE-bench tools run their commands (docker, bash, git) with
`run_subprocess`, in the container or on the host. The result always has
the same form:

- `stdout` and `stderr`: the output as text, kept even if the command
  failed or was killed;
- `exit_code`: the exit code of the command, or 124 if it was killed
  because it took too long;
- `timed_out`: True if the command took too long.

One exception: the `docker run` that keeps a container alive is started
by `open_docker_client`, because it must stay open during the whole task.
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
    """Run a program and capture its output.

    A program that fails does not raise: its exit code is in the result.

    Args:
        argv: The program and its arguments, as a list. No shell reads
            them, so a space or a `;` in a file name is safe.
        timeout: Seconds before the command is killed.
        cwd: Directory to run it from. None means the current one.
        stdin: What the command reads on its standard input. Empty by
            default.

    Returns:
        The output, the exit code, and whether the command timed out.

    Raises:
        FileNotFoundError: If the program does not exist.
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
