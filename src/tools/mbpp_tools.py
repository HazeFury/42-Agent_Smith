"""MBPP tool: run_tests(code, test_list) (subject V.3.2).

The candidate code, then each assertion, is executed in a SandboxRunner
worker (separate process, wiped environment, timeout). The result is always
the JSON string ``{"success": bool, "output": str}``.
"""

import ast
import json
import math
from typing import List, Optional

from src.core.logger import get_logger
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner

logger = get_logger(__name__)

MAX_OUTPUT_CHARS = 2000
"""Cap on ``output`` (~500 tokens) to protect MBPP's 6000-token budget."""

MAX_LINE_CHARS = 200
"""Cap on one error message or value shown in the report."""

SANDBOX_TIMEOUT_TEXT = "hit the timeout"
"""Text of the error SandboxRunner.execute() returns on a timeout."""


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
    code: str, test_list: List[str], timeout_seconds: float = 10.0
) -> str:
    """Execute ``code`` then each assertion of ``test_list``.

    Each step runs in the same sandbox worker, so the tests see the
    functions defined by ``code``. A timeout stops the run, because the
    sandbox restarts its worker and forgets those functions.

    Args:
        code: Candidate solution source code.
        test_list: Assertions such as ``"assert f(2) == 4"``.
        timeout_seconds: Time limit for the code and for each test.

    Returns:
        ``json.dumps({"success": bool, "output": str})``. ``success`` is
        True only if every assertion passes; ``output`` has one line per
        test. This function never raises.
    """
    if not test_list:
        return _result(False, "ERROR: test_list is empty.")
    seconds = max(1, math.ceil(timeout_seconds))
    config = SandboxConfig(max_execution_time_seconds=seconds)
    try:
        with SandboxRunner(config) as sandbox:
            res = sandbox.execute(code)
            if not res.success:
                return _result(
                    False, f"ERROR in code: {_last_line(res.error)}"
                )
            lines: List[str] = []
            passed = 0
            for test in test_list:
                res = sandbox.execute(test)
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
                    lines.append(f"TIMEOUT ({seconds}s): {test}")
                    break
                else:
                    detail = _failure_detail(sandbox, test, res.error or "")
                    lines.append(f"FAIL: {test} -> {detail}")
    except Exception as exc:
        logger.exception("run_tests: unexpected error")
        return _result(False, f"ERROR in run_tests: {exc}")

    header = f"{passed}/{len(test_list)} tests passed."
    return _result(passed == len(test_list), "\n".join([header] + lines))
