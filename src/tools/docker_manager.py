"""The Docker container of a SWE-bench task."""

from __future__ import annotations

import os
import select
import shlex
import subprocess
from pathlib import Path
from types import TracebackType

from src.core.exceptions import DockerError
from src.core.logger import get_logger
from src.models.models_private import CommandResult
from src.tools.process import TIMEOUT_EXIT_CODE, run_subprocess

logger = get_logger(__name__)

DEFAULT_HOST_TIMEOUT_SECONDS = 120.0
# Stops a download that never ends. With a fast connection, an image takes 10
# to 30 s.
PULL_TIMEOUT_SECONDS = 1800.0
# Where the repository is, in every SWE-bench image.
TESTBED_PATH = "/testbed"
# The repository is only installed in this conda environment. Without it, the
# tests fail with an import error.
CONDA_ACTIVATE = (
    "source /opt/miniconda3/bin/activate && conda activate testbed"
)

# 128 + 9: the command was stopped by SIGKILL.
SIGKILL_EXIT_CODE = 137
# `timeout` first sends SIGTERM (124). If the command does not stop, it sends
# SIGKILL (137).
TIMEOUT_EXIT_CODES = (TIMEOUT_EXIT_CODE, SIGKILL_EXIT_CODE)
# Time between SIGTERM and SIGKILL.
SIGKILL_GRACE_SECONDS = 5
# Extra time for the host, so that the limit in the container always comes
# first.
DOCKER_CLIENT_GRACE_SECONDS = 15.0


# The grader sends SIGKILL 10 s after SIGTERM: the cleanup must be faster.
CLEANUP_TIMEOUT_SECONDS = 8.0
# A short wait is enough: the client ends by itself anyway.
CLIENT_EXIT_TIMEOUT_SECONDS = 1.0
# `cat` sends this line back, which proves that the container runs.
READY_LINE = b"ready\n"


def run_docker_command(
    args: list[str],
    timeout: float = DEFAULT_HOST_TIMEOUT_SECONDS,
    stdin: bytes = b"",
) -> CommandResult:
    """Run a ``docker`` command and capture its output.

    A command that fails or takes too long does not raise.

    Args:
        args: Arguments of docker, such as ["image", "inspect", "python:3.11"].
        timeout: Seconds before the command is killed.
        stdin: What the command reads on its standard input.

    Returns:
        The output, the exit code, and whether the command took too long.

    Raises:
        DockerError: If docker is not installed.
    """
    try:
        return run_subprocess(
            argv=["docker", *args],
            timeout=timeout,
            stdin=stdin,
        )

    except FileNotFoundError as err:
        raise DockerError(
            "The 'docker' executable was not found on PATH. Install Docker "
            "Engine, or check that /usr/bin/docker is reachable."
        ) from err


