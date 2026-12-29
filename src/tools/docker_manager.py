"""Docker container lifecycle for SWE-bench tasks."""
from __future__ import annotations

import os
import select
import shlex
import subprocess
from types import TracebackType
from pathlib import Path

from src.core.exceptions import DockerError
from src.core.logger import get_logger
from src.models.models_private import CommandResult
from src.tools.process import run_subprocess, TIMEOUT_EXIT_CODE

logger = get_logger(__name__)

DEFAULT_HOST_TIMEOUT_SECONDS = 120.0
#: Safety net against a pull that hangs forever. If the image is missing,
#: the pull is paid out of the 900 s task budget, and the grader's own
#: kill comes first, so this value never fires during grading.
#: Measured on a fast connection: 3.9 to 7.6 GB per image, 10 to 29 s.
#: Locally, `moulinette_eval warmup` pre-pulls the 6 exam images.
PULL_TIMEOUT_SECONDS = 1800.0
#: Repository root inside every SWE-bench image.
TESTBED_PATH = "/testbed"
#: SWE-bench images ship a conda environment named ``testbed``, and the
#: repository is only installed there. A command that forgets this line
#: runs against the base interpreter and fails with an import error
#: that says nothing about the real cause.
#: ``source .../activate`` makes the ``conda`` command available in the
#: shell (without it: "conda: command not found"), and
#: ``conda activate testbed`` switches to the environment itself.
CONDA_ACTIVATE = (
    "source /opt/miniconda3/bin/activate && conda activate testbed"
)

#: 137 = 128 + 9, the Unix convention for "killed by signal 9"
#: (SIGKILL), which is what `timeout -k` escalates to. The same rule
#: gives 143 for SIGTERM and 130 for SIGINT in src.core.shutdown.
SIGKILL_EXIT_CODE = 137
#: Both ways the container-side `timeout` reports that it killed the
#: command: politely (SIGTERM, 124) or by force (SIGKILL, 137). Which
#: one comes back depends on how stubborn the command was, so both
#: have to be read as "timed out".
TIMEOUT_EXIT_CODES = (TIMEOUT_EXIT_CODE, SIGKILL_EXIT_CODE)
#: Delay `timeout` waits after SIGTERM before sending SIGKILL, leaving
#: a command that handles signals the time to close its files.
SIGKILL_GRACE_SECONDS = 5
#: Grace given to the Docker client on top of the container-side
#: timeout, so that the inner `timeout` is the one that normally
#: fires. The host timeout stays a last resort, for a command the
#: container cannot kill at all.
DOCKER_CLIENT_GRACE_SECONDS = 15.0


#: Time given to `docker rm` on cleanup: after SIGTERM, the agent has 10 s
#: before SIGKILL.
CLEANUP_TIMEOUT_SECONDS = 8.0
#: Time given to the `docker run` client to exit once its input is closed.
#: Only a courtesy: past it, the client still ends without this process.
CLIENT_EXIT_TIMEOUT_SECONDS = 1.0
#: Line sent to the `cat` of the container, which sends it back: reading it
#: proves that the container runs.
READY_LINE = b"ready\n"


def run_docker_command(
        args: list[str],
        timeout: float = DEFAULT_HOST_TIMEOUT_SECONDS,
        stdin: bytes = b"",
        ) -> CommandResult:
    """Run one `docker` command on the host and capture its output.

    Args:
        args: Arguments placed after the `docker` executable,
            e.g. ["image", "inspect", "python:3.11-slim"].
        timeout: Seconds before the command is killed. This is reported
            in the result, not raised.
        stdin: What the command reads on its standard input.

    Returns:
        The output, the exit code, and whether the command timed out.

    Raises:
        DockerError: If the `docker` executable cannot be found.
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
    """Start a `docker` command and leave it running in the background.

    Args:
        args: Arguments placed after the `docker` executable.

    Returns:
        The running command. Closing its ``stdin`` closes the input of
        the container.
    """
    return subprocess.Popen(
        ["docker", *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        # Its own session: the grader signals the whole process group of
        # the agent, and a client killed while it creates the container
        # could leave one behind.
        start_new_session=True,
    )


def wait_until_ready(
        client: subprocess.Popen[bytes], timeout: float
        ) -> CommandResult:
    """Send a line to the container and wait for `cat` to send it back.

    Args:
        client: The running `docker run` command.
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
    # End of the output without an answer: `docker run` failed.
    _, stderr = client.communicate()
    return CommandResult(
        stderr=stderr.decode("utf-8", errors="replace"),
        exit_code=client.returncode or 1,
    )


