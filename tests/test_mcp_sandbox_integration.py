"""Integration tests: SandboxRunner connected to a real MCP server."""

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

import pytest

from src.models.models_private import MCPServerSpec
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner
from tests.test_mcp_client import (
    FAKE_SERVER,
    STDIO_SPEC,
    _free_port,
    _wait_for_port,
)

ROOT = Path(__file__).parent.parent
MBPP_SPEC = MCPServerSpec(
    command=sys.executable,
    args=[str(ROOT / "mcp_tools_mbpp.py")],
    cwd=str(ROOT),
)
MCP_REQUEST_TIMEOUT = 10.0


def _sandbox(spec: Optional[MCPServerSpec], seconds: int = 5) -> SandboxRunner:
    """Build a sandbox with a short timeout, connected to ``spec``."""
    config = SandboxConfig(max_execution_time_seconds=seconds)
    return SandboxRunner(
        config, mcp_spec=spec, mcp_request_timeout_seconds=MCP_REQUEST_TIMEOUT
    )


def test_fake_tool_is_callable_from_sandbox_code() -> None:
    """The LLM code calls an MCP tool like a plain function."""
    with _sandbox(STDIO_SPEC) as sandbox:
        result = sandbox.execute("print(zorglub_multiply(6, 7))")
    assert result.success is True
    assert result.stdout.strip() == "42"


def test_tool_of_another_server_is_not_defined() -> None:
    """Only the tools of the connected server exist."""
    with _sandbox(STDIO_SPEC) as sandbox:
        result = sandbox.execute("run_tests('x = 1', ['assert x == 1'])")
    assert result.success is False
    assert "NameError" in (result.error or "")


@pytest.mark.parametrize(
    "spec", [STDIO_SPEC, MBPP_SPEC, None], ids=["fake", "mbpp", "no_mcp"]
)
def test_final_answer_always_works(spec: Optional[MCPServerSpec]) -> None:
    """No MCP server can remove or replace final_answer."""
    with _sandbox(spec) as sandbox:
        result = sandbox.execute("final_answer('done')")
    assert result.is_final_answer is True
    assert result.final_answer_value == "done"


def test_slow_tool_does_not_count_against_sandbox_timeout() -> None:
    """3 s spent in a tool pass a 1 s sandbox limit."""
    with _sandbox(STDIO_SPEC, seconds=1) as sandbox:
        result = sandbox.execute("slow_tool(3)")
    assert result.success is True


def test_infinite_loop_still_hits_sandbox_timeout() -> None:
    """With a server connected, the LLM code itself stays time-limited."""
    with _sandbox(STDIO_SPEC, seconds=1) as sandbox:
        start = time.monotonic()
        result = sandbox.execute("while True:\n    pass")
        elapsed = time.monotonic() - start
    assert result.success is False
    assert "timeout" in (result.error or "").lower()
    assert elapsed < 5


def test_mbpp_run_tests_with_positional_arguments() -> None:
    """run_tests(code, tests) returns a JSON string with success True."""
    code = (
        "solution = 'def add(a, b):\\n    return a + b'\n"
        "print(run_tests(solution, ['assert add(1, 2) == 3']))"
    )
    with _sandbox(MBPP_SPEC) as sandbox:
        result = sandbox.execute(code)
    assert result.success is True
    assert json.loads(result.stdout)["success"] is True


def test_fake_tool_over_http() -> None:
    """Same call when the server is reached over streamable HTTP."""
    port = _free_port()
    server = subprocess.Popen(
        [
            sys.executable,
            str(FAKE_SERVER),
            "--transport",
            "http",
            "--port",
            str(port),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_port(port, timeout_seconds=15)
        spec = MCPServerSpec.from_url(f"http://127.0.0.1:{port}/mcp")
        with _sandbox(spec) as sandbox:
            result = sandbox.execute("print(zorglub_multiply(6, 7))")
        assert result.stdout.strip() == "42"
    finally:
        server.kill()
        server.wait(timeout=5)
