"""Turn the MCP tools into Python functions for the sandbox.

An MCP tool can have any name, such as "get-weather" or "print". Each function
may then need another name, valid in Python and not already used.
"""

import builtins
import json
import keyword
import re
from typing import Any, Callable, Dict, Iterable, List

import mcp.types as mcp_types
from fastmcp.client.client import CallToolResult

from src.core.logger import get_logger
from src.mcp.client import MCPClient

logger = get_logger(__name__)

RESERVED_NAMES = frozenset(
    {
        "final_answer",
        "mcp_list_resources",
        "mcp_read_resource",
        "mcp_list_prompts",
        "mcp_get_prompt",
    }
)
"""Names already used in the sandbox: final_answer and the MCP helpers."""

PREFIX = "mcp_"
"""Added in front of a name that is not usable as is."""


def _clean_name(mcp_name: str) -> str:
    """Turn the name of an MCP tool into a valid Python name.

    For example, "get-weather" becomes "get_weather", "2fa" becomes "mcp_2fa"
    and "print" becomes "mcp_print".
    """
    name = re.sub(r"[^A-Za-z0-9_]", "_", mcp_name)
    if (
        not name
        or name[0].isdigit()
        or keyword.iskeyword(name)
        or hasattr(builtins, name)
        or name in RESERVED_NAMES
    ):
        name = PREFIX + name
    return name


def python_tool_names(mcp_names: Iterable[str]) -> Dict[str, str]:
    """Give a unique Python name to each MCP tool.

    The valid names are kept. The others are cleaned, and get a suffix such as
    _2 if two of them become the same.

    Args:
        mcp_names: Names of the tools on the MCP server.

    Returns:
        A dict {python_name: mcp_name}.
    """
    # Unchanged names first (False < True), then alphabetical order.
    ordered = sorted(
        set(mcp_names), key=lambda name: (_clean_name(name) != name, name)
    )
    mapping: Dict[str, str] = {}
    for mcp_name in ordered:
        base = _clean_name(mcp_name)
        python_name = base
        suffix = 2
        while python_name in mapping:
            python_name = f"{base}_{suffix}"
            suffix += 1
        if python_name != mcp_name:
            logger.warning(
                "MCP tool %r is available in the sandbox as %r",
                mcp_name,
                python_name,
            )
        mapping[python_name] = mcp_name
    return mapping


def _is_json_serializable(value: Any) -> bool:
    """Tell whether a value can be sent as JSON."""
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _text_of(result: CallToolResult) -> str:
    """Join the text parts of a tool result."""
    return "\n".join(
        block.text
        for block in result.content
        if isinstance(block, mcp_types.TextContent)
    )


def _to_json_value(mcp_name: str, result: CallToolResult) -> Any:
    """Convert a tool result into a value that can be sent as JSON.

    Args:
        mcp_name: Name of the tool.
        result: Answer of the MCP server.

    Returns:
        The value for the sandbox.

    Raises:
        RuntimeError: If the tool reported an error.
    """
    if result.is_error:
        raise RuntimeError(_text_of(result) or f"tool {mcp_name!r} failed")
    if result.data is not None and _is_json_serializable(result.data):
        return result.data
    return _text_of(result)


def _make_tool_function(
    client: MCPClient, python_name: str, tool: mcp_types.Tool
) -> Callable[..., Any]:
    """Build the Python function that calls one MCP tool."""
    mcp_name = tool.name
    param_names = list(tool.input_schema.get("properties", {}))

    def tool_function(*args: Any, **kwargs: Any) -> Any:
        if len(args) > len(param_names):
            raise TypeError(
                f"{python_name}() takes {len(param_names)} arguments "
                f"({', '.join(param_names)}) but {len(args)} were given"
            )
        arguments = dict(zip(param_names, args))
        for key, value in kwargs.items():
            if key in arguments:
                raise TypeError(
                    f"{python_name}() got multiple values for argument {key!r}"
                )
            arguments[key] = value
        return _to_json_value(mcp_name, client.call_tool(mcp_name, arguments))

    tool_function.__name__ = python_name
    tool_function.__doc__ = tool.description or f"MCP tool {mcp_name!r}."
    return tool_function


def _make_mcp_helpers(client: MCPClient) -> Dict[str, Callable[..., Any]]:
    """Build the four functions that read the MCP resources and prompts.

    Their names are in RESERVED_NAMES, so no MCP tool can take them.
    """

    def mcp_list_resources() -> List[Dict[str, Any]]:
        """List the resources of the server: [{uri, name, description}]."""
        return [
            {
                "uri": str(res.uri),
                "name": res.name,
                "description": res.description,
            }
            for res in client.list_resources()
        ]

    def mcp_read_resource(uri: str) -> str:
        """Return the text of a resource."""
        return "\n".join(
            part.text
            for part in client.read_resource(uri)
            if isinstance(part, mcp_types.TextResourceContents)
        )

    def mcp_list_prompts() -> List[Dict[str, Any]]:
        """List the prompts of the server: [{name, description, arguments}]."""
        return [
            {
                "name": prompt.name,
                "description": prompt.description,
                "arguments": [arg.name for arg in prompt.arguments or []],
            }
            for prompt in client.list_prompts()
        ]

    def mcp_get_prompt(name: str, **arguments: Any) -> str:
        """Return the text of a prompt, filled with its arguments."""
        result = client.get_prompt(name, arguments)
        return "\n".join(
            message.content.text
            for message in result.messages
            if isinstance(message.content, mcp_types.TextContent)
        )

    return {
        "mcp_list_resources": mcp_list_resources,
        "mcp_read_resource": mcp_read_resource,
        "mcp_list_prompts": mcp_list_prompts,
        "mcp_get_prompt": mcp_get_prompt,
    }


def build_tools_namespace(client: MCPClient) -> Dict[str, Callable[..., Any]]:
    """Build the functions that the LLM code can call in the sandbox.

    There is one function per MCP tool, and four mcp_* functions for the
    resources and the prompts.

    Args:
        client: A connected MCPClient.

    Returns:
        A dict {python_name: function}. Each result can be sent as JSON.
    """
    tools = {tool.name: tool for tool in client.list_tools()}
    namespace = {
        python_name: _make_tool_function(client, python_name, tools[mcp_name])
        for python_name, mcp_name in python_tool_names(tools).items()
    }
    namespace.update(_make_mcp_helpers(client))
    return namespace
