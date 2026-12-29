"""Tests for DockerManager: cleanup guarantees, and the commands it
builds.

No Docker daemon is involved: run_docker_command and open_docker_client
are replaced by a fake that records its calls, so the tests check this
module's logic and run in a CI that has no daemon.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import List

import pytest

from src.core.exceptions import DockerError
from src.core.shutdown import ShutdownRequested
from src.models.models_private import CommandResult
from src.tools import docker_manager
from src.tools.docker_manager import DockerManager


class FakeDocker:
    """Stand-in for the docker commands: records the calls it receives.

    ``docker run`` is played by a real local process, ``cat`` by default,
    as in the container.
    """

    def __init__(
        self,
        run_argv: List[str] | None = None,
        run_raises: BaseException | None = None,
        rm_result: CommandResult | None = None,
    ) -> None:
        self.run_argv = run_argv or ["cat"]
        self.run_raises = run_raises
        self.rm_result = rm_result or CommandResult()
        self.verbs: List[str] = []
        self.run_args: List[str] = []
        self.client: subprocess.Popen[bytes] | None = None

    def __call__(self, args: List[str], timeout: float = 0.0) -> CommandResult:
        verb = args[0] if args[0] != "image" else "image-inspect"
        self.verbs.append(verb)
        if verb == "rm":
            return self.rm_result
        return CommandResult()

    def open_client(self, args: List[str]) -> subprocess.Popen[bytes]:
        self.verbs.append(args[0])
        self.run_args = args
        if self.run_raises is not None:
            raise self.run_raises
        self.client = subprocess.Popen(
            self.run_argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        return self.client


def _manager(
    monkeypatch: pytest.MonkeyPatch, fake: FakeDocker
) -> DockerManager:
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    monkeypatch.setattr(
        docker_manager, "open_docker_client", fake.open_client)
    return DockerManager("img:latest", "task-1")


def test_start_then_stop_removes_the_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDocker()
    manager = _manager(monkeypatch, fake)
    manager.start()
    assert fake.verbs == ["image-inspect", "run"]
    manager.stop()
    assert fake.verbs == ["image-inspect", "run", "rm"]


def test_signal_during_docker_run_removes_the_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """__exit__ is never called when __enter__ fails: start() cleans up."""
    fake = FakeDocker(run_raises=ShutdownRequested(signal.SIGTERM))
    manager = _manager(monkeypatch, fake)
    with pytest.raises(ShutdownRequested):
        manager.start()
    assert fake.verbs == ["image-inspect", "run", "rm"]
    assert manager._started is False


def test_failed_docker_run_removes_what_it_may_have_created(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDocker(run_argv=["sh", "-c", "echo boom >&2; exit 125"])
    manager = _manager(monkeypatch, fake)
    with pytest.raises(DockerError, match="boom"):
        manager.start()
    assert fake.verbs == ["image-inspect", "run", "rm"]
    assert manager._started is False


def test_container_that_never_answers_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The client runs, but nothing comes back from the container."""
    monkeypatch.setattr(docker_manager, "DEFAULT_HOST_TIMEOUT_SECONDS", 0.2)
    fake = FakeDocker(run_argv=["sh", "-c", "cat > /dev/null"])
    manager = _manager(monkeypatch, fake)
    with pytest.raises(DockerError, match="no answer"):
        manager.start()
    assert fake.verbs == ["image-inspect", "run", "rm"]


def test_container_lives_as_long_as_its_input_stays_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The container ends with the agent, and has no network."""
    fake = FakeDocker()
    manager = _manager(monkeypatch, fake)
    manager.start()
    assert fake.run_args == [
        "run", "--rm", "--interactive",
        "--network", "none",
        "--env", "PIP_NO_BUILD_ISOLATION=0",
        "--name", manager.container_name, "img:latest", "cat",
    ]
    assert fake.client is not None
    assert fake.client.poll() is None
    manager.stop()
    assert fake.client.returncode == 0


#: Plays `docker`: `run` is a cat that leaves a file when its input closes.
DOCKER_SCRIPT = """#!/bin/sh
if [ "$1" = run ]; then cat; touch "$CONTAINER_ENDED"; fi
"""

AGENT_SCRIPT = """
import time
from src.tools.docker_manager import DockerManager
with DockerManager("img:latest"):
    print("started", flush=True)
    time.sleep(60)
