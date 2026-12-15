"""Command-line entry point of the sandbox ('uv run sandbox').

Usage:
    uv run sandbox [config.json]
    uv run sandbox --mcp-stdio "python mcp_tools_mbpp.py" [config.json]
    uv run sandbox --mcp-server http://127.0.0.1:8000/mcp [config.json]

For now main() only validates its inputs and reports what it understood
on stderr; the interactive REPL comes in a later step. stdout is left
untouched so that it stays clean.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from pydantic import ValidationError

from src.models.models_private import MCPServerSpec
from src.models.models_public import SandboxConfig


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
            f"invalid config file {path!r}:\n"
            f"{_format_validation_error(exc)}"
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
            return MCPServerSpec.from_stdio_command(stdio_command)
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


def main(argv: Optional[List[str]] = None) -> int:
    """Run the sandbox CLI.

    Args:
        argv: Arguments without the program name (default: sys.argv[1:]).

    Returns:
        The process exit code: 0 on success, 1 on invalid input.
        argparse itself exits with 2 on a usage error.
    """
    args = build_parser().parse_args(argv)
    try:
        config = load_config(args.config)
        mcp_spec = build_mcp_spec(args.mcp_stdio, args.mcp_server)
    except CLIError as exc:
        print(f"sandbox: error: {exc}", file=sys.stderr)
        return 1

    source = args.config if args.config is not None else "<defaults>"
    print(f"sandbox: config ({source}):", file=sys.stderr)
    print(config.model_dump_json(indent=2), file=sys.stderr)
    print(f"sandbox: MCP server: {_describe_mcp(mcp_spec)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
