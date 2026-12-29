"""Command-line entry point of the sandbox ('uv run sandbox').

Usage:
    uv run sandbox [config.json]
    uv run sandbox --mcp-stdio "python mcp_tools_mbpp.py" [config.json]
    uv run sandbox --mcp-server http://127.0.0.1:8000/mcp [config.json]

Without a task argument this is a REPL: each entry runs in the sandbox
namespace, under the same limits as the agent, with final_answer and the
MCP functions available. Like the Python REPL, the banner, the manual and
the prompts go to stderr; stdout only carries the results (output of the
code, repr of an expression, errors, submitted final answer).
"""

import argparse
import ast
import codeop
import json
import os
import signal
import sys
import traceback
from pathlib import Path
from typing import List, Optional

from pydantic import ValidationError

from src.core.exceptions import MCPCommunicationError
from src.core.shutdown import install_signal_handlers
from src.models.models_private import MCPServerSpec
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner

PS1 = ">>> "
PS2 = "... "
EXIT_COMMANDS = frozenset({"exit", "exit()"})
EXIT_CODE_INTERRUPTED = 130

# Read by the SWE-bench MCP server when it starts. The MCP client gives a
# stdio server only a few safe variables (PATH, HOME...), not the
# environment of the shell, so a variable exported before `uv run sandbox`
# would never reach it. Only these names are copied: an API key of the
# shell must not leak to a server that does not need it.
FORWARDED_ENV_VARS = (
    "TESTBED_PATH",
    "AGENT_SMITH_CONTAINER",
    "AGENT_SMITH_EVAL_SCRIPT",
)

# Wraps the last expression of an entry: prints its repr unless it is
# None, like the Python REPL. A lambda keeps it a single expression, so it
# can replace the original in place (after a ';', across several lines)
# without shifting the line numbers of a traceback.
_DISPLAY_OPEN = (
    "(lambda _repl_value: None if _repl_value is None "
    "else print(repr(_repl_value)))("
)
_DISPLAY_CLOSE = ")"