"""


def test_container_ends_when_the_agent_is_killed(tmp_path: Path) -> None:
    """SIGKILL runs no cleanup code: closing the pipe is up to Linux."""
    docker = tmp_path / "docker"
    docker.write_text(DOCKER_SCRIPT)
    docker.chmod(0o755)
    ended = tmp_path / "ended"
    with subprocess.Popen(
        [sys.executable, "-c", AGENT_SCRIPT],
        stdout=subprocess.PIPE,
        cwd=Path(__file__).parent.parent,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "CONTAINER_ENDED": str(ended),
        },
    ) as agent:
        assert agent.stdout is not None
        assert agent.stdout.readline() == b"started\n"
        assert not ended.exists()
        agent.kill()
    limit = time.monotonic() + 5
    while not ended.exists() and time.monotonic() < limit:
        time.sleep(0.05)
    assert ended.exists()


def test_missing_container_on_cleanup_is_not_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Interrupted before the daemon created it: rm finds nothing."""
    fake = FakeDocker(
        run_raises=ShutdownRequested(signal.SIGTERM),
        rm_result=CommandResult(
            exit_code=1, stderr="Error: No such container: x"
        ),
    )
    errors: List[str] = []

    class RecordingLogger:
        def info(self, message: str) -> None:
            pass

        def error(self, message: str) -> None:
            errors.append(message)

    monkeypatch.setattr(docker_manager, "logger", RecordingLogger())
    manager = _manager(monkeypatch, fake)
    with pytest.raises(ShutdownRequested):
        manager.start()
    assert errors == []


def test_existing_container_can_be_used_but_never_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The MCP server uses a container the main program owns."""
    fake = FakeDocker()
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    manager = DockerManager.use_existing_container("agent_smith_task_42")
    manager.exec_shell("echo hi", use_conda=False)
    manager.stop()
    with manager:
        pass
    assert fake.verbs == ["exec"]
    assert manager.container_name == "agent_smith_task_42"


class RecordingDocker:
    """Stand-in for run_docker_command: keeps the last call it received."""

    def __init__(self, exit_code: int = 0) -> None:
        self.exit_code = exit_code
        self.args: List[str] = []
        self.timeout = 0.0

    def __call__(self, args: List[str], timeout: float = 0.0) -> CommandResult:
        self.args = args
        self.timeout = timeout
        return CommandResult(exit_code=self.exit_code)


def _running_manager(
    monkeypatch: pytest.MonkeyPatch, fake: RecordingDocker
) -> DockerManager:
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    return DockerManager.use_existing_container("c1")


def test_exec_argv_passes_the_arguments_without_any_shell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    manager = _running_manager(monkeypatch, fake)
    manager.exec_argv(["grep", "-rn", "a; rm -rf /", "/testbed"])
    assert fake.args == [
        "exec", "--workdir", "/testbed", "c1",
        "grep", "-rn", "a; rm -rf /", "/testbed",
    ]
    assert "bash" not in fake.args
    assert "-c" not in fake.args


def test_exec_argv_without_timeout_uses_the_host_backstop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    manager = _running_manager(monkeypatch, fake)
    manager.exec_argv(["ls"])
    assert "timeout" not in fake.args
    assert fake.timeout == docker_manager.DEFAULT_HOST_TIMEOUT_SECONDS


def test_exec_argv_timeout_wraps_the_list_and_widens_the_host_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    manager = _running_manager(monkeypatch, fake)
    manager.exec_argv(["sleep", "60"], inner_timeout=30)
    assert fake.args == [
        "exec", "--workdir", "/testbed", "c1",
        "timeout", "-k", "5s", "30s", "sleep", "60",
    ]
    # The host gives up last: 30 + 5 (SIGKILL grace) + 15 (client grace).
    assert fake.timeout == 50.0
    assert "bash" not in fake.args


@pytest.mark.parametrize(
    ("exit_code", "timed_out"),
    [(0, False), (1, False), (124, True), (137, True)],
)
def test_exec_argv_flags_the_exit_codes_of_timeout(
    monkeypatch: pytest.MonkeyPatch, exit_code: int, timed_out: bool
) -> None:
    manager = _running_manager(monkeypatch, RecordingDocker(exit_code))
    result = manager.exec_argv(["sleep", "60"], inner_timeout=1)
    assert result.timed_out is timed_out


def test_exec_argv_before_start_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    with pytest.raises(DockerError):
        DockerManager("img:latest", "task-1").exec_argv(["ls"])


def test_exec_shell_builds_the_command_with_conda_and_the_workdir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    manager = _running_manager(monkeypatch, fake)
    manager.exec_shell("pytest -x")
    assert fake.args[:6] == [
        "exec", "--workdir", "/testbed", "c1", "bash", "-c",
    ]
    # The whole script is ONE argument, so the host shell never sees it.
    assert len(fake.args) == 7
    assert fake.args[6] == f"{docker_manager.CONDA_ACTIVATE} && pytest -x"


def test_exec_shell_honours_a_custom_workdir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    manager = _running_manager(monkeypatch, fake)
    manager.exec_shell("ls", workdir="/tmp")
    assert fake.args[1:3] == ["--workdir", "/tmp"]


def test_exec_shell_without_conda_leaves_the_command_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    manager = _running_manager(monkeypatch, fake)
    manager.exec_shell("echo hi", use_conda=False)
    assert docker_manager.CONDA_ACTIVATE not in fake.args[6]
    assert fake.args[6] == "echo hi"


def test_exec_shell_timeout_wraps_the_script_and_widens_the_host_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    manager = _running_manager(monkeypatch, fake)
    manager.exec_shell("sleep 60", use_conda=False, inner_timeout=30)
    # `timeout` runs inside the container, around an inner `bash -c`.
    assert fake.args[6] == "timeout -k 5s 30s bash -c 'sleep 60'"
    # The host gives up last: 30 + 5 (SIGKILL grace) + 15 (client grace).
    assert fake.timeout == 50.0


@pytest.mark.parametrize(
    ("exit_code", "timed_out"),
    [(0, False), (1, False), (124, True), (137, True)],
)
def test_exec_shell_flags_the_exit_codes_of_timeout(
    monkeypatch: pytest.MonkeyPatch, exit_code: int, timed_out: bool
) -> None:
    manager = _running_manager(monkeypatch, RecordingDocker(exit_code))
    result = manager.exec_shell("sleep 60", inner_timeout=1)
    assert result.timed_out is timed_out


def test_exec_shell_before_start_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = RecordingDocker()
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    with pytest.raises(DockerError):
        DockerManager("img:latest", "task-1").exec_shell("ls")
    assert fake.args == []


def test_stop_without_start_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing was created, so there is nothing to remove, and no error."""
    fake = FakeDocker()
    manager = _manager(monkeypatch, fake)
    manager.stop()
    assert fake.verbs == []


