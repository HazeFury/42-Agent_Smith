"""Tests for the MBPP MCP server, through FastMCP's in-memory transport."""

import asyncio
import json

from fastmcp import Client
from mcp.types import TextContent, TextResourceContents

from mcp_tools_mbpp import mcp


def test_run_tests_is_listed_with_its_parameters() -> None:
    """The tool is discovered with code and test_list as parameters."""

    async def scenario() -> None:
        async with Client(mcp) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            assert "run_tests" in tools
            schema = tools["run_tests"].input_schema
            assert set(schema["properties"]) == {"code", "test_list"}
            assert set(schema["required"]) == {"code", "test_list"}

    asyncio.run(scenario())


def test_run_tests_call_returns_valid_json() -> None:
    """Calling the tool returns the JSON string {success, output}."""

    async def scenario() -> None:
        async with Client(mcp) as client:
            result = await client.call_tool(
                "run_tests",
                {
                    "code": "def add(a, b):\n    return a + b",
                    "test_list": ["assert add(1, 2) == 3"],
                },
            )
            data = json.loads(result.data)
            assert set(data) == {"success", "output"}
            assert data["success"] is True

    asyncio.run(scenario())


def test_guidelines_resource_is_listed_and_readable() -> None:
    """The guidelines resource is listed and returns text."""

    async def scenario() -> None:
        async with Client(mcp) as client:
            uris = [str(res.uri) for res in await client.list_resources()]
            assert "mbpp://guidelines" in uris
            contents = await client.read_resource("mbpp://guidelines")
            assert isinstance(contents[0], TextResourceContents)
            assert "run_tests" in contents[0].text

    asyncio.run(scenario())


def test_solve_prompt_is_listed_and_renders_arguments() -> None:
    """The prompt is listed and inserts its arguments in the message."""

    async def scenario() -> None:
        async with Client(mcp) as client:
            names = [prompt.name for prompt in await client.list_prompts()]
            assert "solve_mbpp_task" in names
            result = await client.get_prompt(
                "solve_mbpp_task",
                {
                    "task_definition": "Add two numbers.",
                    "function_definition": "def add(a, b):",
                },
            )
            content = result.messages[0].content
            assert isinstance(content, TextContent)
            assert "Add two numbers." in content.text
            assert "def add(a, b):" in content.text

    asyncio.run(scenario())