class DockerManager:
    """Own one SWE-bench container, from its creation to its removal.

    A container does not stop when the agent dies. It is removed in two
    ways:

    - normal end, error, SIGTERM, Ctrl+C: stop() removes it;
    - SIGKILL (``kill -9``): no code can run. Linux closes the input of
      the container, its `cat` ends, and ``--rm`` removes it.

    Attributes:
        image: Docker image of the container.
        container_name: Unique name, made of the task identifier and the
            process id.
    """

    def __init__(self, image: str, instance_id: str = "task") -> None:
        """Prepare a manager; no container is started yet.

        Args:
            image: Full image name, as given by ``task.json``.
            instance_id: SWE-bench identifier, used in the container name.
        """
        self.image = image
        self.container_name = f"agent_smith_{instance_id}_{os.getpid()}"
        self._started = False
        # False for a manager that only uses a container it did not create:
        # stop() must then leave that container alone.
        self._owns_container = True
        # The `docker run` client. Its stdin keeps the container alive.
        self._client: subprocess.Popen[bytes] | None = None

    @classmethod
    def use_existing_container(cls, container_name: str) -> DockerManager:
        """Use a container that another process started.

        Made for the MCP server: its tools run commands in the container
        of the agent. Here stop() does nothing: only the agent removes
        the container. If it does not exist, the first command fails.

        Args:
            container_name: Name of a running container.

        Returns:
            A started manager that does not own the container.
        """
        manager = cls(image="")
        manager.container_name = container_name
        manager._started = True
        manager._owns_container = False
        return manager

    def ensure_image(self) -> None:
        """Pull the image unless it is already on this machine.

        Raises:
            DockerError: If the image is absent and cannot be pulled.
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
        if not self._started:
            raise DockerError(
                f"Container {self.container_name} is not started: call "
                f"start(), or use the DockerManager as a context manager."
            )

    def start(self) -> None:
        """Start the container and wait until it is ready.

        Its main process is ``cat``, which waits as long as its input is
        open: the container lives as long as the agent.

        Raises:
            DockerError: If the container cannot be started.
        """
        if self._started:
            return
        self.ensure_image()
        # From here the daemon may create the container at any moment, so
        # stop() must be allowed to remove it. A ``with`` statement never
        # calls __exit__ when __enter__ fails: if a signal interrupts
        # ``docker run``, only this method can clean up.
        self._started = True
        try:
            self._client = open_docker_client(
                [
                    "run",
                    "--rm",
                    "--interactive",
                    # No network: the agent cannot look for the solution
                    # online.
                    "--network", "none",
                    # Offline, pip must build with the packages of the
                    # image. For this option, 0 means "no isolation".
                    "--env", "PIP_NO_BUILD_ISOLATION=0",
                    "--name", self.container_name,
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
            # A failed `docker run` can leave a created, unstarted container.
            self.stop()
            raise DockerError(
                f"Container {self.container_name} could not be started: "
                f"{result.stderr.strip()}"
            )
        logger.info(f"Container started: {self.container_name}")

    def stop(self) -> None:
        """Remove the container, even if a command is still running.

        A failed removal is logged, not raised: it must not hide the
        error that stopped the agent.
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
            # Interrupted before the daemon created it: nothing to remove.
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
        """Close the input of the container and let `docker run` end.

        `docker run` is never killed: if start() was interrupted, it may
        still create the container, which then ends at once.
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
        """Start the container on entering the block."""
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Remove the container on leaving the block, whatever happened."""
        self.stop()

    def exec_shell(
        self,
        command: str,
        workdir: str = TESTBED_PATH,
        inner_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        """Run a shell command inside the container.

        For commands that need a shell (``&&``, pipes) or conda. For the
        others, use exec_argv(). A command that fails does not raise: its
        exit code is in the result.

        Args:
            command: Shell command, run by ``bash`` in the container.
            workdir: Directory to run it from.
            inner_timeout: Seconds before the command is killed inside
                the container. Killing it from the host would leave it
                running. None: only the host limit applies.
            use_conda: Activate the ``testbed`` environment first.

        Returns:
            The output, the exit code, and whether the command timed out.

        Raises:
            DockerError: If the container was never started.
        """
        self._required_started()
        shell_script = (
            f"{CONDA_ACTIVATE} && {command}" if use_conda else command
        )

        if inner_timeout is None:
            # No limit inside the container. Only the host backstop applies,
            # and it kills the docker client, not the process in the
            # container.
            timed_script = shell_script
            host_timeout = DEFAULT_HOST_TIMEOUT_SECONDS
        else:
            # `timeout` runs INSIDE the container. After inner_timeout
            # seconds it sends SIGTERM (a polite stop). If the command is
            # still alive SIGKILL_GRACE_SECONDS later, it sends SIGKILL
            # (a forced stop). shlex.quote keeps the whole script as ONE
            # argument for the inner `bash -c`.
            timed_script = (
                f"timeout -k {SIGKILL_GRACE_SECONDS}s "
                f"{int(inner_timeout)}s "
                f"bash -c {shlex.quote(shell_script)}"
            )
            # The host must give up LAST. Wait for the SIGTERM delay, the
            # SIGKILL delay, and some extra seconds, so the docker client
            # can still receive the exit code (124 or 137) and the output
            # before Python stops it. With inner_timeout=30:
            # 30 + 5 + 15 = 50 s.
            host_timeout = (
                inner_timeout
                + SIGKILL_GRACE_SECONDS
                + DOCKER_CLIENT_GRACE_SECONDS
            )
        # The shell runs in the container (bash -c). On the host, the
        # arguments are given as a list: no host shell is involved.
        result = run_docker_command(
            [
                "exec",
                "--workdir", workdir,
                self.container_name,
                "bash", "-c", timed_script,
            ],
            timeout=host_timeout,
        )
        # `timeout` reports its kill with an exit code: 124 for SIGTERM,
        # 137 for SIGKILL. Turn both into a simple flag for the caller.
        if result.exit_code in TIMEOUT_EXIT_CODES:
            result.timed_out = True
        return result

    def exec_argv(
            self,
            argv: list[str],
            workdir: str = TESTBED_PATH,
            inner_timeout: float | None = None,
            ) -> CommandResult:
        """Run a program inside the container, without any shell.

        Safe for text that comes from the LLM: ``a; rm -rf /`` stays plain
        text. No ``&&``, pipe or conda: use exec_shell() for those. A
        command that fails does not raise: its exit code is in the result.

        Args:
            argv: The program, then its arguments,
                e.g. ["grep", "-rn", "pattern", "/testbed"].
            workdir: Directory to run it from.
            inner_timeout: Seconds before the command is killed inside
                the container. None: only the host limit applies.

        Returns:
            The output, the exit code, and whether the command timed out.

        Raises:
            DockerError: If the container was never started.
        """
        self._required_started()

        if inner_timeout is None:
            command_argv = [*argv]
            host_timeout = DEFAULT_HOST_TIMEOUT_SECONDS
        else:
            command_argv = [
                "timeout",
                "-k",
                f"{SIGKILL_GRACE_SECONDS}s",
                f"{int(inner_timeout)}s",
                *argv
                ]
            host_timeout = (
                inner_timeout
                + SIGKILL_GRACE_SECONDS
                + DOCKER_CLIENT_GRACE_SECONDS
                )
        result = run_docker_command(
            [
                "exec",
                "--workdir", workdir,
                self.container_name,
                *command_argv,
            ],
            timeout=host_timeout
        )
        if result.exit_code in TIMEOUT_EXIT_CODES:
            result.timed_out = True
        return result

    def copy_in(self, host_path: Path, container_path: str) -> None:
        """Copy a file from this machine into the container.

        `docker cp` is not used: it also copies the owner of the file,
        which fails on a rootless Docker.

        Args:
            host_path: File on this machine to copy.
            container_path: Where to put it, e.g. "/tmp/eval.sh".

        Raises:
            DockerError: If the container was never started, or if the
                copy fails.
        """
        self._required_started()
        try:
            content = host_path.read_bytes()
        except OSError as err:
            raise DockerError(f"Could not read {host_path}: {err}") from err
        # The path is an argument of sh ($1), not a part of the script:
        # whatever it holds, it is never read as a command.
        result = run_docker_command(
            [
                "exec", "--interactive", self.container_name,
                "sh", "-c", 'cat > "$1"', "sh", container_path,
            ],
            stdin=content,
        )
        if not result.success:
            raise DockerError(
                f"Could not copy {host_path} to "
                f"{self.container_name}:{container_path}: "
                f"{result.stderr.strip()}"
            )