def test_second_start_creates_nothing_more(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeDocker()
    manager = _manager(monkeypatch, fake)
    manager.start()
    manager.start()
    assert fake.verbs == ["image-inspect", "run"]


class ImageDocker:
    """Stand-in for run_docker_command, for the `ensure_image` paths."""

    def __init__(self, inspect_ok: bool, pull_ok: bool) -> None:
        self.inspect_ok = inspect_ok
        self.pull_ok = pull_ok
        self.verbs: List[str] = []

    def __call__(self, args: List[str], timeout: float = 0.0) -> CommandResult:
        verb = args[0]
        self.verbs.append(verb)
        if verb == "image":
            return CommandResult(exit_code=0 if self.inspect_ok else 1)
        if verb == "pull":
            return CommandResult(
                exit_code=0 if self.pull_ok else 1,
                stderr="" if self.pull_ok else "manifest unknown",
            )
        return CommandResult()


def test_ensure_image_skips_the_pull_when_the_image_is_local(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ImageDocker(inspect_ok=True, pull_ok=True)
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    DockerManager("img:latest", "task-1").ensure_image()
    assert fake.verbs == ["image"]


def test_ensure_image_pulls_a_missing_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ImageDocker(inspect_ok=False, pull_ok=True)
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    DockerManager("img:latest", "task-1").ensure_image()
    assert fake.verbs == ["image", "pull"]


def test_ensure_image_raises_when_the_pull_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = ImageDocker(inspect_ok=False, pull_ok=False)
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    with pytest.raises(DockerError, match="could not be pulled"):
        DockerManager("img:latest", "task-1").ensure_image()
    assert fake.verbs == ["image", "pull"]


# --- copy_in ----------------------------------------------------------


def _record_copy(
    monkeypatch: pytest.MonkeyPatch, result: CommandResult
) -> list[tuple[list[str], bytes]]:
    calls: list[tuple[list[str], bytes]] = []

    def fake(
        args: list[str], timeout: float = 0.0, stdin: bytes = b""
    ) -> CommandResult:
        calls.append((args, stdin))
        return result

    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
    return calls


def test_copy_in_sends_the_content_without_docker_cp(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """docker cp fails on a rootless Docker: it copies the host owner."""
    calls = _record_copy(monkeypatch, CommandResult())
    source = tmp_path / "x.py"
    source.write_bytes("a = 'é'\n".encode())

    DockerManager.use_existing_container("c").copy_in(
        source, "/testbed/a b.py")

    [(args, stdin)] = calls
    assert args[0] == "exec"
    assert "--interactive" in args
    assert args[-1] == "/testbed/a b.py"
    assert stdin == source.read_bytes()


def test_copy_in_reports_a_failed_write(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _record_copy(
        monkeypatch, CommandResult(exit_code=1, stderr="Read-only"))
    source = tmp_path / "x.py"
    source.write_text("")

    with pytest.raises(DockerError, match="Read-only"):
        DockerManager.use_existing_container("c").copy_in(source, "/x.py")


def test_copy_in_reports_a_missing_host_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _record_copy(monkeypatch, CommandResult())

    with pytest.raises(DockerError, match="Could not read"):
        DockerManager.use_existing_container("c").copy_in(
            tmp_path / "gone.py", "/x.py")
    assert calls == []