def open_docker_client(args: list[str]) -> subprocess.Popen[bytes]:
    """Start a ``docker`` command and leave it running in the background.

    Args:
        args: Arguments of docker.

    Returns:
        The running command. Closing its ``stdin`` closes the input of the
        container.
    """
    return subprocess.Popen(
        ["docker", *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        # In its own group, because the grader sends its signals to the whole
        # group of the agent. A client killed too early could leave a container
        # behind.
        start_new_session=True,
    )


def wait_until_ready(
    client: subprocess.Popen[bytes], timeout: float
) -> CommandResult:
    """Send a line to the container and wait for ``cat`` to send it back.

    Args:
        client: The running ``docker run`` command.
        timeout: Seconds to wait for the answer.

    Returns:
        A success if the container answered, else the error.
    """
    assert client.stdin is not None and client.stdout is not None
    try:
        client.stdin.write(READY_LINE)
    except BrokenPipeError:
        pass  # The client is already gone: its error is read below.
    readable, _, _ = select.select([client.stdout], [], [], timeout)
    if not readable:
        return CommandResult(
            stderr=f"no answer after {timeout}s",
            exit_code=TIMEOUT_EXIT_CODE,
            timed_out=True,
        )
    if client.stdout.read(len(READY_LINE)):
        return CommandResult()
    # The output ended without an answer: `docker run` failed.
    _, stderr = client.communicate()
    return CommandResult(
        stderr=stderr.decode("utf-8", errors="replace"),
        exit_code=client.returncode or 1,
    )


class DockerManager:
    """Create, use and remove the container of one SWE-bench task.

    After a normal end, an error, SIGTERM or Ctrl+C, stop() removes the
    container. After ``kill -9``, no code can run: Linux closes the input of
    the container, its ``cat`` ends, and ``--rm`` removes it.

    Attributes:
        image: Docker image of the container.
        container_name: Unique name, made of the task and the process id.
    """

    def __init__(self, image: str, instance_id: str = "task") -> None:
        """Store the image. The container is not started yet.

        Args:
            image: Full name of the image, from ``task.json``.
            instance_id: Identifier of the task, used in the container name.
        """
        self.image = image
        self.container_name = f"agent_smith_{instance_id}_{os.getpid()}"
        self._started = False
        # False if another process created the container: stop() then leaves it
        # alone.
        self._owns_container = True
        # Its input keeps the container alive.
        self._client: subprocess.Popen[bytes] | None = None

    @classmethod
    def use_existing_container(cls, container_name: str) -> DockerManager:
        """Use a container started by another process.

        The MCP server uses it to reach the container of the agent. Here,
        stop() does nothing: only the agent removes the container.

        Args:
            container_name: Name of a running container.

        Returns:
            A manager that is ready to run commands.
        """
        manager = cls(image="")
        manager.container_name = container_name
        manager._started = True
        manager._owns_container = False
        return manager

    def ensure_image(self) -> None:
        """Download the image if it is not on this machine.

        Raises:
            DockerError: If the image cannot be downloaded.
        """
        result = run_docker_command(["image", "inspect", self.image])
        if result.success:
            logger.info(f"Image already local: {self.image}")
        else:
            logger.warning(
                f"Image {self.image} is not on this machine yet and will "
                f"be pulled now. This takes several minutes and is paid "
                f"out of the task budget."
            )
            result = run_docker_command(
                ["pull", self.image], timeout=PULL_TIMEOUT_SECONDS
            )
        if not result.success:
            raise DockerError(
                f"Image {self.image} could not be pulled: "
                f"{result.stderr.strip()}"
            )

    def _required_started(self) -> None:
        """Raise a DockerError if the container is not started."""
        if not self._started:
            raise DockerError(
                f"Container {self.container_name} is not started: call "
                f"start(), or use the DockerManager as a context manager."
            )

    def start(self) -> None:
        """Start the container and wait until it is ready.

        Its main process is ``cat``, which waits for its input. The container
        then lives as long as the agent.

        Raises:
            DockerError: If the container cannot be started.
        """
        if self._started:
            return
        self.ensure_image()
        # Set before `docker run`: if a signal arrives now, __exit__ is not
        # called, so this method must remove the container itself.
        self._started = True
        try:
            self._client = open_docker_client(
                [
                    "run",
                    "--rm",
                    "--interactive",
                    # No Internet: the agent cannot look for the solution
                    # online.
                    "--network",
                    "none",
                    # pip cannot download its build tools, so it must use the
                    # ones of the image. For this option, 0 means "no
                    # isolation".
                    "--env",
                    "PIP_NO_BUILD_ISOLATION=0",
                    "--name",
                    self.container_name,
                    self.image,
                    "cat",
                ]
            )
            result = wait_until_ready(
                self._client, timeout=DEFAULT_HOST_TIMEOUT_SECONDS
            )
        except BaseException:
            self.stop()
            raise
        if not result.success:
            # Even if `docker run` fails, a container may exist.
            self.stop()
            raise DockerError(
                f"Container {self.container_name} could not be started: "
                f"{result.stderr.strip()}"
            )
        logger.info(f"Container started: {self.container_name}")

    def stop(self) -> None:
        """Remove the container, even if a command is still running.

        A failure is only logged, so that it does not hide a first error.
        """
        if not self._started or not self._owns_container:
            return
        result = run_docker_command(
            ["rm", "--force", self.container_name],
            timeout=CLEANUP_TIMEOUT_SECONDS,
        )
        if result.success:
            logger.info(f"Container removed: {self.container_name}")
        elif "No such container" in result.stderr:
            logger.info(f"No container to remove: {self.container_name}")
        else:
            logger.error(
                f"Could not remove container {self.container_name}: "
                f"{result.stderr.strip()}. Remove it by hand with "
                f"'docker rm -f {self.container_name}'."
            )
        self._close_client()
        self._started = False

    def _close_client(self) -> None:
        """Close the input of the container and let ``docker run`` end.

        ``docker run`` is not killed: if start() was interrupted, it may still
        create the container, which then ends at once.
        """
        if self._client is None:
            return
        assert self._client.stdin is not None
        self._client.stdin.close()
        try:
            self._client.wait(timeout=CLIENT_EXIT_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            logger.warning(
                f"The docker client of {self.container_name} is still "
                f"closing; it will end on its own."
            )
        self._client = None

    def __enter__(self) -> DockerManager:
        """Start the container at the start of a ``with`` block."""
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Remove the container at the end of a ``with`` block."""
        self.stop()

    def exec_shell(
        self,
        command: str,
        workdir: str = TESTBED_PATH,
        inner_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        """Run a shell command in the container.

        Use it for ``&&``, pipes or conda, and exec_argv() for the rest. A
        command that fails does not raise: its exit code is in the result.

        Args:
            command: Command to run with ``bash``.
            workdir: Directory to run it from.
            inner_timeout: Seconds before the command is killed in the
                container. None keeps only the default limit.
            use_conda: True activates the ``testbed`` environment first.

        Returns:
            The output, the exit code, and whether the command took too long.

        Raises:
            DockerError: If the container is not started.
        """
        self._required_started()
        shell_script = (
            f"{CONDA_ACTIVATE} && {command}" if use_conda else command
        )

        if inner_timeout is None:
            # No limit in the container: after the host limit, the command may
            # go on there.
            timed_script = shell_script
            host_timeout = DEFAULT_HOST_TIMEOUT_SECONDS
        else:
            # `timeout` runs in the container, so it stops the command itself.
            # shlex.quote keeps the whole script in one argument.
            timed_script = (
                f"timeout -k {SIGKILL_GRACE_SECONDS}s "
                f"{int(inner_timeout)}s "
                f"bash -c {shlex.quote(shell_script)}"
            )
            # The host must stop last, to receive the output and the exit code.
            # With inner_timeout=30: 30 + 5 + 15 = 50 s.
            host_timeout = (
                inner_timeout
                + SIGKILL_GRACE_SECONDS
                + DOCKER_CLIENT_GRACE_SECONDS
            )
        result = run_docker_command(
            [
                "exec",
                "--workdir",
                workdir,
                self.container_name,
                "bash",
                "-c",
                timed_script,
            ],
            timeout=host_timeout,
        )
        if result.exit_code in TIMEOUT_EXIT_CODES:
            result.timed_out = True
        return result

    def exec_argv(
        self,
        argv: list[str],
        workdir: str = TESTBED_PATH,
    ) -> CommandResult:
        """Run a program in the container, without a shell.

        It is safe for a text written by the LLM: ``a; rm -rf /`` is only text.
        A program that fails does not raise: its exit code is in the result.

        Args:
            argv: The program and its arguments, such as ["grep", "-rn",
                "pattern", "/testbed"].
            workdir: Directory to run it from.

        Returns:
            The output, the exit code, and whether the program took too long.

        Raises:
            DockerError: If the container is not started.
        """
        self._required_started()
        return run_docker_command(
            ["exec", "--workdir", workdir, self.container_name, *argv],
            timeout=DEFAULT_HOST_TIMEOUT_SECONDS,
        )

    def copy_in(self, host_path: Path, container_path: str) -> None:
        """Copy a file from the host into the container.

        ``docker cp`` is not used: it also copies the owner of the file, which
        fails with a rootless Docker.

        Args:
            host_path: File to copy.
            container_path: Where to put it, such as "/tmp/eval.sh".

        Raises:
            DockerError: If the container is not started or if the copy fails.
        """
        self._required_started()
        try:
            content = host_path.read_bytes()
        except OSError as err:
            raise DockerError(f"Could not read {host_path}: {err}") from err
        # The path is given as $1, so it is never read as a command.
        result = run_docker_command(
            [
                "exec",
                "--interactive",
                self.container_name,
                "sh",
                "-c",
                'cat > "$1"',
                "sh",
                container_path,
            ],
            stdin=content,
        )
        if not result.success:
            raise DockerError(
                f"Could not copy {host_path} to "
                f"{self.container_name}:{container_path}: "
                f"{result.stderr.strip()}"
            )