class CLIError(Exception):
    """Invalid user input, reported on stderr without a traceback."""


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser of the sandbox CLI.

    Returns:
        The configured parser.
    """
    parser = argparse.ArgumentParser(
        prog="sandbox",
        description="Interactive Agent Smith sandbox.",
    )
    parser.add_argument(
        "config",
        nargs="?",
        default=None,
        help="JSON file describing a SandboxConfig "
        "(default: built-in SandboxConfig values)",
    )
    mcp = parser.add_mutually_exclusive_group()
    mcp.add_argument(
        "--mcp-stdio",
        metavar="COMMAND",
        default=None,
        help='MCP server started over stdio, e.g. "python mcp_tools_mbpp.py"',
    )
    mcp.add_argument(
        "--mcp-server",
        metavar="URL",
        default=None,
        help="MCP server reached over streamable HTTP, "
        "e.g. http://127.0.0.1:8000/mcp",
    )
    return parser


def _format_validation_error(error: ValidationError) -> str:
    """Turn a pydantic error into one readable line per problem.

    Args:
        error: The validation error to format.

    Returns:
        The problems, one per line, each prefixed with its field path.
    """
    lines = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"]) or "<root>"
        lines.append(f"  - {location}: {item['msg']}")
    return "\n".join(lines)


def load_config(path: Optional[str]) -> SandboxConfig:
    """Load and validate a SandboxConfig from a JSON file.

    Unknown keys are rejected so that a typo does not silently fall back
    to a default value.

    Args:
        path: Path of the JSON file, or None for the default config.

    Returns:
        The validated configuration.

    Raises:
        CLIError: If the file cannot be read or is not a valid config.
    """
    if path is None:
        return SandboxConfig()
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise CLIError(
            f"cannot read config file {path!r}: {exc.strerror or exc}"
        ) from exc
    try:
        config = SandboxConfig.model_validate_json(text)
    except ValidationError as exc:
        raise CLIError(
            f"invalid config file {path!r}:\n{_format_validation_error(exc)}"
        ) from exc
    # model_validate_json succeeded, so the top level is a JSON object.
    unknown = sorted(set(json.loads(text)) - set(SandboxConfig.model_fields))
    if unknown:
        raise CLIError(
            f"invalid config file {path!r}: unknown key(s) "
            f"{', '.join(unknown)} (expected: "
            f"{', '.join(SandboxConfig.model_fields)})"
        )
    return config


def forwarded_environment() -> Optional[dict[str, str]]:
    """Copy the variables the MCP server reads from the shell.

    Returns:
        The variables of FORWARDED_ENV_VARS that are set, or None when
        none is, which leaves the default environment of the server.
    """
    forwarded = {
        name: os.environ[name]
        for name in FORWARDED_ENV_VARS
        if name in os.environ
    }
    return forwarded or None


def build_mcp_spec(
    stdio_command: Optional[str], server_url: Optional[str]
) -> Optional[MCPServerSpec]:
    """Build the MCP server spec from the command-line options.

    Args:
        stdio_command: Value of --mcp-stdio, if given.
        server_url: Value of --mcp-server, if given.

    Returns:
        The spec, or None when no MCP server was requested.

    Raises:
        CLIError: If the command or the URL is not usable.
    """
    try:
        if stdio_command is not None:
            return MCPServerSpec.from_stdio_command(
                stdio_command, env=forwarded_environment()
            )
        if server_url is not None:
            return MCPServerSpec.from_url(server_url)
    except ValidationError as exc:
        option = "--mcp-stdio" if stdio_command is not None else "--mcp-server"
        raise CLIError(
            f"invalid {option} value:\n{_format_validation_error(exc)}"
        ) from exc
    except ValueError as exc:
        # shlex.split: unbalanced quotes in the stdio command.
        raise CLIError(f"invalid --mcp-stdio command: {exc}") from exc
    return None


def _describe_mcp(spec: Optional[MCPServerSpec]) -> str:
    """Describe an MCP spec in one line, for the user."""
    if spec is None:
        return "none"
    if spec.url is not None:
        return f"streamable HTTP {spec.url}"
    return f"stdio command={spec.command!r} args={spec.args!r}"


def _char_offset(source: str, lineno: int, byte_col: int) -> int:
    """Convert an AST position into an index in the source string.

    Args:
        source: The parsed source.
        lineno: 1-indexed line, as in ast nodes.
        byte_col: UTF-8 byte offset in that line, as in ast nodes.

    Returns:
        The matching character index in source.
    """
    lines = source.split("\n")
    start_of_line = sum(len(line) + 1 for line in lines[: lineno - 1])
    prefix = lines[lineno - 1].encode("utf-8")[:byte_col]
    return start_of_line + len(prefix.decode("utf-8"))


def add_expression_display(source: str) -> str:
    """Make the last statement print its value if it is an expression.

    Only the text of that expression is wrapped; everything else, comments
    included, is left as typed.

    Args:
        source: A complete REPL entry.

    Returns:
        The rewritten source, or source unchanged when it does not end
        with an expression (or does not parse).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    if not tree.body or not isinstance(tree.body[-1], ast.Expr):
        return source
    stmt = tree.body[-1]
    if stmt.end_lineno is None or stmt.end_col_offset is None:
        return source
    start = _char_offset(source, stmt.lineno, stmt.col_offset)
    end = _char_offset(source, stmt.end_lineno, stmt.end_col_offset)
    return (
        source[:start]
        + _DISPLAY_OPEN
        + source[start:end]
        + _DISPLAY_CLOSE
        + source[end:]
    )


def _read_line(prompt: str) -> str:
    """Read one line of user input, showing prompt.

    On a terminal input() gives line editing. Otherwise (piped input,
    tests) the prompt goes to stderr so that stdout only holds results.

    Args:
        prompt: The prompt to show.

    Returns:
        The line, without its newline.

    Raises:
        EOFError: At the end of the input.
        KeyboardInterrupt: On Ctrl+C.
    """
    if sys.stdin.isatty() and sys.stdout.isatty():
        return input(prompt)
    sys.stderr.write(prompt)
    sys.stderr.flush()
    line = sys.stdin.readline()
    if not line:
        raise EOFError
    return line.rstrip("\n")


def _print_syntax_error(error: BaseException) -> None:
    """Show a compile error of an entry, without any traceback."""
    text = "".join(traceback.format_exception_only(type(error), error))
    print(text, end="", flush=True)


