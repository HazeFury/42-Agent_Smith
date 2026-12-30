"""Unit tests for src/mcp/client.py."""

import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from src.core.exceptions import MCPCommunicationError
from src.mcp.client import MCPClient
from src.models.models_private import MCPServerSpec

FAKE_SERVER = Path(__file__).parent / "fixtures" / "fake_mcp_server.py"
STDIO_SPEC = MCPServerSpec(command=sys.executable, args=[str(FAKE_SERVER)])


def test_from_stdio_command_splits_like_a_shell() -> None:
    """The command line is split with shlex (quotes are respected)."""
    spec = MCPServerSpec.from_stdio_command(
        'python mcp_tools_mbpp.py --name "my server"', cwd="/tmp"
    )
    assert spec.command == "python"
    assert spec.args == ["mcp_tools_mbpp.py", "--name", "my server"]
    assert spec.cwd == "/tmp"
    assert spec.url is None


def test_from_url_accepts_http_and_https() -> None:
    """Both http and https URLs are valid."""
    for url in ("http://127.0.0.1:8000/mcp", "https://example.com/mcp"):
        spec = MCPServerSpec.from_url(url)
        assert spec.url == url
        assert spec.command is None


def test_neither_command_nor_url_is_rejected() -> None:
    """An empty spec is refused."""
    with pytest.raises(ValidationError):
        MCPServerSpec()


def test_both_command_and_url_are_rejected() -> None:
    """Giving both transports is refused."""
    with pytest.raises(ValidationError):
        MCPServerSpec(command="python", url="http://127.0.0.1:8000/mcp")


@pytest.mark.parametrize("cmd", ["", "   "])
def test_empty_stdio_command_is_rejected(cmd: str) -> None:
    """A blank command line is refused."""
    with pytest.raises(ValidationError):
        MCPServerSpec.from_stdio_command(cmd)


def test_unbalanced_quotes_are_rejected() -> None:
    """A command with an unclosed quote is refused."""
    with pytest.raises(ValueError):
        MCPServerSpec.from_stdio_command('python "oops')


@pytest.mark.parametrize(
    "url", ["ftp://host/mcp", "127.0.0.1:8000/mcp", "http://", "mcp"]
)
def test_invalid_urls_are_rejected(url: str) -> None:
    """Only http(s) URLs with a host are accepted."""
    with pytest.raises(ValidationError):
        MCPServerSpec.from_url(url)


def test_stdio_options_with_url_are_rejected() -> None:
    """args/cwd/env make no sense for an HTTP server."""
    with pytest.raises(ValidationError):
        MCPServerSpec(url="http://127.0.0.1:8000/mcp", args=["x"])


def test_stdio_lists_the_fake_tools() -> None:
    """The client discovers the tools of an unknown server."""
    with MCPClient(STDIO_SPEC, request_timeout_seconds=10) as client:
        names = [tool.name for tool in client.list_tools()]
    assert "zorglub_multiply" in names
    assert "weird-name" in names


def test_stdio_call_tool_returns_the_result() -> None:
    """zorglub_multiply(6, 7) gives 42."""
    with MCPClient(STDIO_SPEC, request_timeout_seconds=10) as client:
        result = client.call_tool("zorglub_multiply", {"a": 6, "b": 7})
    assert result.is_error is False
    assert result.data == 42


def test_tool_slower_than_timeout_raises() -> None:
    """A tool running past the client timeout raises quickly."""
    with MCPClient(STDIO_SPEC, request_timeout_seconds=1) as client:
        start = time.monotonic()
        with pytest.raises(MCPCommunicationError):
            client.call_tool("slow_tool", {"seconds": 10})
        assert time.monotonic() - start < 5


def test_close_is_idempotent() -> None:
    """close() can be called several times, even before connect()."""
    client = MCPClient(STDIO_SPEC, request_timeout_seconds=10)
    client.close()
    client.connect()
    client.close()
    client.close()
    with pytest.raises(MCPCommunicationError):
        client.list_tools()


def _free_port() -> int:
    """Ask the OS for a free TCP port (bind on port 0)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _wait_for_port(port: int, timeout_seconds: float) -> None:
    """Wait until something accepts TCP connections on ``port``."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.1)
    raise TimeoutError(f"nothing listening on port {port}")


def test_http_lists_the_fake_tools() -> None:
    """Same discovery over streamable HTTP."""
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
        with MCPClient(spec, request_timeout_seconds=10) as client:
            names = [tool.name for tool in client.list_tools()]
        assert "zorglub_multiply" in names
    finally:
        server.kill()
        server.wait(timeout=5)


def test_task_deadline_cuts_a_request_before_the_request_timeout() -> None:
    """A request never waits past the deadline, whatever the timeout."""
    with MCPClient(STDIO_SPEC, request_timeout_seconds=30) as client:
        client.task_deadline = time.monotonic() + 1
        start = time.monotonic()
        with pytest.raises(MCPCommunicationError):
            client.call_tool("slow_tool", {"seconds": 10})
        assert time.monotonic() - start < 5
