"""Core execution engine for the sandboxed execution environment.

Provides SandboxRunner, which manages a persistent spawned worker process
communicating exclusively via UTF-8 JSON over an IPC pipe (no pickle).
The persistent worker preserves namespace variables across multiple execution
cycles (for both the agent loop and the interactive REPL), isolates the worker
in its own process group with a wiped environment, and relays tool calls back
to the parent process without counting tool execution time against the sandbox
timeout.
"""

from __future__ import annotations

import contextlib
import io
import json
import multiprocessing
import multiprocessing.connection
import multiprocessing.process
import os
import signal
import time
import traceback
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from src.core.exceptions import ExecutionTimeoutSignal, FinalAnswerSignal
from src.core.logger import get_logger
from src.models.models_private import ExecutionResult, MCPServerSpec
from src.models.models_public import SandboxConfig
from src.sandbox.guards import build_safe_builtins, harden_worker
from src.sandbox.static_check import check_code

if TYPE_CHECKING:
    import mcp.types as mcp_types

    from src.mcp.client import MCPClient

logger = get_logger(__name__)

MAX_IPC_BYTES = 5 * 1024 * 1024
DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_OUTPUT_CHARS = 4000
# A healthy spawn answers READY in well under a second. The ceiling only
# ever bites on a pathological start, and it is paid out of the caller's
# task budget, so it stays tight.
WORKER_STARTUP_TIMEOUT_SECONDS = 5.0
WORKER_TERMINATE_GRACE_SECONDS = 0.5
# On a timeout the worker stops the code by itself and returns what was
# printed. The parent waits this much longer before it kills the worker.
TIMEOUT_GRACE_SECONDS = 1.0


def _send_json(
    conn: multiprocessing.connection.Connection,
    payload: dict[str, Any],
) -> None:
    """Serialize a dictionary as UTF-8 JSON and send it over the IPC pipe."""
    encoded = json.dumps(payload).encode("utf-8")
    conn.send_bytes(encoded)


