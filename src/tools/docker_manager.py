"""Docker container lifecycle for SWE-bench tasks."""
from __future__ import annotations

import os
import shlex
import subprocess
from types import TracebackType

from src.core.exceptions import DockerError
from src.core.logger import get_logger
from src.models.models_private import CommandResult

logger = get_logger(__name__)

#: Exit status POSIX shells use for "killed by timeout".
TIMEOUT_EXIT_CODE = 124
DEFAULT_DOCKER_TIMEOUT_SECONDS = 120.0
#: Pulling a multi-gigabyte image is slow, and it is paid out of the
#: task budget when the image is missing. Warm the cache beforehand.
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
        timeout: float = DEFAULT_DOCKER_TIMEOUT_SECONDS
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
        # d'un caractere (errors="replace").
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
        logger.warning(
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
        manager can exec(), and its stop() does nothing, so that only the
        process that started the container removes it.

        No check is made that the container exists: a missing or stopped
        container shows up as the error of the first exec().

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
                timeout=DEFAULT_DOCKER_TIMEOUT_SECONDS,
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

    def exec(
        self,
        command: str,
        workdir: str = TESTBED_PATH,
        timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        """Run a shell command inside the container.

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
            timeout: Seconds before the command is killed inside the
                container. None lets it run until the host backstop.
            use_conda: Activate the ``testbed`` environment first. Turn
                it off only for commands that must not see it.

        Returns:
            The command's standard output and error, its exit status,
            and whether it was killed for exceeding its time.

        Raises:
            DockerError: If the container was never started.
        """
        if not self._started:
            raise DockerError(
                f"Container {self.container_name} is not started: call "
                f"start(), or use the DockerManager as a context manager."
            )
        inner = f"{CONDA_ACTIVATE} && {command}" if use_conda else command

        if timeout is None:
            client_timeout = DEFAULT_DOCKER_TIMEOUT_SECONDS
        else:
            inner = (
                f"timeout -k {SIGKILL_GRACE_SECONDS}s {int(timeout)}s "
                f"bash -c {shlex.quote(inner)}"
            )
            client_timeout = (
                timeout + SIGKILL_GRACE_SECONDS + DOCKER_CLIENT_GRACE_SECONDS
            )
        result = run_docker_command(
            [
                "exec",
                "--workdir", workdir,
                self.container_name,
                "bash", "-c", inner,
            ],
            timeout=client_timeout,
        )
        if result.exit_code in TIMEOUT_EXIT_CODES:
            result.timed_out = True
        return result

#     La dernière, et la plus simple. On en a besoin pour une seule chose :
# le eval_script arrive dans task.json sous forme de texte, et bash a besoin
# d'un fichier pour l'exécuter. Il faut donc écrire ce texte sur ton disque,
# puis le copier dans le conteneur.


#     def copy_in(self, host_path: Path, container_path: str) -> None:
#         """<a toi : une ligne de resume, puis Args: et Raises:>"""
#         # TODO : run_docker_command(["cp", str(host_path),
#         #             f"{self.container_name}:{container_path}"])
#         # TODO : si echec -> DockerError avec le stderr
# La syntaxe de docker cp est docker cp <source> <conteneur>:<destination> —
#  d'où les deux-points dans la f-string.

# Il faudra importer Path : from pathlib import Path.

# Deux questions à te poser avant d'écrire, et dont les réponses sont dans ce
# qu'on a déjà fait : est-ce que cette méthode doit lever ou renvoyer en cas d
# échec ? Et faut-il une garde if not self._started ?
