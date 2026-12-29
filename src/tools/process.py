"""Run a command and return its result as a CommandResult.

All the SWE-bench tools use run_subprocess(), in the container or on the host.
The only exception is the ``docker run`` command that keeps the container
alive: see open_docker_client().
"""

import subprocess

from src.core.logger import get_logger
from src.models.models_private import CommandResult

logger = get_logger(__name__)

# Same exit code as the Linux `timeout` command.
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
        argv: The program and its arguments. No shell reads them, so a space or
            a ``;`` is safe.
        timeout: Seconds before the program is killed.
        cwd: Directory to run it from. None means the current one.
        stdin: What the program reads on its standard input.

    Returns:
        The output, the exit code (124 after a timeout), and whether the
        program took too long.

    Raises:
        FileNotFoundError: If the program or ``cwd`` does not exist.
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
        # Keep what the program printed before the timeout. It can be None, or
        # cut in the middle of a character.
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
        # Not a warning: an error code is often normal here, for example when
        # grep finds nothing or when a test fails.
        logger.debug(
            f"{' '.join(argv)} failed "
            f"(exit {completed.returncode}): {stderr.strip()}"
        )

    return CommandResult(
        stdout=stdout, stderr=stderr, exit_code=completed.returncode
    )
