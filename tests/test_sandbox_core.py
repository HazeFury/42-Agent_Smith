"""Unit tests for SandboxRunner core execution engine."""

import signal
import time
from collections.abc import Iterator
from typing import Any

import pytest

from src.models.models_public import SandboxConfig
from src.sandbox import core
from src.sandbox.core import SandboxRunner


def test_basic_execution() -> None:
    """Verify that a simple Python snippet executes and captures stdout."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        result = runner.execute("print('Hello from Sandbox!')")
        assert result.success is True
        assert "Hello from Sandbox!" in result.stdout
        assert result.is_final_answer is False
        assert result.error is None


def test_state_persistence_across_executions() -> None:
    """Verify variables and state persist between consecutive calls."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        # Step 1: Define variable and function
        res1 = runner.execute(
            "counter = 10\n"
            "def double(v):\n"
            "    return v * 2"
        )
        assert res1.success is True

        # Step 2: Use previously defined variable and function
        res2 = runner.execute(
            "counter = double(counter)\n"
            "print(counter)"
        )
        assert res2.success is True
        assert "20" in res2.stdout


def test_final_answer_interception() -> None:
    """Verify that final_answer() signals task completion with solution."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        code = (
            "solution = 'def solve(): return 42'\n"
            "final_answer(solution)"
        )
        result = runner.execute(code)
        assert result.success is True
        assert result.is_final_answer is True
        assert result.final_answer_value == "def solve(): return 42"


def test_custom_tools_namespace() -> None:
    """Verify tools provided in tools_namespace are callable in sandbox."""
    def custom_add(a: int, b: int) -> int:
        return a + b

    config = SandboxConfig(max_execution_time_seconds=5)
    tools = {"custom_add": custom_add}
    with SandboxRunner(config, tools_namespace=tools) as runner:
        result = runner.execute(
            "res = custom_add(15, 27)\n"
            "print(f'Sum: {res}')"
        )
        assert result.success is True
        assert "Sum: 42" in result.stdout


def test_output_truncation() -> None:
    """Verify output exceeding 4000 characters is truncated with notice."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        # Generate 6000 characters of output
        result = runner.execute("print('A' * 6000)")
        assert result.success is True
        assert result.truncated is True
        assert "Tool output was truncated due to size limits" in result.output
        assert result.output.startswith("A" * 4000)


def test_huge_print_keeps_the_worker() -> None:
    """The output is cut before it is sent, so the variables survive."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        result = runner.execute("keep = 1\nprint('x' * 3_000_000)")
        after = runner.execute("print(keep)")
    assert result.success is True, result.error
    assert result.truncated is True
    assert "of 3000001 characters" in result.stdout
    assert after.stdout == "1\n"


def test_truncation_keeps_error() -> None:
    """The LLM needs the error more than the end of a long stdout."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        result = runner.execute("print('A' * 5000)\n1 / 0")
    assert "Tool output was truncated" in result.output
    assert "ZeroDivisionError" in result.output


def test_execution_timeout_and_worker_recovery() -> None:
    """Verify runaway loops trigger timeout and allow subsequent calls."""
    config = SandboxConfig(max_execution_time_seconds=1)
    with SandboxRunner(config) as runner:
        # Runaway loop exceeding 1 second
        start = time.perf_counter()
        result = runner.execute("while True:\n    pass")
        elapsed = time.perf_counter() - start

        assert result.success is False
        assert "Execution hit the sandbox timeout" in (result.error or "")
        assert elapsed >= 1.0

        # Verify that runner recovered and executes subsequent code cleanly.
        # The worker is respawned lazily, by this very call.
        recovery_result = runner.execute("print('Alive again!')")
        assert recovery_result.success is True
        assert "Alive again!" in recovery_result.stdout


def test_task_deadline_cuts_an_execution_short() -> None:
    """A caller deadline tighter than the ceiling bounds the call."""
    config = SandboxConfig(max_execution_time_seconds=30)
    with SandboxRunner(config) as runner:
        start = time.perf_counter()
        result = runner.execute(
            "while True:\n    pass", remaining_task_seconds=1.0
        )
        elapsed = time.perf_counter() - start

        assert result.success is False
        assert 1.0 <= elapsed < 5.0
        # The ceiling never fired, so the code is not what is blamed.
        assert "task ran out of time" in (result.error or "")
        assert "sandbox timeout" not in (result.error or "")


