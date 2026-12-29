"""Synchronous MCP client used by the sandbox.

fastmcp.Client is asynchronous, but the rest of the agent is not. So MCPClient
keeps one event loop in a background thread, and sends each request to it.

asyncio.run() cannot be used for each call: it closes its event loop at the
end, and the connection to the server would be lost.
"""

import asyncio
import concurrent.futures
import threading
import time
from typing import (
    Any,
    Callable,
    Coroutine,
    Dict,
    List,
    Optional,
    TypeVar,
    Union,
)

import mcp.types as mcp_types
from fastmcp import Client
from fastmcp.client.client import CallToolResult
from fastmcp.client.transports import (
    ClientTransport,
    StdioTransport,
    StreamableHttpTransport,
)

from src.core.exceptions import MCPCommunicationError
from src.core.logger import get_logger
from src.models.models_private import MCPServerSpec

logger = get_logger(__name__)

CLOSE_TIMEOUT_SECONDS = 5.0
"""Time given to the MCP thread to close the connection."""

T = TypeVar("T")


class MCPClient:
    """Synchronous version of fastmcp.Client.

    Example:
        with MCPClient(spec, request_timeout_seconds=30) as client:
            result = client.call_tool("run_tests", arguments)
    """

    def __init__(
        self, spec: MCPServerSpec, request_timeout_seconds: float
    ) -> None:
        """Store the settings. The connection starts with connect().

        Args:
            spec: How to reach the server: with a command or with a URL.
            request_timeout_seconds: Maximum duration of one request. The limit
                of the whole task is ``task_deadline``.
        """
        self.spec = spec
        #: Duration limit of ONE operation (connection or request).
        self.request_timeout_seconds = request_timeout_seconds
        #: Optional instant (time.monotonic()) ending the WHOLE task: after
        #: it no request may still be waiting. Unlike
        #: request_timeout_seconds, it is an absolute instant, shared by all
        #: the requests of the task, so a request never outlasts the task.
        self.task_deadline: float | None = None
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client: Optional[Client[Any]] = None
        self._stop: Optional[asyncio.Event] = None
        self._ready = threading.Event()
        self._error: Optional[BaseException] = None

    def _make_transport(self) -> ClientTransport:
        """Build the fastmcp transport of this server."""
        if self.spec.url is not None:
            return StreamableHttpTransport(self.spec.url)
        assert self.spec.command is not None
        # keep_alive=False: the server subprocess stops with the connection.
        return StdioTransport(
            command=self.spec.command,
            args=self.spec.args,
            env=self.spec.env,
            cwd=self.spec.cwd,
            keep_alive=False,
        )

    async def _session(self) -> None:
        """Keep the connection open until close() is called.

        The connection must be opened and closed in the same async task.
        """
        self._stop = asyncio.Event()
        try:
            async with Client(self._make_transport()) as client:
                self._client = client
                self._ready.set()
                await self._stop.wait()
        except Exception as exc:
            self._error = exc
        finally:
            self._client = None
            self._ready.set()

    def _run_loop(self) -> None:
        """Run the MCP thread until the connection ends."""
        assert self._loop is not None
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._session())
        finally:
            self._loop.close()

    def connect(self) -> None:
        """Start the MCP thread and wait for the connection.

        Raises:
            MCPCommunicationError: If the connection fails or takes too long.
        """
        if self._client is not None:
            return
        self._ready = threading.Event()
        self._error = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop, name="mcp-client", daemon=True
        )
        self._thread.start()

        if not self._ready.wait(self.request_timeout_seconds):
            self.close()
            raise MCPCommunicationError(
                f"MCP server not ready after {self.request_timeout_seconds}s"
            )
        if self._client is None:
            cause = self._error
            self.close()
            raise MCPCommunicationError(
                f"cannot connect to MCP server: {type(cause).__name__}: "
                f"{cause}"
            )
        logger.info("Connected to MCP server %s", self._describe())

    def _describe(self) -> str:
        """Return the address of the server, for the logs."""
        if self.spec.url is not None:
            return self.spec.url
        return " ".join([self.spec.command or ""] + self.spec.args)

    def _call(
        self, request: Callable[[Client[Any]], Coroutine[Any, Any, T]]
    ) -> T:
        """Run a request in the MCP thread and wait for its result.

        Args:
            request: Function that takes the fastmcp client and returns a
                coroutine, such as ``lambda client: client.list_tools()``.

        Returns:
            The result of the request.

        Raises:
            MCPCommunicationError: If the client is not connected, or if the
                request fails or takes too long.
        """
        if self._client is None or self._loop is None:
            raise MCPCommunicationError("MCP client is not connected")
        future = asyncio.run_coroutine_threadsafe(
            request(self._client), self._loop
        )
        # The request gets its own limit, shortened if the task ends sooner.
        effective_timeout_seconds = self.request_timeout_seconds
        if self.task_deadline is not None:
            effective_timeout_seconds = max(
                0.0,
                min(
                    effective_timeout_seconds,
                    self.task_deadline - time.monotonic(),
                ),
            )
        try:
            return future.result(timeout=effective_timeout_seconds)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise MCPCommunicationError(
                f"MCP request timed out after {effective_timeout_seconds:.1f}s"
            ) from None
        except Exception as exc:
            raise MCPCommunicationError(
                f"MCP request failed: {type(exc).__name__}: {exc}"
            ) from exc

    def list_tools(self) -> List[mcp_types.Tool]:
        """List the tools of the server."""
        return self._call(lambda client: client.list_tools())

    def call_tool(
        self, name: str, arguments: Dict[str, Any]
    ) -> CallToolResult:
        """Call a tool. If the tool fails, the result has is_error=True."""
        return self._call(
            lambda client: client.call_tool(
                name, arguments, raise_on_error=False
            )
        )

    def list_resources(self) -> List[mcp_types.Resource]:
        """List the resources of the server."""
        return self._call(lambda client: client.list_resources())

    def read_resource(
        self, uri: str
    ) -> List[
        Union[mcp_types.TextResourceContents, mcp_types.BlobResourceContents]
    ]:
        """Read a resource from its URI."""
        return self._call(lambda client: client.read_resource(uri))

    def list_prompts(self) -> List[mcp_types.Prompt]:
        """List the prompts of the server."""
        return self._call(lambda client: client.list_prompts())

    def get_prompt(
        self, name: str, arguments: Optional[Dict[str, Any]] = None
    ) -> mcp_types.GetPromptResult:
        """Return a prompt filled with its arguments."""
        return self._call(lambda client: client.get_prompt(name, arguments))

    def close(self) -> None:
        """Close the connection and stop the MCP thread. Never raises."""
        thread, loop, stop = self._thread, self._loop, self._stop
        self._thread = None
        self._client = None  # no new request on a closing connection
        if thread is None:
            return
        try:
            if loop is not None and stop is not None:
                loop.call_soon_threadsafe(stop.set)
        except RuntimeError:
            pass  # the loop already ended (failed connection)
        thread.join(timeout=CLOSE_TIMEOUT_SECONDS)
        if thread.is_alive():
            logger.warning(
                "MCP thread did not stop within %ss", CLOSE_TIMEOUT_SECONDS
            )
        else:
            logger.info("Disconnected from MCP server %s", self._describe())

    def __enter__(self) -> "MCPClient":
        """Connect at the start of a ``with`` block."""
        self.connect()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        """Close the connection at the end of a ``with`` block."""
        self.close()
