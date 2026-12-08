"""MCP client side: description of the server to connect to.

MCPServerSpec says HOW to reach an MCP server: either a stdio command that
starts it, or the URL of a streamable HTTP server.
"""

import shlex
from typing import Dict, List, Optional
from urllib.parse import urlparse

from pydantic import BaseModel, Field, model_validator


class MCPServerSpec(BaseModel):
    """An MCP server reached EITHER by a stdio command OR by an HTTP URL."""

    command: Optional[str] = Field(
        default=None, description="Executable for stdio, e.g. 'python'"
    )
    args: List[str] = Field(
        default_factory=list, description="Arguments of the stdio command"
    )
    cwd: Optional[str] = Field(
        default=None, description="Working directory of the stdio server"
    )
    env: Optional[Dict[str, str]] = Field(
        default=None, description="Extra environment of the stdio server"
    )
    url: Optional[str] = Field(
        default=None, description="Streamable HTTP endpoint (http/https)"
    )

    @model_validator(mode="after")
    def _check_one_transport(self) -> "MCPServerSpec":
        """Require exactly one of command / url, and a usable value."""
        if (self.command is None) == (self.url is None):
            raise ValueError("give exactly one of 'command' or 'url'")
        if self.command is not None and not self.command.strip():
            raise ValueError("'command' must not be empty")
        if self.url is not None:
            parsed = urlparse(self.url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"invalid http(s) URL: {self.url!r}")
            if self.args or self.cwd or self.env:
                raise ValueError("args/cwd/env are only for stdio servers")
        return self

    @classmethod
    def from_stdio_command(
        cls,
        cmd: str,
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> "MCPServerSpec":
        """Build a stdio spec from a shell-like command line.

        Example: "python mcp_tools_mbpp.py --transport stdio" gives
        command="python", args=["mcp_tools_mbpp.py", "--transport", "stdio"].
        """
        parts = shlex.split(cmd)
        command = parts[0] if parts else ""
        return cls(command=command, args=parts[1:], cwd=cwd, env=env)

    @classmethod
    def from_url(cls, url: str) -> "MCPServerSpec":
        """Build an HTTP spec, e.g. "http://127.0.0.1:8000/mcp"."""
        return cls(url=url)
