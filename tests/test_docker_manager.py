"""Tests for the cleanup guarantees of DockerManager.start()."""

from __future__ import annotations

import signal
from typing import List

import pytest

from src.core.exceptions import DockerError
from src.core.shutdown import ShutdownRequested
from src.models.models_private import CommandResult
from src.tools import docker_manager
from src.tools.docker_manager import DockerManager


class FakeDocker:
    """Stand-in for run_docker_command: records the calls it receives."""

    def __init__(
        self,
        run_result: CommandResult | None = None,
        run_raises: BaseException | None = None,
        rm_result: CommandResult | None = None,
    ) -> None:
        self.run_result = run_result or CommandResult()
        self.run_raises = run_raises
        self.rm_result = rm_result or CommandResult()
        self.verbs: List[str] = []

    def __call__(self, args: List[str], timeout: float = 0.0) -> CommandResult:
        verb = args[0] if args[0] != "image" else "image-inspect"
        self.verbs.append(verb)
        if verb == "run" and self.run_raises is not None:
            raise self.run_raises
        if verb == "run":
            return self.run_result
        if verb == "rm":
            return self.rm_result
        return CommandResult()


def _manager(
    monkeypatch: pytest.MonkeyPatch, fake: FakeDocker
) -> DockerManager:
    monkeypatch.setattr(docker_manager, "run_docker_command", fake)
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
    fake = FakeDocker(run_result=CommandResult(exit_code=125, stderr="boom"))
    manager = _manager(monkeypatch, fake)
    with pytest.raises(DockerError):
        manager.start()
    assert fake.verbs == ["image-inspect", "run", "rm"]
    assert manager._started is False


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
    manager.exec("echo hi", use_conda=False)
    manager.stop()
    with manager:
        pass
    assert fake.verbs == ["exec"]
    assert manager.container_name == "agent_smith_task_42"
