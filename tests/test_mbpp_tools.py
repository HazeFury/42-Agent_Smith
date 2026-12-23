"""Unit tests for the MBPP run_tests tool (src/tools/mbpp_tools.py)."""

import json
import time
from typing import Any, Dict, List

import pytest

from src.tools.mbpp_tools import run_tests

ADD_SOLUTION = "def add(a, b):\n    return a + b\n"
ADD_TESTS = ["assert add(1, 2) == 3", "assert add(0, 0) == 0"]


def _decode(raw: str) -> Dict[str, Any]:
    """Decode a run_tests result and check its exact shape.

    Args:
        raw: The string returned by run_tests.

    Returns:
        The decoded JSON object.
    """
    assert isinstance(raw, str)
    data = json.loads(raw)
    assert isinstance(data, dict)
    assert set(data) == {"success", "output"}
    assert isinstance(data["success"], bool)
    assert isinstance(data["output"], str)
    return data


def test_correct_solution_succeeds() -> None:
    """All assertions pass: success is True."""
    data = _decode(run_tests(ADD_SOLUTION, ADD_TESTS))
    assert data["success"] is True


def test_wrong_assertion_fails_and_is_reported() -> None:
    """One failing assertion makes the run fail and is named in output."""
    failing = "assert add(2, 2) == 5"
    data = _decode(run_tests(ADD_SOLUTION, ADD_TESTS + [failing]))
    assert data["success"] is False
    assert failing in data["output"]
    assert "got 4" in data["output"]


def test_syntax_error_in_code() -> None:
    """A syntax error in the solution gives success False with the error."""
    code = "def add(a, b)\n    return a + b\n"
    data = _decode(run_tests(code, ADD_TESTS))
    assert data["success"] is False
    assert "SyntaxError" in data["output"]


def test_runtime_exception_in_code() -> None:
    """An exception raised by the solution gives success False."""
    code = "raise RuntimeError('boom at import')\n"
    data = _decode(run_tests(code, ADD_TESTS))
    assert data["success"] is False
    assert "RuntimeError" in data["output"]
    assert "boom at import" in data["output"]


def test_infinite_loop_times_out_quickly() -> None:
    """An infinite loop is killed after the timeout and reported."""
    start = time.monotonic()
    data = _decode(
        run_tests(
            "while True:\n    pass\n", ADD_TESTS, step_timeout_seconds=1.0
        )
    )
    elapsed = time.monotonic() - start
    assert data["success"] is False
    assert "timeout" in data["output"].lower()
    assert elapsed < 5.0


def test_total_budget_stops_slow_tests() -> None:
    """Slow but finite tests stop at the total budget, not after all."""
    slow = ["import time; time.sleep(2)"] * 5
    start = time.monotonic()
    data = _decode(
        run_tests(
            "x = 1",
            slow,
            step_timeout_seconds=5.0,
            run_tests_timeout_seconds=3.0,
        )
    )
    assert data["success"] is False
    assert "TIMEOUT (total 3s)" in data["output"]
    assert time.monotonic() - start < 8.0


@pytest.mark.parametrize(
    ("code", "tests"),
    [
        (ADD_SOLUTION, ADD_TESTS),
        (ADD_SOLUTION, ["assert add(1, 1) == 3"]),
        ("def add(a, b)", ADD_TESTS),
        ("raise ValueError('x')", ADD_TESTS),
        (ADD_SOLUTION, []),
        (ADD_SOLUTION, ["this is not python"]),
        ("print('x' * 100000)", ["assert False"]),
    ],
)
def test_output_is_always_json_with_exact_keys(
    code: str, tests: List[str]
) -> None:
    """Whatever the input, the result is JSON with exactly two keys."""
    _decode(run_tests(code, tests, step_timeout_seconds=5.0))