def test_task_deadline_never_widens_the_ceiling() -> None:
    """A generous caller deadline leaves the config ceiling in charge."""
    config = SandboxConfig(max_execution_time_seconds=1)
    with SandboxRunner(config) as runner:
        start = time.perf_counter()
        result = runner.execute(
            "while True:\n    pass", remaining_task_seconds=60.0
        )
        elapsed = time.perf_counter() - start

        assert result.success is False
        assert 1.0 <= elapsed < 5.0
        assert "Execution hit the sandbox timeout" in (result.error or "")


def test_spent_task_deadline_still_returns_a_result() -> None:
    """An exhausted budget yields a failure, never a negative poll."""
    config = SandboxConfig(max_execution_time_seconds=30)
    with SandboxRunner(config) as runner:
        result = runner.execute(
            "while True:\n    pass", remaining_task_seconds=0.0
        )
        assert result.success is False
        assert "task ran out of time" in (result.error or "")


def test_error_traceback_capture() -> None:
    """Verify unhandled exceptions produce structured error traces."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        result = runner.execute("1 / 0")
        assert result.success is False
        assert result.error is not None
        assert "ZeroDivisionError" in result.error
        assert "[error]" in result.output


def test_reset_clears_namespace() -> None:
    """Verify that reset() clears user-defined variables from memory."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        runner.execute("temp_var = 999")
        runner.reset()
        res = runner.execute("print(temp_var)")
        assert res.success is False
        assert "NameError" in (res.error or "")


def test_startup_failure_is_explained() -> None:
    """Without its protections the worker does not start at all."""
    config = SandboxConfig(max_memory_mb=10 ** 18)  # refused by Linux
    with pytest.raises(RuntimeError, match="max_memory_mb"):
        SandboxRunner(config)


def test_refused_code_never_reaches_the_worker(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal of the static check is returned and nothing is executed."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        runner.execute("value = 'unchanged'")
        with monkeypatch.context() as patch:
            patch.setattr(core, "check_code", lambda *_: "refused: reason")
            refused = runner.execute("value = 'changed'")
        after = runner.execute("print(value)")
    assert refused.success is False
    assert refused.error == "refused: reason"
    assert "refused: reason" in refused.output
    assert after.stdout == "unchanged\n"


@pytest.mark.parametrize("data", [
    None, "text", {"execution_time_ms": "abc"}, {"stdout": ["not", "text"]},
])
def test_malformed_result_restarts_the_worker(
    data: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forged result must not crash the parent (SANDBOX_REVIEW bug 5)."""
    forged = {"cmd": "EXECUTION_RESULT", "status": "OK", "data": data}
    real_recv = core._recv_json
    messages = [forged]

    def recv_forged_once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        received = real_recv(*args, **kwargs)
        return messages.pop() if messages else received

    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        monkeypatch.setattr(core, "_recv_json", recv_forged_once)
        result = runner.execute("print('real result')")
        after = runner.execute("print('alive')")
    assert result.success is False
    assert "Malformed" in (result.error or "")
    assert after.stdout == "alive\n"


def test_circular_tool_result_is_an_ordinary_error() -> None:
    """A tool result that JSON cannot hold must not break the sandbox."""
    def circular() -> list[Any]:
        value: list[Any] = []
        value.append(value)
        return value

    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config, {"circular": circular}) as runner:
        result = runner.execute("keep = 1\ncircular()")
        after = runner.execute("print(keep)")
    assert "non-JSON-serializable" in (result.error or "")
    assert after.stdout == "1\n"


class Interruption(BaseException):
    """Stands for a Ctrl+C or a signal received by the parent."""


@pytest.fixture
def interrupted_runner() -> Iterator[SandboxRunner]:
    """Sandbox whose parent gets an exception from SIGALRM or a tool."""
    def interrupt(*_: object) -> None:
        raise Interruption

    previous = signal.signal(signal.SIGALRM, interrupt)
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config, {"interrupted": interrupt}) as runner:
        try:
            yield runner
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)


@pytest.mark.parametrize("code", [
    "for _ in range(10 ** 7):\n    pass\nprint('stale')",
    # The worker waits for the answer of the tool, which never comes.
    "interrupted()",
])
@pytest.mark.parametrize("reset", [False, True])
def test_stale_result_is_never_returned(
    interrupted_runner: SandboxRunner, code: str, reset: bool
) -> None:
    """An interrupted call must not give its result to the next one."""
    signal.setitimer(signal.ITIMER_REAL, 0.1)
    with pytest.raises(Interruption):
        interrupted_runner.execute(code)
    signal.setitimer(signal.ITIMER_REAL, 0)
    time.sleep(0.6)  # the worker has time to send its late result
    if reset:
        interrupted_runner.reset()
    result = interrupted_runner.execute("print('mine')")
    assert result.stdout == "mine\n", result.error
