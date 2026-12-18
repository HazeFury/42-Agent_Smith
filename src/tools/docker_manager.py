"""Docker container lifecycle for SWE-bench tasks."""
from __future__ import annotations

import os
import shlex
import subprocess
from types import TracebackType
from pathlib import Path

from src.core.exceptions import DockerError
from src.core.logger import get_logger
from src.models.models_private import CommandResult

logger = get_logger(__name__)

#: Exit status GNU coreutils' `timeout` returns when it killed the
#: command for exceeding its limit. It is `timeout`'s own convention,
#: not a POSIX one: the command itself dies of SIGTERM, which would be
#: 143, and `timeout` substitutes 124 so that a timeout stays
#: distinguishable from a SIGTERM sent by anything else.
TIMEOUT_EXIT_CODE = 124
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


#: Time given to `docker rm` on cleanup. After SIGTERM the agent has 10 s
#: before SIGKILL: a removal still running then would leave the container.
CLEANUP_TIMEOUT_SECONDS = 8.0


def run_docker_command(
        args: list[str],
        timeout: float = DEFAULT_HOST_TIMEOUT_SECONDS
        ) -> CommandResult:
    """Run one `docker` command on the host and capture its output.

    Args:
        args: Arguments placed after the `docker` executable,
            e.g. ["image", "inspect", "python:3.11-slim"].
        timeout: Seconds to wait before killing the command. Expiry is
            reported in the result rather than raised, so that the
            caller decides whether to retry, give up or carry on.

    Returns:
        The command's standard output and error, its exit status, and
        whether it was killed for exceeding its time.

    Raises:
        DockerError: If the `docker` executable cannot be found. No
            caller can recover from that, so it stops the run.
    """
    try:
        completed = subprocess.run(
            ["docker", *args],
            capture_output=True,
            check=False,
            timeout=timeout,
            input=b""
        )
    except FileNotFoundError as err:
        raise DockerError(
            "The 'docker' executable was not found on PATH. Install Docker "
            "Engine, or check that /usr/bin/docker is reachable."
        ) from err
    except subprocess.TimeoutExpired as err:
        # Quand une commande est tuee, on recupere ce qu'elle avait
        # deja dit, en se protegeant des deux facons dont cette
        # recuperation peut echouer : l'absence totale de donnees
        # (or b"", b = bytes) et des donnees coupees en plein milieu
        #  errors="replace" évite un plantage si un caractère est illisible.
        partial_out = (err.stdout or b"").decode("utf-8", errors="replace")
        partial_err = (err.stderr or b"").decode("utf-8", errors="replace")
        notice = f"docker {' '.join(args)} was killed after {timeout}s."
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
            f"docker {' '.join(args)} failed "
            f"(exit {completed.returncode}): {stderr.strip()}"
        )

    return CommandResult(
        stdout=stdout,
        stderr=stderr,
        exit_code=completed.returncode,
    )


