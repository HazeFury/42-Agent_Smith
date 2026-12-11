"""Sandbox manual: the tools documentation fed to the LLM.

It is built from tool schemas in the shape an MCP server lists them
(name, description, inputSchema), so that the schemas of a connected
server can be passed in unchanged.
"""

from typing import Any

MANUAL_HEADER = (
    "Tools, already available as Python functions (no import). A call "
    "returns a value and displays nothing: print it."
)


def format_parameter(
        name: str, schema: dict[str, Any], required: bool) -> str:
    """Describe one parameter of a tool, as "name: type"."""
    kind = schema.get("type", "any")
    if kind == "array":
        kind = f"array[{schema.get('items', {}).get('type', 'any')}]"
    text = f"{name}: {kind}"
    return text if required else f"{text} (optional)"


def format_manual(tools: list[dict[str, Any]]) -> str:
    """Write the manual of the given tools.

    Args:
        tools: One dict per tool, with "name" and optionally
            "description" and "inputSchema" (a JSON schema object).

    Returns:
        A header and one line per tool, or "" without any tool.
    """
    if not tools:
        return ""
    lines = [MANUAL_HEADER]
    for tool in tools:
        schema = tool.get("inputSchema", {})
        required = schema.get("required", [])
        parameters = ", ".join(
            format_parameter(name, details, name in required)
            for name, details in schema.get("properties", {}).items()
        )
        description = " ".join((tool.get("description") or "").split())
        lines.append(f"- {tool['name']}({parameters}): {description}")
    return "\n".join(lines)
