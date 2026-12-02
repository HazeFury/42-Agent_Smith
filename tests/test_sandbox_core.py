"""Unit and integration tests for SandboxRunner core execution engine."""

import os
from pathlib import Path
import time
from typing import Any

import pytest

from src.core.extraction import CodeExtractor
from src.core.loop import AgentLoop
from src.core.prompt import PromptManager
from src.models.models_private import LLMResponse
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner


def _is_process_dead(pid: int) -> bool:
    """Return True if a process has exited (missing or zombie state)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False

    stat_path = Path(f"/proc/{pid}/stat")
    if not stat_path.exists():
        return True
    try:
        stat_text = stat_path.read_text(encoding="utf-8")
        rparen_idx = stat_text.rfind(")")
        if rparen_idx != -1:
            state = stat_text[rparen_idx + 2:rparen_idx + 3]
            return state == "Z"
    except OSError:
        return True
    return False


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
        res1 = runner.execute(
            "counter = 10\n"
            "def double(v):\n"
            "    return v * 2"
        )
        assert res1.success is True

        res2 = runner.execute(
            "counter = double(counter)\n"
            "print(counter)"
        )
        assert res2.success is True
        assert "20" in res2.stdout


def test_worker_environment_is_cleared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify os.environ is empty in worker so parent secrets are hidden."""
    monkeypatch.setenv("TEST_SECRET_API_KEY", "sk-super-secret-token")
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        res = runner.execute(
            "import os\n"
            "print(len(os.environ))\n"
            "print('TEST_SECRET_API_KEY' in os.environ)"
        )
        assert res.success is True
        lines = res.stdout.strip().splitlines()
        assert lines == ["0", "False"]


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


def test_custom_tools_namespace_rpc_relay() -> None:
    """Verify parent tools in tools_namespace work via JSON RPC relay."""

    def custom_add(a: int, b: int = 0) -> int:
        return a + b

    config = SandboxConfig(max_execution_time_seconds=5)
    tools = {"custom_add": custom_add}
    with SandboxRunner(config, tools_namespace=tools) as runner:
        result = runner.execute(
            "res = custom_add(15, b=27)\n"
            "print(f'Sum: {res}')"
        )
        assert result.success is True
        assert "Sum: 42" in result.stdout


def test_slow_tool_does_not_consume_sandbox_timeout() -> None:
    """Verify time spent in a parent tool pauses the sandbox timeout."""

    def slow_tool(delay: float) -> str:
        time.sleep(delay)
        return "tool_done"

    config = SandboxConfig(max_execution_time_seconds=1)
    with SandboxRunner(
        config, tools_namespace={"slow_tool": slow_tool}
    ) as runner:
        result = runner.execute(
            "out = slow_tool(1.3)\n"
            "print(out)"
        )
        assert result.success is True
        assert "tool_done" in result.stdout


def test_tool_rpc_error_handling() -> None:
    """Verify invalid RPC args raise TypeError and failures RuntimeError."""

    def echo_tool(val: Any) -> Any:
        if val == "boom":
            raise ValueError("parent tool exploded")
        return val

    def non_json_return_tool() -> object:
        return {1, 2, 3}

    config = SandboxConfig(max_execution_time_seconds=5)
    tools = {
        "echo_tool": echo_tool,
        "non_json_return_tool": non_json_return_tool,
    }
    with SandboxRunner(config, tools_namespace=tools) as runner:
        bad_args_res = runner.execute("echo_tool({1, 2, 3})")
        assert bad_args_res.success is False
        assert bad_args_res.error is not None
        assert "TypeError" in bad_args_res.error
        assert "JSON-serializable" in bad_args_res.error

        tool_err_res = runner.execute("echo_tool('boom')")
        assert tool_err_res.success is False
        assert tool_err_res.error is not None
        assert "RuntimeError" in tool_err_res.error
        assert "parent tool exploded" in tool_err_res.error

        bad_ret_res = runner.execute("non_json_return_tool()")
        assert bad_ret_res.success is False
        assert bad_ret_res.error is not None
        assert "RuntimeError" in bad_ret_res.error

        # Worker remains healthy after RPC errors
        ok_res = runner.execute("print(echo_tool('ok'))")
        assert ok_res.success is True
        assert "ok" in ok_res.stdout


