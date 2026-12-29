"""Unit tests for src/mcp/dynamic_manual.py."""

from typing import Any, Dict, List, Optional

import mcp.types as mcp_types
import pytest

from src.mcp.client import MCPClient
from src.mcp.dynamic_manual import (
    _type_of,
    build_manual,
    estimate_tokens,
)
from src.models.models_public import SandboxConfig
from tests.test_mcp_client import STDIO_SPEC

HELPERS = (
    "mcp_list_resources", "mcp_read_resource",
    "mcp_list_prompts", "mcp_get_prompt",
)


def _tool(
    name: str,
    properties: Dict[str, Any],
    output_schema: Optional[Dict[str, Any]] = None,
    description: Optional[str] = None,
) -> mcp_types.Tool:
    """Build an MCP tool description by hand (no server needed)."""
    return mcp_types.Tool(
        name=name,
        input_schema={"type": "object", "properties": properties},
        output_schema=output_schema,
        description=description,
    )


@pytest.fixture(scope="module")
def fake_tools() -> List[mcp_types.Tool]:
    """The tools of the fake server, as discovered over stdio."""
    with MCPClient(STDIO_SPEC, request_timeout_seconds=10) as client:
        return client.list_tools()


@pytest.mark.parametrize(
    ("schema", "expected"),
    [
        ({"type": "string"}, "str"),
        ({"type": "integer"}, "int"),
        ({"type": "number"}, "float"),
        ({"type": "boolean"}, "bool"),
        ({"type": "object"}, "dict"),
        ({"type": "array", "items": {"type": "string"}}, "list[str]"),
        ({"type": "array"}, "list"),
        ({"anyOf": [{"type": "integer"}, {"type": "null"}]}, "int | None"),
        ({}, "Any"),
    ],
)
def test_json_schema_types_become_python_types(
    schema: Dict[str, Any], expected: str
) -> None:
    """Each basic JSON Schema type has its Python annotation."""
    assert _type_of(schema) == expected


def test_without_server_only_final_answer_is_described() -> None:
    """No server: final_answer only, no tool and no MCP helper."""
    manual = build_manual(None)
    assert "final_answer(answer)" in manual
    assert "provided by the sandbox" in manual
    for helper in HELPERS:
        assert helper not in manual


def test_fake_server_manual(fake_tools: List[mcp_types.Tool]) -> None:
    """The manual describes the fake tools, under their Python names."""
    manual = build_manual(fake_tools)
    assert "zorglub_multiply(a: int, b: int) -> int" in manual
    assert "weird_name(text: str) -> dict" in manual
    assert "weird-name" not in manual
    assert "run_tests" not in manual


def test_manual_always_has_final_answer_helpers_and_print(
    fake_tools: List[mcp_types.Tool],
) -> None:
    """final_answer, the 4 helpers (one line) and the print reminder."""
    manual = build_manual(fake_tools)
    assert "final_answer(answer): provided by the sandbox" in manual
    helper_lines = [
        line for line in manual.splitlines() if "mcp_list_resources" in line
    ]
    assert len(helper_lines) == 1
    for helper in HELPERS:
        assert helper in helper_lines[0]
    assert "print()" in manual


def test_defaults_optional_and_return_type() -> None:
    """Defaults are shown; the FastMCP "result" wrapper is unwrapped."""
    tool = _tool(
        "search",
        {
            "query": {"type": "string"},
            "limit": {
                "anyOf": [{"type": "integer"}, {"type": "null"}],
                "default": None,
            },
            "tags": {
                "type": "array", "items": {"type": "string"}, "default": [],
            },
        },
        output_schema={
            "type": "object",
            "properties": {
                "result": {"type": "array", "items": {"type": "integer"}},
            },
            "x-fastmcp-wrap-result": True,
        },
    )
    assert (
        "search(query: str, limit: int | None = None, "
        "tags: list[str] = []) -> list[int]"
    ) in build_manual([tool])


def test_no_output_schema_means_no_return_type() -> None:
    """Without outputSchema the signature has no "->"."""
    manual = build_manual([_tool("ping", {})])
    assert "- ping()\n" in manual


def test_only_the_first_sentence_is_kept() -> None:
    """Long descriptions are cut after their first sentence."""
    tool = _tool(
        "ping", {},
        description="Check the server.\nIt answers pong. Never fails.",
    )
    manual = build_manual([tool])
    assert "- ping(): Check the server." in manual
    assert "pong" not in manual


def test_estimate_tokens_is_chars_divided_by_three() -> None:
    """The manual is prose: its ratio is not the one of the agent loop."""
    assert estimate_tokens("x" * 30) == 10
    assert estimate_tokens("") == 0


def test_sandbox_rules_come_from_the_config() -> None:
    """The LLM reads the real limits, whatever the config."""
    config = SandboxConfig(
        authorized_imports=["math", "math.*", "os.*"],
        allowed_directories=["/data"],
        max_execution_time_seconds=7,
        max_memory_mb=99,
    )
    rules = build_manual(None, config).splitlines()[-1]
    assert rules == (
        "Sandbox rules: imports limited to math, os; open() only under "
        "/data; no network, no eval/exec/input; 7 s and 99 MB per execution."
    )


def test_sandbox_rules_stay_short() -> None:
    """They are sent at every turn, out of 6 000 input tokens on MBPP."""
    rules = build_manual(None, SandboxConfig()).splitlines()[-1]
    assert rules.startswith("Sandbox rules:")
    assert estimate_tokens(rules) < 100