def _recv_json(
    conn: multiprocessing.connection.Connection,
    max_bytes: int | None = MAX_IPC_BYTES,
) -> dict[str, Any]:
    """Receive bytes from the IPC pipe and decode them as a JSON object."""
    raw = conn.recv_bytes(maxlength=max_bytes)
    decoded = json.loads(raw.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("IPC payload must be a JSON object.")
    return decoded


def _make_tool_proxy(
    conn: multiprocessing.connection.Connection,
    tool_name: str,
) -> Callable[..., Any]:
    """Create a sandbox proxy callable that forwards calls over JSON IPC."""

    def _tool_proxy(*args: Any, **kwargs: Any) -> Any:
        payload = {
            "cmd": "TOOL_CALL",
            "name": tool_name,
            "args": list(args),
            "kwargs": kwargs,
        }
        try:
            encoded = json.dumps(payload).encode("utf-8")
        except TypeError as exc:
            raise TypeError(
                f"Arguments for tool '{tool_name}' must be "
                f"JSON-serializable: {exc}"
            ) from exc

        # The time spent in a tool does not count: pause the timer.
        remaining, _ = signal.setitimer(signal.ITIMER_REAL, 0)
        conn.send_bytes(encoded)
        response = _recv_json(conn, max_bytes=None)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        if response.get("status") == "OK":
            return response.get("result")
        error_msg = response.get(
            "error", f"Tool '{tool_name}' execution failed."
        )
        raise RuntimeError(str(error_msg))

    _tool_proxy.__name__ = tool_name
    _tool_proxy.__doc__ = f"RPC proxy for parent tool '{tool_name}'."
    return _tool_proxy


def _build_worker_globals(
    conn: multiprocessing.connection.Connection,
    tool_names: list[str],
    config: SandboxConfig,
) -> dict[str, Any]:
    """Build a fresh execution namespace with final_answer and tool proxies."""

    def final_answer(answer: Any) -> None:
        """Native sandbox construct allowing agent to signal completion."""
        raise FinalAnswerSignal(str(answer))

    worker_globals: dict[str, Any] = {
        "__name__": "__main__",
        "__doc__": None,
        "__builtins__": build_safe_builtins(config),
        "final_answer": final_answer,
    }
    for name in tool_names:
        worker_globals[name] = _make_tool_proxy(conn, name)
    return worker_globals


def _truncate(text: str, max_chars: int) -> str:
    """Keep the start of a long text, and say that it was cut."""
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + (
        f"\n... [Tool output was truncated due to size limits: "
        f"showing first {max_chars} of {len(text)} characters] ...\n"
    )


def _on_timer(signum: int, frame: Any) -> None:
    """Stop the generated code: called by Python when the timer ends."""
    raise ExecutionTimeoutSignal


def _execute_code_in_worker(
    code: str,
    worker_globals: dict[str, Any],
    timeout_seconds: float,
    max_output_chars: int,
) -> dict[str, Any]:
    """Execute code snippet inside the worker process and return data.

    Captures stdout and stderr via StringIO, intercepts FinalAnswerSignal to
    detect task completion, and catches uncaught exceptions to format traces.
    After timeout_seconds a timer raises an exception in the code, so that
    what it already printed is returned.

    stdout, stderr and the error are each cut at max_output_chars. Cutting
    here keeps the message to the parent small, and cutting them one by
    one never hides the error behind a long stdout.
    """
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    start_time = time.monotonic()

    success = True
    is_final_answer = False
    final_answer_value: str | None = None
    error_msg: str | None = None

    try:
        # dont_inherit: else the "from __future__" of this file applies to
        # the generated code, and turns all its annotations into text.
        compiled_code = compile(code, "<sandbox>", "exec", dont_inherit=True)
        with contextlib.redirect_stdout(stdout_buf):
            with contextlib.redirect_stderr(stderr_buf):
                signal.setitimer(signal.ITIMER_REAL, timeout_seconds)
                try:
                    exec(compiled_code, worker_globals)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
    except FinalAnswerSignal as sig:
        is_final_answer = True
        final_answer_value = sig.answer
        success = True
    except ExecutionTimeoutSignal:
        success = False
        error_msg = (
            f"Execution hit the sandbox timeout ({timeout_seconds}s) and was "
            "stopped: its output is partial. The variables are kept."
        )
    except (SystemExit, KeyboardInterrupt, MemoryError):
        # Not ordinary errors: the loop of the worker handles them.
        raise
    except BaseException:
        success = False
        error_msg = traceback.format_exc()

    elapsed_ms = (time.monotonic() - start_time) * 1000.0
    raw_texts = (stdout_buf.getvalue(), stderr_buf.getvalue(), error_msg or "")
    stdout_str, stderr_str, error_str = (
        _truncate(text, max_output_chars) for text in raw_texts
    )

    # Compose output text for the caller / agent
    output_parts: list[str] = []
    if stdout_str:
        output_parts.append(stdout_str)
    if stderr_str:
        output_parts.append(f"[stderr]\n{stderr_str}")
    if error_str:
        output_parts.append(f"[error]\n{error_str}")

    output_str = "\n".join(output_parts)

    return {
        "stdout": stdout_str,
        "stderr": stderr_str,
        "output": output_str,
        "success": success,
        "is_final_answer": is_final_answer,
        "final_answer_value": final_answer_value,
        "truncated": any(len(text) > max_output_chars for text in raw_texts),
        "execution_time_ms": elapsed_ms,
        "error": error_str or None,
    }


def _worker_entrypoint(
    conn: multiprocessing.connection.Connection,
    config_json: str,
    tool_names: list[str],
    max_output_chars: int,
) -> None:
    """Entrypoint executed in the isolated spawned child worker process.

    Immediately clears inherited environment variables, isolates the worker
    into its own POSIX session/process group, installs the protections,
    initializes a persistent namespace, signals readiness, and processes
    JSON IPC commands.
    """
    # Wipe inherited secrets/API keys before loading config or running code
    os.environ.clear()

    if hasattr(os, "setsid"):
        try:
            os.setsid()
        except OSError:
            pass

    # Validate sandbox configuration received as raw JSON
    config = SandboxConfig.model_validate_json(config_json)
    harden_worker(config)
    signal.signal(signal.SIGALRM, _on_timer)
    timeout_seconds = float(config.max_execution_time_seconds)
    worker_globals = _build_worker_globals(conn, tool_names, config)

    try:
        _send_json(conn, {"status": "READY"})

        while True:
            try:
                if not conn.poll(None):
                    break
                message = _recv_json(conn, max_bytes=None)
            except (
                EOFError,
                OSError,
                json.JSONDecodeError,
                ValueError,
                KeyboardInterrupt,
            ):
                break

            cmd = message.get("cmd")
            if cmd == "EXECUTE":
                code = str(message.get("code", ""))
                try:
                    res = _execute_code_in_worker(
                        code,
                        worker_globals,
                        timeout_seconds,
                        max_output_chars,
                    )
                    _send_json(
                        conn,
                        {
                            "cmd": "EXECUTION_RESULT",
                            "status": "OK",
                            "data": res,
                        },
                    )
                except (SystemExit, KeyboardInterrupt) as raised:
                    # The parent raises the same exception on its side.
                    exit_code = getattr(raised, "code", None)
                    if not isinstance(exit_code, (int, str, type(None))):
                        exit_code = str(exit_code)
                    _send_json(
                        conn,
                        {
                            "cmd": "CONTROL_FLOW",
                            "type": (
                                "SystemExit"
                                if isinstance(raised, SystemExit)
                                else "KeyboardInterrupt"
                            ),
                            "code": exit_code,
                        },
                    )
                except MemoryError:
                    # Free the variables first: sending needs some memory.
                    worker_globals.clear()
                    _send_json(conn, {"cmd": "MEMORY_LIMIT"})
                except Exception as exc:
                    try:
                        _send_json(
                            conn,
                            {
                                "cmd": "EXECUTION_RESULT",
                                "status": "ERROR",
                                "error": str(exc),
                            },
                        )
                    except (OSError, BrokenPipeError):
                        break
            elif cmd == "RESET":
                worker_globals = _build_worker_globals(
                    conn, tool_names, config
                )
                _send_json(conn, {"status": "OK"})
            elif cmd == "SHUTDOWN":
                break
    finally:
        try:
            conn.close()
        except Exception:
            pass


class SandboxRunner:
    """Manages sandboxed code execution inside a persistent worker process.

    Attributes:
        config: SandboxConfig with resource constraints and allowlists.
        tools_namespace: Dict of parent-side tools relayed via JSON RPC.
    """

    def __init__(
        self,
        config: SandboxConfig,
        tools_namespace: dict[str, Any] | None = None,
        mcp_spec: MCPServerSpec | None = None,
        mcp_request_timeout_seconds: float = (
            DEFAULT_MCP_REQUEST_TIMEOUT_SECONDS
        ),
        max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    ) -> None:
        """Initialize SandboxRunner and start persistent worker process.

        Args:
            config: Sandbox limits.
            tools_namespace: Parent-side tools callable from the sandbox.
            mcp_spec: Optional MCP server whose tools, resources and
                prompts are added to the sandbox.
            mcp_request_timeout_seconds: Maximum duration of ONE MCP
                operation: the connection, or a single request. It does not
                limit the whole task.
            max_output_chars: Length above which stdout, stderr or the
                error of an execution loses its end.

        Raises:
            MCPCommunicationError: If the MCP server cannot be reached.
        """
        self.config = config
        self.max_output_chars = max_output_chars
        self.tools_namespace = dict(tools_namespace) if tools_namespace else {}
        self._mp_context = multiprocessing.get_context("spawn")
        self._parent_conn: multiprocessing.connection.Connection | None = None
        self._worker_process: multiprocessing.process.BaseProcess | None = None
        self._worker_pgid: int | None = None
        # True while the worker owes us an answer. Still True at the next
        # call if an exception (Ctrl+C...) interrupted the wait.
        self._answer_pending = False
        self._mcp_client: MCPClient | None = None
        self._mcp_tools: list[mcp_types.Tool] | None = None
        if mcp_spec is not None:
            self._connect_mcp(mcp_spec, mcp_request_timeout_seconds)
        try:
            self._start_worker()
        except BaseException:
            self._close_mcp()
            raise

    def _connect_mcp(
        self, spec: MCPServerSpec, request_timeout_seconds: float
    ) -> None:
        """Connect to the MCP server and add its functions to the namespace.

        An MCP function never replaces final_answer nor a tool already given
        in tools_namespace.
        """
        # Imported here: fastmcp is slow to import, and every spawned worker
        # re-imports this module without needing it.
        from src.mcp.bridge import build_tools_namespace
        from src.mcp.client import MCPClient

        client = MCPClient(
            spec, request_timeout_seconds=request_timeout_seconds
        )
        client.connect()
        try:
            mcp_namespace = build_tools_namespace(client)
            self._mcp_tools = client.list_tools()
        except BaseException:
            client.close()
            raise
        self._mcp_client = client
        for name, function in mcp_namespace.items():
            if name == "final_answer" or name in self.tools_namespace:
                logger.warning("MCP function %r ignored: name taken", name)
                continue
            self.tools_namespace[name] = function

    @property
    def manual(self) -> str:
        """Text manual of the functions the LLM can call in the sandbox.

        Generated from the tools of the connected MCP server; without a
        server it only describes final_answer. The last line gives the
        rules of the sandbox, from its config.
        """
        # Imported here for the same reason as in _connect_mcp.
        from src.mcp.dynamic_manual import build_manual

        return build_manual(self._mcp_tools, self.config)

    def _close_mcp(self) -> None:
        """Close the MCP client, if any. Never raises."""
        if self._mcp_client is not None:
            self._mcp_client.close()
            self._mcp_client = None

    def _start_worker(self) -> None:
        """Start or restart persistent spawned worker and wait for READY."""
        self._terminate_worker()
        self._answer_pending = False
        parent_conn, child_conn = self._mp_context.Pipe(duplex=True)
        self._parent_conn = parent_conn

        config_json = self.config.model_dump_json()
        tool_names = list(self.tools_namespace.keys())

        process = self._mp_context.Process(
            target=_worker_entrypoint,
            args=(child_conn, config_json, tool_names, self.max_output_chars),
            daemon=True,
        )
        process.start()
        # Close child copy in parent to allow proper EOF detection on crash
        child_conn.close()
        self._worker_process = process

        try:
            if not parent_conn.poll(WORKER_STARTUP_TIMEOUT_SECONDS):
                raise RuntimeError("Sandbox worker timed out during startup.")
            ready_msg = _recv_json(parent_conn, max_bytes=MAX_IPC_BYTES)
            if ready_msg.get("status") != "READY":
                raise RuntimeError(
                    f"Unexpected sandbox startup message: {ready_msg!r}"
                )
        except EOFError as exc:
            self._terminate_worker()
            raise RuntimeError(
                "Sandbox worker stopped during startup, before running any "
                "code. Check the limits of the config (max_memory_mb="
                f"{self.config.max_memory_mb})."
            ) from exc
        except Exception:
            self._terminate_worker()
            raise

        if process.pid is not None:
            try:
                pgid = os.getpgid(process.pid)
                if pgid != os.getpgrp():
                    self._worker_pgid = pgid
            except ProcessLookupError:
                self._worker_pgid = None

    def _terminate_worker(self) -> None:
        """Terminate the active worker process group and release IPC pipe."""
        if self._parent_conn is not None:
            try:
                self._parent_conn.close()
            except Exception:
                pass
            self._parent_conn = None

        process = self._worker_process
        pgid = self._worker_pgid

        if process is not None:
            if pgid is None and process.pid is not None:
                try:
                    candidate_pgid = os.getpgid(process.pid)
                    if candidate_pgid != os.getpgrp():
                        pgid = candidate_pgid
                except ProcessLookupError:
                    pgid = None

            if pgid is not None and pgid != os.getpgrp():
                was_alive = process.is_alive()
                if was_alive:
                    try:
                        os.killpg(pgid, signal.SIGTERM)
                    except (ProcessLookupError, PermissionError):
                        pass
                    process.join(timeout=WORKER_TERMINATE_GRACE_SECONDS)
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                process.join(timeout=WORKER_TERMINATE_GRACE_SECONDS)
            else:
                # Worker did not create its own process group: kill PID only
                if process.is_alive():
                    try:
                        process.terminate()
                        process.join(timeout=WORKER_TERMINATE_GRACE_SECONDS)
                        if process.is_alive():
                            process.kill()
                            process.join(
                                timeout=WORKER_TERMINATE_GRACE_SECONDS
                            )
                    except Exception:
                        pass
                else:
                    try:
                        process.join(timeout=0.1)
                    except Exception:
                        pass

        self._worker_process = None
        self._worker_pgid = None

    def _failure_result(
        self,
        error_msg: str,
        execution_time_ms: float = 0.0,
    ) -> ExecutionResult:
        """Build a standardized ExecutionResult for runner-level failures."""
        return ExecutionResult(
            stdout="",
            stderr="",
            output=f"[error]\n{error_msg}",
            success=False,
            is_final_answer=False,
            final_answer_value=None,
            truncated=False,
            execution_time_ms=execution_time_ms,
            error=error_msg,
        )

    def _handle_tool_call(self, message: dict[str, Any]) -> bool:
        """Execute a parent-side tool call and reply to the worker in JSON.

        Returns:
            True if the reply was sent successfully, False on IPC failure.
        """
        assert self._parent_conn is not None
        tool_name = message.get("name")
        args = message.get("args", [])
        kwargs = message.get("kwargs", {})

        reply: dict[str, Any]
        if (
            not isinstance(tool_name, str)
            or tool_name not in self.tools_namespace
        ):
            reply = {
                "status": "ERROR",
                "error": f"Unknown tool: {tool_name!r}",
            }
        elif not isinstance(args, list) or not isinstance(kwargs, dict):
            reply = {
                "status": "ERROR",
                "error": "Malformed TOOL_CALL payload: invalid args/kwargs.",
            }
        else:
            try:
                result_val = self.tools_namespace[tool_name](*args, **kwargs)
            except Exception as exc:
                reply = {
                    "status": "ERROR",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            else:
                reply = {"status": "OK", "result": result_val}

        try:
            _send_json(self._parent_conn, reply)
        except (TypeError, ValueError, RecursionError) as exc:
            # ValueError: the value contains itself.
            try:
                _send_json(
                    self._parent_conn,
                    {
                        "status": "ERROR",
                        "error": (
                            f"Tool '{tool_name}' returned a "
                            f"non-JSON-serializable value: {exc}"
                        ),
                    },
                )
            except (BrokenPipeError, OSError):
                return False
        except (BrokenPipeError, OSError):
            return False

        return True

    def execute(
        self, code: str, remaining_task_seconds: float | None = None
    ) -> ExecutionResult:
        """Execute a Python code string inside persistent sandbox worker.

        Two clocks bound the call, and the tighter one wins at every turn
        of the RPC dialogue.

        ``execution_time_remaining`` is the config ceiling, and it is
        charged only while the generated code runs: time spent in a
        parent-side MCP tool is deliberately not subtracted from it, since
        a tool action happens outside the sandbox and is not subject to
        the sandbox timeout. The worker normally stops the code by itself
        at the ceiling; this clock is slightly longer, for the code that
        cannot be interrupted (one long C operation) or that catches the
        interruption.

        ``task_deadline`` is an instant, not a counter, so nothing can
        suspend it. It is the caller's own deadline, and it is what keeps
        a call bounded in wall-clock terms however long the tools take.

        Args:
            code: Python source code string to execute.
            remaining_task_seconds: Wall-clock time the caller's task
                still has. It narrows this call and never widens it: the
                config ceiling always applies. ``None`` means the caller
                imposes no deadline, and the ceiling alone bounds the call.

        Returns:
            ExecutionResult with stdout, stderr, execution time, and status.

        Raises:
            SystemExit: If the code raised it, with the same exit code.
            KeyboardInterrupt: If the code raised it. It then has a
                message, unlike the one of a real Ctrl+C.
        """
        refusal = check_code(code, self.config)
        if refusal is not None:
            return self._failure_result(refusal)

        if (
            not self._worker_process
            or not self._worker_process.is_alive()
            # Its late answer would be taken for the one of this code.
            or self._answer_pending
        ):
            self._start_worker()

        assert self._parent_conn is not None

        exec_start = time.monotonic()
        max_execution_time_seconds = float(
            self.config.max_execution_time_seconds
        )
        execution_time_remaining = (
            max_execution_time_seconds + TIMEOUT_GRACE_SECONDS
        )
        task_deadline = (
            time.monotonic() + remaining_task_seconds
            if remaining_task_seconds is not None
            else None
        )

        if self._mcp_client is not None:
            # A tool call must not outlast the task either.
            self._mcp_client.task_deadline = task_deadline

        self._answer_pending = True
        # Dispatch execution request to child process
        try:
            _send_json(self._parent_conn, {"cmd": "EXECUTE", "code": code})
        except (BrokenPipeError, OSError):
            self._start_worker()
            return self._failure_result(
                "Pipe broken when dispatching execution."
            )

        while True:
            poll_seconds = execution_time_remaining
            if task_deadline is not None:
                poll_seconds = min(
                    poll_seconds, task_deadline - time.monotonic()
                )

            wait_start = time.monotonic()
            # 0.0 is not an error: it asks whether a result is already
            # there before giving up on an exhausted budget.
            has_data = self._parent_conn.poll(max(0.0, poll_seconds))
            # Only the wait on the worker is charged. The time spent in a
            # parent-side tool below is deliberately not subtracted, which
            # is what keeps a tool action out of the sandbox timeout.
            execution_time_remaining -= time.monotonic() - wait_start

            if not has_data:
                # Execution timed out: terminate the worker group.
                self._terminate_worker()
                # Measured before any respawn: the cost of spawning a fresh
                # interpreter does not belong to the code's run time.
                elapsed_ms = (time.monotonic() - exec_start) * 1000.0
                # Which clock fired decides both what the caller, and
                # the LLM reading this as an observation, should conclude,
                # and whether a fresh worker is worth spawning now.
                if execution_time_remaining <= 0.0:
                    reason = (
                        f"Execution hit the sandbox timeout "
                        f"({max_execution_time_seconds}s) and was "
                        "terminated: its output is lost. The sandbox was "
                        "restarted: its variables are lost."
                    )
                    # The task still has time, so another execute() is
                    # likely: a warm worker spares it the spawn. A startup
                    # failure must not mask the reason above, and the
                    # guard at the top of execute() retries and surfaces
                    # it.
                    try:
                        self._start_worker()
                    except Exception:
                        pass
                else:
                    reason = (
                        "Execution was terminated because the task ran out "
                        "of time, not because the code was too slow."
                    )
                    # No respawn: nothing more will run, and waiting for
                    # READY here would overrun the deadline the caller is
                    # about to check.
                return self._failure_result(
                    reason, execution_time_ms=elapsed_ms
                )

            try:
                message = _recv_json(
                    self._parent_conn, max_bytes=MAX_IPC_BYTES
                )
            except (EOFError, BrokenPipeError):
                self._terminate_worker()
                self._start_worker()
                elapsed_ms = (time.monotonic() - exec_start) * 1000.0
                return self._failure_result(
                    "Sandbox worker process terminated unexpectedly during "
                    "execution (e.g. fatal signal or memory limit of "
                    f"{self.config.max_memory_mb} MB). It was restarted: "
                    "its variables are lost.",
                    execution_time_ms=elapsed_ms,
                )
            except (OSError, ValueError, RecursionError) as exc:
                self._terminate_worker()
                self._start_worker()
                elapsed_ms = (time.monotonic() - exec_start) * 1000.0
                return self._failure_result(
                    f"Sandbox IPC error: {exc}",
                    execution_time_ms=elapsed_ms,
                )

            cmd = message.get("cmd")
            if cmd == "TOOL_CALL":
                # Tool execution happens here, outside the sandbox
                # timeout: execution_time_remaining is not charged for it,
                # while task_deadline keeps running.
                if not self._handle_tool_call(message):
                    self._terminate_worker()
                    self._start_worker()
                    elapsed_ms = (time.monotonic() - exec_start) * 1000.0
                    return self._failure_result(
                        "IPC pipe broken while returning tool result.",
                        execution_time_ms=elapsed_ms,
                    )
                continue

            # Any other message ends the execution.
            self._answer_pending = False
            if cmd == "EXECUTION_RESULT":
                if message.get("status") != "OK":
                    err = str(message.get("error", "Unknown worker error"))
                    elapsed_ms = (time.monotonic() - exec_start) * 1000.0
                    return self._failure_result(
                        err, execution_time_ms=elapsed_ms
                    )

                # The worker ran untrusted code: its answer is validated.
                try:
                    return ExecutionResult.model_validate(message.get("data"))
                except ValidationError:
                    self._terminate_worker()
                    self._start_worker()
                    elapsed_ms = (time.monotonic() - exec_start) * 1000.0
                    return self._failure_result(
                        "Malformed EXECUTION_RESULT data from worker.",
                        execution_time_ms=elapsed_ms,
                    )

            if cmd == "CONTROL_FLOW":
                # Both must reach the agent loop. The worker is still
                # alive: the caller decides what to do next.
                if message.get("type") == "KeyboardInterrupt":
                    raise KeyboardInterrupt("raised by the sandboxed code")
                raise SystemExit(message.get("code"))

            if cmd == "MEMORY_LIMIT":
                self._start_worker()
                elapsed_ms = (time.monotonic() - exec_start) * 1000.0
                return self._failure_result(
                    "Execution exceeded the memory limit of "
                    f"{self.config.max_memory_mb} MB. The sandbox was "
                    "restarted: its variables are lost.",
                    execution_time_ms=elapsed_ms,
                )

            self._terminate_worker()
            self._start_worker()
            elapsed_ms = (time.monotonic() - exec_start) * 1000.0
            return self._failure_result(
                f"Unexpected IPC message from sandbox worker: {message!r}",
                execution_time_ms=elapsed_ms,
            )

    def reset(self) -> None:
        """Reset the worker execution namespace to a clean state."""
        if (
            self._worker_process is not None
            and self._worker_process.is_alive()
            and self._parent_conn is not None
            and not self._answer_pending
        ):
            try:
                _send_json(self._parent_conn, {"cmd": "RESET"})
                if self._parent_conn.poll(2.0):
                    resp = _recv_json(
                        self._parent_conn, max_bytes=MAX_IPC_BYTES
                    )
                    if resp.get("status") == "OK":
                        return
            except Exception:
                pass
        self._start_worker()

    def close(self) -> None:
        """Shut down the worker, then the MCP client (even after a crash)."""
        try:
            if (
                self._worker_process is not None
                and self._worker_process.is_alive()
                and self._parent_conn is not None
            ):
                try:
                    _send_json(self._parent_conn, {"cmd": "SHUTDOWN"})
                    # Wait briefly for worker to close pipe on clean exit
                    self._parent_conn.poll(0.5)
                except Exception:
                    pass
            self._terminate_worker()
        finally:
            self._close_mcp()

    def __enter__(self) -> SandboxRunner:
        """Enable context manager usage."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        """Ensure worker teardown on context exit."""
        self.close()