def run_entry(runner: SandboxRunner, source: str) -> None:
    """Execute one complete entry and show its results on stdout.

    Order: what the code printed, then the error if any, then the value
    submitted to final_answer. What the code wrote to stderr goes to
    stderr.

    Args:
        runner: The sandbox to run the entry in.
        source: The entry, as typed.

    Raises:
        SystemExit: If the entry raised it. Nothing catches it here: the
            session ends with its exit code, as in the Python REPL.
        KeyboardInterrupt: On Ctrl+C.
    """
    try:
        result = runner.execute(add_expression_display(source))
    except KeyboardInterrupt as exc:
        # With a message, it was raised by the entry itself: the session
        # goes on. A real Ctrl+C has no message.
        if not exc.args:
            raise
        print(f"KeyboardInterrupt: {exc}", flush=True)
        return
    if result.stdout:
        sys.stdout.write(result.stdout)
        sys.stdout.flush()
    if result.stderr:
        sys.stderr.write(result.stderr)
        sys.stderr.flush()
    if result.error:
        print(result.error.rstrip("\n"), flush=True)
    if result.is_final_answer:
        print(f"final_answer: {result.final_answer_value}", flush=True)


def run_repl(runner: SandboxRunner) -> int:
    """Read, execute and show entries until exit or EOF.

    An entry continues over several lines while codeop says it is
    incomplete, as in the Python REPL (a block ends on an empty line).
    Ctrl+C while typing drops the current entry and keeps the session.

    Args:
        runner: The sandbox to run the entries in.

    Returns:
        The exit code: 0.
    """
    buffer: List[str] = []
    while True:
        try:
            line = _read_line(PS2 if buffer else PS1)
        except EOFError:
            print(file=sys.stderr)
            if buffer:
                _run_pending(runner, "\n".join(buffer))
            return 0
        except KeyboardInterrupt:
            print("\nKeyboardInterrupt", file=sys.stderr)
            buffer.clear()
            continue

        if not buffer:
            if line.strip() in EXIT_COMMANDS:
                return 0
            if not line.strip():
                continue
        buffer.append(line)
        source = "\n".join(buffer)
        try:
            code = codeop.compile_command(source, "<stdin>", "single")
        except (SyntaxError, OverflowError, ValueError) as exc:
            _print_syntax_error(exc)
            buffer.clear()
            continue
        if code is None:
            continue
        buffer.clear()
        run_entry(runner, source)


def _run_pending(runner: SandboxRunner, source: str) -> None:
    """Run an entry left open at EOF, if it is complete.

    Piped input often ends a block without the closing empty line.

    Args:
        runner: The sandbox to run the entry in.
        source: The pending lines.
    """
    try:
        compile(source + "\n", "<stdin>", "single")
    except (SyntaxError, OverflowError, ValueError) as exc:
        _print_syntax_error(exc)
        return
    run_entry(runner, source)


def _print_banner(
    runner: SandboxRunner, spec: Optional[MCPServerSpec]
) -> None:
    """Show the banner and the manual of the available functions."""
    version = sys.version.split()[0]
    print(
        f"Agent Smith sandbox (Python {version}), "
        f"MCP server: {_describe_mcp(spec)}\n"
        "Type 'exit' or press Ctrl+D to quit.\n",
        file=sys.stderr,
    )
    print(runner.manual, file=sys.stderr)
    print(file=sys.stderr, flush=True)


def main(argv: Optional[List[str]] = None) -> int:
    """Run the sandbox CLI.

    Only SIGTERM is turned into a clean shutdown: SIGINT must stay a
    KeyboardInterrupt so that Ctrl+C can drop the line being typed.

    Args:
        argv: Arguments without the program name (default: sys.argv[1:]).

    Returns:
        The process exit code: 0 on a normal exit, 1 on invalid input or
        when the sandbox or the MCP server cannot be started, 130 on
        Ctrl+C during an execution. argparse itself exits with 2 on a
        usage error.
    """
    install_signal_handlers((signal.SIGTERM,))
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        mcp_spec = build_mcp_spec(args.mcp_stdio, args.mcp_server)
    except CLIError as exc:
        print(f"sandbox: error: {exc}", file=sys.stderr)
        return 1

    try:
        runner = SandboxRunner(config, mcp_spec=mcp_spec)
    except MCPCommunicationError as exc:
        print(
            f"sandbox: error: {exc.message} ({_describe_mcp(mcp_spec)})",
            file=sys.stderr,
        )
        return 1
    except (OSError, RuntimeError) as exc:
        print(
            f"sandbox: error: cannot start the sandbox: {exc}", file=sys.stderr
        )
        return 1

    with runner:
        _print_banner(runner, mcp_spec)
        try:
            return run_repl(runner)
        except KeyboardInterrupt:
            # Ctrl+C during an execution: the worker is in the middle of
            # a request, so the session cannot go on safely.
            print("\nKeyboardInterrupt: sandbox stopped", file=sys.stderr)
            return EXIT_CODE_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