class DockerManager:
    """Own one SWE-bench container, from its creation to its removal.

    A container belongs to the Docker daemon, not to this process: it
    outlives an agent that dies without cleaning up, and keeps eating
    disk and memory. Removing it is the responsibility this class
    exists to carry.

    Attributes:
        image: Docker image the container is instantiated from.
        container_name: Name of the container, built from the task
            identifier and this process id so that two runs never
            collide on it.
    """

    def __init__(self, image: str, instance_id: str = "task") -> None:
        """Prepare a manager; no container is started yet.

        Args:
            image: Full image name, as given by ``task.json``.
            instance_id: SWE-bench identifier, used to name the
                container readably.
        """
        self.image = image
        self.container_name = f"agent_smith_{instance_id}_{os.getpid()}"
        self._started = False
        # False for a manager that only uses a container it did not create:
        # stop() must then leave that container alone.
        self._owns_container = True

    @classmethod
    def use_existing_container(cls, container_name: str) -> DockerManager:
        """Use a container that another process started, without owning it.

        The MCP server is a separate process: it did not create the
        container, but its tools must run commands in it. The returned
        manager can exec_shell(), and its stop() does nothing, so that only the
        process that started the container removes it.

        No check is made that the container exists: a missing or stopped
        container shows up as the error of the first exec_shell().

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
        """Start the container and leave it idling, ready for commands.

        ``tail -f /dev/null`` never exits and does nothing: it is what
        keeps the container alive between commands, since a container
        lives exactly as long as its main process.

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
            result = run_docker_command(
                [
                    "run",
                    "--detach",
                    "--name", self.container_name,
                    self.image,
                    "tail", "-f", "/dev/null",
                ],
                timeout=DEFAULT_HOST_TIMEOUT_SECONDS,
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
        """Remove the container, killing it if needed. Never raises.

        Cleanup runs on the error path, where raising would replace the
        error that brought us here by one about the cleanup itself. A
        failure is logged, with the command to run by hand.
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
        self._started = False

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
        container_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        """Run a shell command inside the container.

        Use this for commands that need a shell (``&&``, pipes) or the
        conda environment. A command that needs neither should go through
        exec_argv() instead.

        A command that fails is not an error here: a grep with no match
        and a failing test both exit non-zero, and both are information
        the caller needs. Only an unusable container raises.

        The time limit is enforced inside the container, by its own
        `timeout` utility: killing the docker client on the host would
        leave the real process running, holding CPU and files for the
        rest of the task.

        Args:
            command: Shell command, run by ``bash`` in the container.
            workdir: Directory to run it from; the repository root by
                default.
            container_timeout: Seconds before the command is killed
                INSIDE the container, by its own `timeout` utility. None
                lets it run until the host backstop.
            use_conda: Activate the ``testbed`` environment first. Turn
                it off only for commands that must not see it.

        Returns:
            The command's standard output and error, its exit status,
            and whether it was killed for exceeding its time.

        Raises:
            DockerError: If the container was never started.
        """
        self._required_started()
        shell_script = (
            f"{CONDA_ACTIVATE} && {command}" if use_conda else command
        )

        if container_timeout is None:
            # No limit inside the container. Only the host backstop applies,
            # and it kills the docker client, not the process in the
            # container.
            timed_script = shell_script
            host_timeout = DEFAULT_HOST_TIMEOUT_SECONDS
        else:
            # `timeout` runs INSIDE the container. After container_timeout
            # seconds it sends SIGTERM (a polite stop). If the command is
            # still alive SIGKILL_GRACE_SECONDS later, it sends SIGKILL
            # (a forced stop). shlex.quote keeps the whole script as ONE
            # argument for the inner `bash -c`.
            timed_script = (
                f"timeout -k {SIGKILL_GRACE_SECONDS}s "
                f"{int(container_timeout)}s "
                f"bash -c {shlex.quote(shell_script)}"
            )
            # The host must give up LAST. Wait for the SIGTERM delay, the
            # SIGKILL delay, and some extra seconds, so the docker client
            # can still receive the exit code (124 or 137) and the output
            # before Python stops it. With container_timeout=30:
            # 30 + 5 + 15 = 50 s.
            host_timeout = (
                container_timeout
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
            container_timeout: float | None = None,
            ) -> CommandResult:
        """Run a program inside the container, without any shell.

        The arguments are given as a list and reach the program as they
        are. A pattern or a path that comes from the LLM, such as
        ``a; rm -rf /``, stays plain text: nothing reads it as a command.
        This also means no ``&&``, no pipe and no conda: use exec_shell()
        for those.

        A command that fails is not an error here: a grep with no match
        exits non-zero, and the caller needs to know it. Only an unusable
        container raises.

        Args:
            argv: The program, then its arguments, already split,
                e.g. ["grep", "-rn", "pattern", "/testbed"].
            workdir: Directory to run it from; the repository root by
                default.
            container_timeout: Seconds before the command is killed
                INSIDE the container, by its own `timeout` utility. None
                lets it run until the host backstop (see exec_shell()).

        Returns:
            The command's standard output and error, its exit status,
            and whether it was killed for exceeding its time.

        Raises:
            DockerError: If the container was never started.
        """
        self._required_started()

        if container_timeout is None:
            command_argv = [*argv]
            host_timeout = DEFAULT_HOST_TIMEOUT_SECONDS
        else:
            command_argv = [
                "timeout",
                "-k",
                f"{SIGKILL_GRACE_SECONDS}s",
                f"{int(container_timeout)}s",
                *argv
                ]
            host_timeout = (
                container_timeout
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

        It uses `docker cp`. The container only needs to exist, not to
        be running a command. The typical use is the SWE-bench
        ``eval_script``: it arrives as text, so it is first written to a
        file on the host, then copied here so that bash can run it.

        Args:
            host_path: File on this machine to copy.
            container_path: Where to put it inside the container,
                e.g. "/tmp/eval.sh".

        Raises:
            DockerError: If the container was never started, or if the
                copy fails (for example, the host file does not exist).
        """
        self._required_started()
        result = run_docker_command(
            ["cp", str(host_path), f"{self.container_name}:{container_path}"]
        )
        if not result.success:
            raise DockerError(
                f"Could not copy {host_path} to "
                f"{self.container_name}:{container_path}: "
                f"{result.stderr.strip()}"
            )