def test_output_truncation() -> None:
    """Verify output exceeding 4000 characters is truncated with notice."""
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        result = runner.execute("print('A' * 6000)")
        assert result.success is True
        assert result.truncated is True
        assert "Tool output was truncated due to size limits" in result.output
        assert result.output.startswith("A" * 4000)


def test_execution_timeout_kills_process_group_and_recovers() -> None:
    """Verify timeout kills worker's process group and respawns cleanly."""
    recorded_pids: list[int] = []

    def record_pid(pid: int) -> None:
        recorded_pids.append(pid)

    config = SandboxConfig(max_execution_time_seconds=1)
    with SandboxRunner(
        config, tools_namespace={"record_pid": record_pid}
    ) as runner:
        parent_pgid = os.getpgrp()
        pgid_res = runner.execute(
            "import os\nprint(os.getpgrp(), os.getpid())"
        )
        assert pgid_res.success is True
        worker_pgid_str, worker_pid_str = pgid_res.stdout.strip().split()
        assert int(worker_pgid_str) == int(worker_pid_str)
        assert int(worker_pgid_str) != parent_pgid

        # Spawn a grandchild process and then hang past the timeout
        start = time.perf_counter()
        result = runner.execute(
            "import subprocess\n"
            "proc = subprocess.Popen(['sleep', '30'])\n"
            "record_pid(proc.pid)\n"
            "while True:\n"
            "    pass"
        )
        elapsed = time.perf_counter() - start

        assert result.success is False
        assert "Execution hit the timeout" in (result.error or "")
        assert elapsed >= 1.0
        assert len(recorded_pids) == 1

        grandchild_pid = recorded_pids[0]
        deadline = time.perf_counter() + 1.0
        while time.perf_counter() < deadline:
            if _is_process_dead(grandchild_pid):
                break
            time.sleep(0.05)
        assert _is_process_dead(grandchild_pid) is True

        # Verify runner recovered and executes subsequent code cleanly
        recovery_result = runner.execute("print('Alive again!')")
        assert recovery_result.success is True
        assert "Alive again!" in recovery_result.stdout


def test_ipc_max_bytes_limit_recovers_worker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify oversized IPC payloads trigger error and respawn worker."""
    monkeypatch.setattr("src.sandbox.core.MAX_IPC_BYTES", 1024)
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as runner:
        res = runner.execute("print('X' * 5000)")
        assert res.success is False
        assert res.error is not None
        assert "Sandbox IPC error" in res.error

        ok_res = runner.execute("print('recovered')")
        assert ok_res.success is True
        assert "recovered" in ok_res.stdout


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


def test_agent_loop_with_spawn_sandbox() -> None:
    """Verify AgentLoop runs end-to-end with the spawned SandboxRunner."""

    class _StubLLM:
        def __init__(self) -> None:
            self._replies = [
                "Thought: compute value\n```python\nx = 21 * 2\nprint(x)\n```",
                (
                    "Thought: submit value\n```python\n"
                    "final_answer(str(x))\n```"
                ),
            ]

        def generate(
            self,
            messages: list[dict[str, Any]],
            stop_sequences: list[str] | None = None,
        ) -> LLMResponse:
            return LLMResponse(
                text=self._replies.pop(0),
                input_tokens=10,
                output_tokens=5,
                request_time_ms=1.0,
            )

    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config) as sandbox:
        loop = AgentLoop(
            _StubLLM(), sandbox, CodeExtractor(), PromptManager()
        )
        output = loop.run("42", "mbpp", "Compute 21 * 2")

    assert output.success is True
    assert output.solution == "42"
    assert output.iterations == 2
    assert output.steps[0].sandbox_output == "Observation:\n42\n"
