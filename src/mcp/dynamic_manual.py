"""Describe the functions of the sandbox to the LLM.

The LLM does not see the MCP server. This text tells it which functions exist
and how to call them.

Example:
    zorglub_multiply(a: int, b: int) -> int: Multiply two integers.
"""

import re
from typing import Any, Dict, List, Optional

import mcp.types as mcp_types

from src.mcp.bridge import python_tool_names
from src.models.models_public import SandboxConfig

JSON_TO_PYTHON = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "null": "None",
    "array": "list",
    "object": "dict",
}
"""Python name of each basic JSON Schema type."""

FINAL_ANSWER_LINE = (
    "final_answer(answer): provided by the sandbox, call it once with "
    "your final answer."
)
PRINT_REMINDER = (
    "Tools return a value and print nothing: use print() to see a result."
)
HELPERS_LINE = (
    "MCP helpers: mcp_list_resources(), mcp_read_resource(uri), "
    "mcp_list_prompts(), mcp_get_prompt(name, **arguments)."
)


def _type_of(schema: Dict[str, Any]) -> str:
    """Convert a JSON Schema type into a Python type.

    For example, {"type": "array", "items": {"type": "string"}} gives
    "list[str]".
    """
    if "anyOf" in schema:
        return " | ".join(_type_of(option) for option in schema["anyOf"])
    json_type = schema.get("type")
    if json_type == "array" and "items" in schema:
        return f"list[{_type_of(schema['items'])}]"
    if isinstance(json_type, str):
        return JSON_TO_PYTHON.get(json_type, "Any")
    return "Any"


def _parameters(input_schema: Dict[str, Any]) -> str:
    """Write the parameters of a tool, such as "a: int, b: int = 1".

    They keep the order of the schema, which is also the one of the bridge.
    """
    parts = []
    for name, schema in input_schema.get("properties", {}).items():
        part = f"{name}: {_type_of(schema)}"
        if "default" in schema:
            part += f" = {schema['default']!r}"
        parts.append(part)
    return ", ".join(parts)


def _return_type(output_schema: Optional[Dict[str, Any]]) -> str:
    """Write the return type of a tool, such as " -> int", if it has one.

    FastMCP puts a simple result inside {"result": ...} and the bridge takes it
    out, so the manual shows the type of "result".
    """
    if not output_schema:
        return ""
    if output_schema.get("x-fastmcp-wrap-result"):
        output_schema = output_schema["properties"]["result"]
    return f" -> {_type_of(output_schema)}"


def _first_sentence(description: Optional[str]) -> str:
    """Return the first sentence of a description, on one line."""
    text = " ".join((description or "").split())
    return re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]


def _sandbox_rules(config: SandboxConfig) -> str:
    """Write the rules of the sandbox in one line.

    The LLM knows them from the start, so it does not waste iterations on code
    that will be refused.
    """
    # "math" and "math.*" are the same information for the LLM.
    imports = dict.fromkeys(
        name.removesuffix(".*") for name in config.authorized_imports
    )
    return (
        f"Sandbox rules: imports limited to {', '.join(imports) or 'none'}; "
        "open() only under "
        f"{', '.join(config.allowed_directories) or 'no directory'}; "
        "no network, no eval/exec/input; "
        f"{config.max_execution_time_seconds} s and "
        f"{config.max_memory_mb} MB per execution."
    )


def build_manual(
    tools: Optional[List[mcp_types.Tool]],
    config: Optional[SandboxConfig] = None,
) -> str:
    """Build the manual of the functions available in the sandbox.

    Args:
        tools: Tools of the MCP server. None if there is no server.
        config: Limits of the sandbox, written in the last line. None adds no
            line.

    Returns:
        The manual, with one line per function.
    """
    lines = ["Functions available in the sandbox:", f"- {FINAL_ANSWER_LINE}"]
    if tools is not None:
        by_name = {tool.name: tool for tool in tools}
        for python_name, mcp_name in python_tool_names(by_name).items():
            tool = by_name[mcp_name]
            signature = (
                f"{python_name}({_parameters(tool.input_schema)})"
                f"{_return_type(tool.output_schema)}"
            )
            sentence = _first_sentence(tool.description)
            lines.append(
                f"- {signature}: {sentence}" if sentence else f"- {signature}"
            )
        lines.append(f"- {HELPERS_LINE}")
        lines.append(PRINT_REMINDER)
    if config is not None:
        lines.append(_sandbox_rules(config))
    return "\n".join(lines)
