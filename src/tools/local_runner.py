"""Run commands on the host, when there is no container at all."""

import shutil
from pathlib import Path

from src.core.exceptions import AgentSmithException
from src.models.models_private import CommandResult
from src.tools.process import run_subprocess

#: Used when a caller gives no delay of its own. Same value as
#: DockerManager's host backstop, so that a tool behaves the same in
#: both modes when it asks for nothing.
DEFAULT_TIMEOUT_SECONDS = 120.0


class LocalRunner:
    """Run commands on the host, against a repository on disk.

    Mirrors DockerManager's exec_argv() so that the tools do not need
    to know which of the two they were given. Used when the grader
    tests the MCP server in isolation, with TESTBED_PATH pointing at a
    plain directory and no container anywhere.
    """

    def __init__(self, testbed_path: str) -> None:
        self.testbed_path = testbed_path

    def exec_shell(
        self,
        command: str,
        workdir: str | None = None,
        inner_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        """Run a shell command on the host. Mirrors exec_shell().

        Args:
            command: Shell command, run by ``bash -c``.
            workdir: Directory to run it from; the repository root by
                default.
            inner_timeout: Seconds before the command is killed. The
                name comes from DockerManager, where it tells the
                container-side limit from the host one; here there is
                only one. None means DEFAULT_TIMEOUT_SECONDS.
            use_conda: Accepted and ignored. There is no conda
                environment to activate on the host; the parameter
                exists so that a tool can call either runner with the
                same arguments.

        Returns:
            The command's output, its exit status, and whether it was
            killed for exceeding its time.

        Raises:
            AgentSmithException: If bash or the working directory is
                missing.
        """
        return self.exec_argv(
            ["bash", "-c", command],
            workdir=workdir,
            inner_timeout=inner_timeout
        )

    def exec_argv(
        self,
        argv: list[str],
        workdir: str | None = None,
        inner_timeout: float | None = None,
    ) -> CommandResult:
        """Run a program on the host, without any shell.

        A command that fails is not an error: a grep with no match and
        a failing test both exit non-zero, and both are information the
        caller needs.

        Args:
            argv: Program and its arguments, as a list, so that a
                filename with a space or a `;` is safe.
            workdir: Directory to run it from; the repository root by
                default.
            inner_timeout: Seconds before the command is killed. None
                means DEFAULT_TIMEOUT_SECONDS.

        Returns:
            The command's output, its exit status, and whether it was
            killed for exceeding its time.

        Raises:
            AgentSmithException: If the program or the working
                directory is missing.
        """
        workdir = workdir or self.testbed_path
        try:
            return run_subprocess(
                argv=argv,
                timeout=inner_timeout or DEFAULT_TIMEOUT_SECONDS,
                cwd=workdir,
            )
        except FileNotFoundError as err:
            # Two causes arrive here: the program does not exist, or the
            # working directory does not. err.filename names whichever
            # the OS could not find, so the message stays true to both.
            raise AgentSmithException(
                f"Could not run {argv[0]} in {workdir}: "
                f"{err.filename} does not exist."
            ) from err

    def copy_in(self, host_path: Path, container_path: str) -> None:
        """Put a file where the tools expect it.

        Mirrors DockerManager.copy_in(), which crosses into the
        container with `docker exec`. On the host there is no container
        to cross, so this is a plain copy. It exists so that a tool
        writes a file the same way in both modes.

        Args:
            host_path: File on this machine to copy.
            container_path: Where to put it. The name comes from
                DockerManager, where it is a path inside the container;
                here it is a real path on the host, as resolve_path()
                returns it. An existing file is overwritten, and the
                parent directory must already exist.

        Raises:
            AgentSmithException: If the copy fails, for example because
                the host file or the parent directory is missing. The
                Docker twin raises DockerError, a subclass of this one,
                so a caller catches the same type in both modes.
        """
        try:
            shutil.copy(host_path, container_path)
        except OSError as err:
            raise AgentSmithException(
                f"Could not copy {host_path} to {container_path}: {err}"
            ) from err
