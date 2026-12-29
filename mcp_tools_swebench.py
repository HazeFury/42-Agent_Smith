"""MCP server exposing the SWE-bench tools.

Usage (from the repository root):
    python mcp_tools_swebench.py                  # stdio (default)
    python mcp_tools_swebench.py --transport http # http://127.0.0.1:8000/mcp

In stdio mode stdout carries the MCP protocol: never print() here, log with
src.core.logger (stderr) instead.
"""

import argparse
import os
from pathlib import Path

from fastmcp import FastMCP

from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools import file_tools
from src.tools.swebench_tools import search_tools
from src.tools.swebench_tools import execution_tools
from src.core.exceptions import ToolError
from src.core.logger import get_logger

logger = get_logger(__name__)

mcp = FastMCP("agent-smith-swebench")

# abspath: the tools compare paths as text and return them as they are,
# so the root must be absolute and written in one single way.
_testbed = os.path.abspath(os.environ.get("TESTBED_PATH", "/testbed"))
_container = os.environ.get("AGENT_SMITH_CONTAINER")
# File (on the host) holding the task eval_script, read by run_tests().
_eval_script_file = os.environ.get("AGENT_SMITH_EVAL_SCRIPT")

runner: DockerManager | LocalRunner = (
    DockerManager.use_existing_container(_container)
    if _container
    else LocalRunner(_testbed))


@mcp.tool
def read_file(filepath: str, start_line: int = 1, end_line: int = 200) -> str:
    """Read lines of a file, each prefixed with its line number.

    The range is inclusive and at most 200 lines wide. Returns
    "<number>: <content>" per line; fewer lines if the file is shorter.
    """
    return file_tools.read_file(
        runner=runner,
        testbed_path=_testbed,
        llm_filepath=filepath,
        start_line=start_line,
        end_line=end_line
    )


@mcp.tool
def edit_file(filepath: str, old_str: str, new_str: str) -> str:
    """Replace an exact string in a file with a new string.

    old_str must appear exactly once, spaces included: absent or
    ambiguous is refused with a message. An empty new_str deletes it.
    A Python file is syntax-checked after the edit.
    """
    return file_tools.edit_file(
        runner=runner,
        testbed_path=_testbed,
        filepath=filepath,
        old_str=old_str,
        new_str=new_str
    )


@mcp.tool
def list_files(directory: str = "/testbed", pattern: str = "*") -> str:
    """List the files of a directory, recursively, sorted.

    pattern is a shell pattern on the file name, such as "*.py".
    Returns one /testbed path per line, or a sentence if nothing matches.
    """
    return file_tools.list_files(
        runner=runner,
        testbed_path=_testbed,
        llm_directory=directory,
        pattern=pattern
    )


@mcp.tool
def search_code(pattern: str, file_pattern: str = "*") -> str:
    """Search the repository for lines matching a pattern (regex).

    file_pattern narrows the search: "*.py", a file or directory path,
    or "src/*.py". Returns "/path/file.py:<line> <content>" per match,
    or a sentence if none.
    """
    return search_tools.search_code(
        runner=runner,
        testbed_path=_testbed,
        pattern=pattern,
        file_pattern=file_pattern
    )


@mcp.tool
def search_function_or_class_definition_in_code(name: str) -> str:
    """Find where a Python function or class is defined.

    Exact name only, methods included. Returns
    "/path/file.py:<line> <content>" per definition, or a sentence if
    none.
    """
    return search_tools.search_function_or_class_definition_in_code(
        runner=runner,
        testbed_path=_testbed,
        name=name
    )


@mcp.tool
def find_references(name: str, filepath: str, line: int) -> str:
    """Find where a Python function or class is used.

    filepath and line point at the definition, which is left out.
    Returns "/path/file.py:<line> <content>" per use, or a sentence if
    none.
    """
    return search_tools.find_references(
        runner=runner,
        testbed_path=_testbed,
        name=name,
        filepath=filepath,
        line=line
    )


@mcp.tool
def run_tests() -> str:
    """Run the evaluation script of the task and report the tests.

    Slow (minutes): use it to check a finished fix, not at every step.
    Returns the test output, cut from its end if long.
    """
    if not _eval_script_file:
        raise ToolError("No eval_script configured for this task.")
    eval_script = Path(_eval_script_file).read_text(encoding="utf-8")
    return execution_tools.run_tests(
        runner=runner,
        eval_script=eval_script
    )


@mcp.tool
def get_patch() -> str:
    """Return the diff of every change made in the repository.

    This is what gets graded: call it last. Empty if nothing changed.
    """
    return execution_tools.get_patch(runner=runner)


@mcp.tool
def run_command(command: str, workdir: str = "/testbed") -> str:
    """Run a shell command in the repository.

    Returns exit_code, stdout and stderr. A failing command is an
    answer, not an error. Destructive commands are refused.
    """
    return execution_tools.run_command(
        runner=runner,
        testbed_path=_testbed,
        command=command,
        workdir=workdir
    )


@mcp.resource("swebench://guidelines")
def guidelines() -> str:
    """Short best practices for fixing a SWE-bench task."""
    return (
        "SWE-bench guidelines:\n"
        "- The repository is in /testbed. Work only inside it.\n"
        "- Method: locate (search_code, "
        "search_function_or_class_definition_in_code), read (read_file), "
        "understand, edit (edit_file), test, deliver.\n"
        "- Read the code around a suspect line before editing it.\n"
        "- Do not modify the tests: run_tests restores them anyway.\n"
        "- run_tests is slow: use it once the fix looks complete. "
        "run_command can run one targeted test quickly.\n"
        "- You have at most 30 iterations: do not waste them.\n"
        "- Submit with final_answer(get_patch()) once the tests pass."
    )


@mcp.prompt
def solve_swebench_task(problem_statement: str, hints_text: str = "") -> str:
    """Instructions to fix one SWE-bench task."""
    hints = f"Hints:\n{hints_text}\n\n" if hints_text else ""
    return (
        "Fix the following issue in the repository located in /testbed.\n\n"
        f"Issue:\n{problem_statement}\n\n"
        f"{hints}"
        "Explore the code with the tools, edit the faulty code, check "
        "your fix with run_tests(), then call final_answer(get_patch())."
    )


def main() -> None:
    """Parse the command line and start the server."""
    parser = argparse.ArgumentParser(description="SWE-bench MCP server")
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
