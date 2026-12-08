"""Unit tests for src/mcp/client.py."""

import pytest
from pydantic import ValidationError

from src.mcp.client import MCPServerSpec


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
    """shlex refuses a command with an unclosed quote."""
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
