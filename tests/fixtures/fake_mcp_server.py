"""Fake MCP server for tests: tools the agent has never heard of.

Usage:
    python tests/fixtures/fake_mcp_server.py                  # stdio
    python tests/fixtures/fake_mcp_server.py --transport http --port 8001

Self-contained on purpose (no import from src/), so it can be started from
any directory. Never print() here: in stdio mode stdout is the protocol.
"""

import argparse
import asyncio
import os
from typing import Dict, Union

from fastmcp import FastMCP

mcp = FastMCP("fake-test-server")


@mcp.tool
def zorglub_multiply(a: int, b: int) -> int:
    """Multiply two integers."""
    return a * b


@mcp.tool(name="weird-name")
def weird_name(text: str) -> Dict[str, Union[str, int]]:
    """Tool whose MCP name is not a Python identifier; returns a dict."""
    return {"text": text, "length": len(text)}


@mcp.tool
async def slow_tool(seconds: float) -> str:
    """Sleep for ``seconds`` seconds, then answer."""
    await asyncio.sleep(seconds)
    return f"slept {seconds}s"


@mcp.tool
def read_env(name: str) -> str:
    """Give the value of an environment variable of the server process."""
    return os.environ.get(name, "<unset>")


@mcp.tool
def failing_tool() -> str:
    """Always fail."""
    raise ValueError("failing_tool always fails")


@mcp.resource("fake://info")
def info() -> str:
    """Static information about the fake server."""
    return "fake server for tests"


@mcp.prompt
def fake_prompt(topic: str) -> str:
    """A tiny prompt with one argument."""
    return f"Talk about {topic}."


def main() -> None:
    """Parse the command line and start the server."""
    parser = argparse.ArgumentParser(description="Fake MCP server")
    parser.add_argument(
        "--transport", choices=["stdio", "http"], default="stdio"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run("stdio", show_banner=False)
    else:
        mcp.run("http", show_banner=False, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
