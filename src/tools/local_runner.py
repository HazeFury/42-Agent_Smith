"""Run the commands on the host, without a container."""

import shutil
from pathlib import Path

from src.core.exceptions import AgentSmithException
from src.models.models_private import CommandResult
from src.tools.process import run_subprocess

# Same default value as DockerManager.
DEFAULT_TIMEOUT_SECONDS = 120.0


class LocalRunner:
    """Run the commands on the host, in a normal directory.

    It has the same methods as DockerManager, so the tools can use either one.
    The moulinette uses this mode to test the tools alone, with TESTBED_PATH.
    """

    def __init__(self, testbed_path: str) -> None:
        """Store the root of the repository.

        Args:
            testbed_path: Directory where the commands run by default.
        """
        self.testbed_path = testbed_path

    def exec_shell(
        self,
        command: str,
        workdir: str | None = None,
        inner_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        """Run a shell command on the host.

        Args:
            command: Command to run with ``bash``.
            workdir: Directory to run it from. None means the repository.
            inner_timeout: Seconds before the command is killed. None means
                DEFAULT_TIMEOUT_SECONDS.
            use_conda: Ignored: there is no conda here. It only exists to have
                the same arguments as DockerManager.

        Returns:
            The output, the exit code, and whether the command took too long.

        Raises:
            AgentSmithException: If bash or the directory does not exist.
        """
        return self._run(
            ["bash", "-c", command],
            workdir,
            inner_timeout or DEFAULT_TIMEOUT_SECONDS,
        )

    def exec_argv(
        self,
        argv: list[str],
        workdir: str | None = None,
    ) -> CommandResult:
        """Run a program on the host, without a shell.

        A program that fails does not raise: its exit code is in the result.

        Args:
            argv: The program and its arguments. A space or a ``;`` is safe.
            workdir: Directory to run it from. None means the repository.

        Returns:
            The output, the exit code, and whether the program took too long.

        Raises:
            AgentSmithException: If the program or the directory does not
                exist.
        """
        return self._run(argv, workdir, DEFAULT_TIMEOUT_SECONDS)

    def _run(
        self, argv: list[str], workdir: str | None, timeout: float
    ) -> CommandResult:
        """Run a program. If it cannot start, say what does not exist."""
        workdir = workdir or self.testbed_path
        try:
            return run_subprocess(argv=argv, timeout=timeout, cwd=workdir)
        except FileNotFoundError as err:
            # The program or the directory does not exist: err.filename says
            # which one.
            raise AgentSmithException(
                f"Could not run {argv[0]} in {workdir}: "
                f"{err.filename} does not exist."
            ) from err

    def copy_in(self, host_path: Path, container_path: str) -> None:
        """Copy a file to where the tools expect it.

        Args:
            host_path: File to copy.
            container_path: Where to put it. Here it is a real path of the
                host. An existing file is replaced.

        Raises:
            AgentSmithException: If the copy fails.
        """
        try:
            shutil.copy(host_path, container_path)
        except OSError as err:
            raise AgentSmithException(
                f"Could not copy {host_path} to {container_path}: {err}"
            ) from err
