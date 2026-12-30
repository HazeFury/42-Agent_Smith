"""Unit tests for src/mcp/bridge.py."""

import json
import sys
from pathlib import Path
from typing import Any, Callable, Dict, Iterator
from unittest.mock import patch

import pytest

from src.mcp import bridge
from src.mcp.bridge import build_tools_namespace, python_tool_names
from src.mcp.client import MCPClient
from src.models.models_private import MCPServerSpec

FAKE_SERVER = Path(__file__).parent / "fixtures" / "fake_mcp_server.py"
STDIO_SPEC = MCPServerSpec(command=sys.executable, args=[str(FAKE_SERVER)])


def test_valid_names_are_kept() -> None:
    """Names already valid in Python are not touched."""
    names = ["run_tests", "zorglub_multiply"]
    assert python_tool_names(names) == {
        "run_tests": "run_tests",
        "zorglub_multiply": "zorglub_multiply",
    }


@pytest.mark.parametrize(
    ("mcp_name", "python_name"),
    [
        ("weird-name", "weird_name"),
        ("get.weather v2", "get_weather_v2"),
        ("2fa", "mcp_2fa"),
        ("class", "mcp_class"),
        ("print", "mcp_print"),
        ("final_answer", "mcp_final_answer"),
        ("mcp_get_prompt", "mcp_mcp_get_prompt"),
        ("", "mcp_"),
    ],
)
def test_invalid_names_are_renamed(mcp_name: str, python_name: str) -> None:
    """Each problematic name gets a valid, non-conflicting name."""
    assert python_tool_names([mcp_name]) == {python_name: mcp_name}
    assert python_name.isidentifier()


def test_collisions_are_resolved_deterministically() -> None:
    """Two names cleaned to the same identifier get distinct names."""
    expected = {"a_b": "a_b", "a_b_2": "a-b", "a_b_3": "a.b"}
    assert python_tool_names(["a.b", "a-b", "a_b"]) == expected
    assert python_tool_names(["a_b", "a-b", "a.b"]) == expected


def test_each_renaming_logs_a_warning() -> None:
    """A warning is logged for each renamed tool, none for the others."""
    with patch.object(bridge.logger, "warning") as warning:
        python_tool_names(["ok_name", "weird-name", "print"])
    assert warning.call_count == 2


@pytest.fixture
def tools() -> Iterator[Dict[str, Callable[..., Any]]]:
    """Tools namespace built from the fake server (stdio)."""
    with MCPClient(STDIO_SPEC, request_timeout_seconds=10) as client:
        yield build_tools_namespace(client)


def test_tool_works_with_positional_and_keyword_arguments(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """zorglub_multiply(6, 7) == 42, however the arguments are passed."""
    multiply = tools["zorglub_multiply"]
    assert multiply(6, 7) == 42
    assert multiply(a=6, b=7) == 42
    assert multiply(6, b=7) == 42


def test_renamed_tool_is_callable(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """'weird-name' is exposed as weird_name and returns its dict."""
    assert "weird_name" in tools
    assert tools["weird_name"]("abc") == {"text": "abc", "length": 3}
    assert tools["weird_name"].__name__ == "weird_name"


def test_wrapper_has_the_tool_description(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """The docstring of the wrapper is the MCP description."""
    assert tools["zorglub_multiply"].__doc__ == "Multiply two integers."


def test_failing_tool_raises_a_readable_error(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """A tool error becomes an exception carrying the server message."""
    with pytest.raises(RuntimeError, match="failing_tool always fails"):
        tools["failing_tool"]()


def test_wrong_arguments_raise_type_error(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """Too many arguments, or one given twice, raise TypeError."""
    with pytest.raises(TypeError, match="takes 2 arguments"):
        tools["zorglub_multiply"](1, 2, 3)
    with pytest.raises(TypeError, match="multiple values"):
        tools["zorglub_multiply"](6, a=7)


def test_helpers_list_and_read_resources(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """Resources are listed as dicts and read as text."""
    resources = tools["mcp_list_resources"]()
    assert {
        "uri": "fake://info",
        "name": "info",
        "description": "Static information about the fake server.",
    } in resources
    assert tools["mcp_read_resource"]("fake://info") == "fake server for tests"


def test_helpers_list_and_get_prompts(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """Prompts are listed with their arguments and rendered as text."""
    prompts = tools["mcp_list_prompts"]()
    assert {
        "name": "fake_prompt",
        "description": "A tiny prompt with one argument.",
        "arguments": ["topic"],
    } in prompts
    assert (
        tools["mcp_get_prompt"]("fake_prompt", topic="MCP")
        == "Talk about MCP."
    )


def test_helpers_return_json_serializable_values(
    tools: Dict[str, Callable[..., Any]],
) -> None:
    """Every helper result can cross the sandbox JSON pipe."""
    json.dumps(
        [
            tools["mcp_list_resources"](),
            tools["mcp_read_resource"]("fake://info"),
            tools["mcp_list_prompts"](),
            tools["mcp_get_prompt"]("fake_prompt", topic="x"),
        ]
    )
