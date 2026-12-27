"""MBPP tool: run_tests(code, test_list) (subject V.3.2).

The candidate code, then each assertion, is executed in a SandboxRunner
worker (separate process, wiped environment, timeout). The result is always
the JSON string ``{"success": bool, "output": str}``.
"""

import ast
import json
import math
import time
from typing import List, Optional

from src.core.logger import get_logger
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner

logger = get_logger(__name__)

MAX_OUTPUT_CHARS = 2000
"""Cap on ``output``: bounds what crosses JSON-RPC and the IPC pipe."""

MAX_LINE_CHARS = 200
"""Cap on one error message or value shown in the report."""

STEP_TIMEOUT_SECONDS = 10.0
"""Default limit for ONE step of run_tests (the code, or one test)."""

RUN_TESTS_TIMEOUT_SECONDS = 15.0
"""Default limit for the WHOLE run_tests call (the code plus all the tests).

The MCP client calling run_tests must wait longer than this (see
MCP_REQUEST_TIMEOUT_SECONDS in agent_mbpp.py), so that the run ends here and
not behind the caller's back."""

SANDBOX_TIMEOUT_TEXT = "hit the sandbox timeout"
"""Text of the error SandboxRunner.execute() returns on a timeout."""

MEMORY_LIMIT_TEXT = "memory limit"
"""Text of the error SandboxRunner.execute() returns when the code used too
much memory."""

TASK_TIMEOUT_TEXT = "ran out of time"
"""Text of the error SandboxRunner.execute() returns when the time given
to it (remaining_task_seconds) is used up."""


def _result(success: bool, output: str) -> str:
    """Build the JSON string returned by run_tests.

    A cut output says so: the LLM must never have to guess that a tool
    output was shortened to fit a size limit.
    """
    if len(output) > MAX_OUTPUT_CHARS:
        output = output[:MAX_OUTPUT_CHARS] + (
            f"\n... [output truncated: showing first {MAX_OUTPUT_CHARS} "
            f"of {len(output)} characters] ..."
        )
    return json.dumps({"success": success, "output": output})


def _last_line(error: Optional[str]) -> str:
    """Keep the last line of a traceback, e.g. 'NameError: x'."""
    lines = (error or "unknown error").strip().splitlines()
    return lines[-1][:MAX_LINE_CHARS]


def _left_side(test: str) -> Optional[str]:
    """Return the source of X if ``test`` is 'assert X == Y', else None."""
    try:
        node = ast.parse(test).body[0]
    except (SyntaxError, IndexError):
        return None
    if (
        isinstance(node, ast.Assert)
        and isinstance(node.test, ast.Compare)
        and isinstance(node.test.ops[0], ast.Eq)
    ):
        return ast.unparse(node.test.left)
    return None


def _failure_detail(sandbox: SandboxRunner, test: str, error: str) -> str:
    """Explain why a test failed: the value obtained, or the error."""
    message = _last_line(error)
    left = _left_side(test)
    if message.startswith("AssertionError") and left is not None:
        shown = sandbox.execute(f"print(repr({left}))")
        if shown.success:
            return f"got {shown.stdout.strip()[:MAX_LINE_CHARS]}"
    return message


def run_tests(
    code: str,
    test_list: List[str],
    step_timeout_seconds: float = STEP_TIMEOUT_SECONDS,
    run_tests_timeout_seconds: float = RUN_TESTS_TIMEOUT_SECONDS,
) -> str:
    """Execute ``code`` then each assertion of ``test_list``.

    Each step runs in the same sandbox worker, so the tests see the
    functions defined by ``code``. A timeout or too much memory stops the
    run, because the sandbox may restart its worker and forget those
    functions.

    Args:
        code: Candidate solution source code.
        test_list: Assertions such as ``"assert f(2) == 4"``.
        step_timeout_seconds: Time limit for ONE step: the execution of
            ``code``, or one test taken alone.
        run_tests_timeout_seconds: Time limit for the WHOLE run (``code``
            plus all the tests). It must stay under the request timeout of the
            MCP client calling this function
            (MCPClient.request_timeout_seconds), so that the run ends
            here and not behind the caller's back.

    Returns:
        ``json.dumps({"success": bool, "output": str})``. ``success`` is
        True only if every assertion passes; ``output`` has one line per
        test. This function never raises.
    """
    if not test_list:
        return _result(False, "ERROR: test_list is empty.")
    # The sandbox takes whole seconds for its per-step limit.
    step_timeout_whole_seconds = max(1, math.ceil(step_timeout_seconds))
    # The sandbox cuts every step at this duration.
    config = SandboxConfig(
        max_execution_time_seconds=step_timeout_whole_seconds
    )
    # Instant (monotonic clock) at which the whole run must be over.
    run_tests_deadline = time.monotonic() + run_tests_timeout_seconds
    try:
        with SandboxRunner(config) as sandbox:
            res = sandbox.execute(
                code, remaining_task_seconds=run_tests_timeout_seconds
            )
            if not res.success:
                return _result(
                    False, f"ERROR in code: {_last_line(res.error)}"
                )
            lines: List[str] = []
            passed = 0
            for test in test_list:
                remaining_seconds = run_tests_deadline - time.monotonic()
                if remaining_seconds <= 0:
                    lines.append(
                        f"TIMEOUT (total {run_tests_timeout_seconds:.0f}s): "
                        f"{test}"
                    )
                    break
                res = sandbox.execute(
                    test, remaining_task_seconds=remaining_seconds
                )
                if res.success:
                    passed += 1
                    # The prompt asks the LLM to put prints in test_list:
                    # dropping what they printed would answer nothing.
                    shown = " ".join(res.stdout.split())[:MAX_LINE_CHARS]
                    lines.append(
                        f"PASS: {test} -> {shown}" if shown
                        else f"PASS: {test}"
                    )
                elif SANDBOX_TIMEOUT_TEXT in (res.error or ""):
                    lines.append(
                        f"TIMEOUT ({step_timeout_whole_seconds}s): {test}"
                    )
                    break
                elif TASK_TIMEOUT_TEXT in (res.error or ""):
                    lines.append(
                        f"TIMEOUT (total {run_tests_timeout_seconds:.0f}s): "
                        f"{test}"
                    )
                    break
                elif MEMORY_LIMIT_TEXT in (res.error or ""):
                    lines.append(
                        f"MEMORY LIMIT ({config.max_memory_mb} MB): {test}"
                    )
                    break
                else:
                    detail = _failure_detail(sandbox, test, res.error or "")
                    lines.append(f"FAIL: {test} -> {detail}")
    except (SystemExit, KeyboardInterrupt) as exc:
        # The sandbox passes on the ones raised by the tested code. For
        # run_tests it is only a failure: the MCP server must go on.
        return _result(
            False, f"ERROR: the code raised {type(exc).__name__}: {exc}"
        )
    except Exception as exc:
        logger.exception("run_tests: unexpected error")
        return _result(False, f"ERROR in run_tests: {exc}")

    header = f"{passed}/{len(test_list)} tests passed."
    return _result(passed == len(test_list), "\n".join([header] + lines))
