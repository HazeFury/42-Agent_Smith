"""MCP server exposing the MBPP evaluation tool (run_tests).

Usage (from the repository root):
    python mcp_tools_mbpp.py                      # stdio (default)
    python mcp_tools_mbpp.py --transport http     # http://127.0.0.1:8000/mcp

In stdio mode stdout carries the MCP protocol: never print() here, log with
src.core.logger (stderr) instead.
"""

import argparse
from typing import List

from fastmcp import FastMCP

from src.core.logger import get_logger
from src.tools import mbpp_tools

logger = get_logger(__name__)

mcp = FastMCP("agent-smith-mbpp")


@mcp.tool
def run_tests(code: str, test_list: List[str]) -> str:
    """Run Python code, then each assertion of test_list against it.

    Returns a JSON string {"success": bool, "output": str}: success is true
    only if every assertion passes; output has one line per test (PASS, or
    FAIL with the value obtained / the error).

    For instance, run_tests("def add(a, b):\\n    return a + b",
    ["assert add(1, 2) == 3"]) returns
    '{"success": true, "output": "1/1 tests passed.\\nPASS: ..."}'.
    """
    return mbpp_tools.run_tests(code, test_list)


@mcp.resource("mbpp://guidelines")
def guidelines() -> str:
    """Short best practices for solving an MBPP task."""
    return (
        "MBPP guidelines:\n"
        "- Keep the exact function name and signature you were given.\n"
        "- Put the whole solution (imports included) in one string.\n"
        "- Check it with run_tests(solution, tests) before final_answer.\n"
        "- If a test fails, read the output, fix the code, test again.\n"
        "- Submit with final_answer(solution) only when all tests pass."
    )


@mcp.prompt
def solve_mbpp_task(task_definition: str, function_definition: str) -> str:
    """Instructions to solve one MBPP task."""
    return (
        f"Task: {task_definition}\n"
        f"Write this function: {function_definition}\n"
        "Store the full code in a string named solution, check it with "
        "run_tests(solution, tests), then call final_answer(solution) "
        "once every test passes."
    )


def main() -> None:
    """Parse the command line and start the server."""
    parser = argparse.ArgumentParser(description="MBPP MCP server")
    parser.add_argument(
        "--transport", choices=["stdio", "http"], default="stdio"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if args.transport == "stdio":
        logger.info("Starting %s on stdio", mcp.name)
        mcp.run("stdio", show_banner=False)
    else:
        logger.info(
            "Starting %s on http://%s:%d/mcp", mcp.name, args.host, args.port
        )
        mcp.run("http", show_banner=False, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
