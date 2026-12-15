"""Tests of the MBPP run_tests tool."""

import json
import time

import pytest

import mbpp_tools
from mbpp_tools import run_tests

TESTS = ["assert add(2, 3) == 5"]


@pytest.mark.parametrize("code, expected", [
    ("def add(a, b): return a + b", True),    # correct
    ("def add(a, b): return a - b", False),   # wrong
    ("final_answer('done')", False),          # skips the asserts
])
def test_run_tests_success(code: str, expected: bool) -> None:
    result = json.loads(run_tests(code, TESTS))
    assert result["success"] is expected


def test_run_tests_stops_an_endless_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # One second is enough to prove the timeout works.
    monkeypatch.setattr(mbpp_tools, "RUN_TESTS_TIMEOUT_SECONDS", 1)
    result = json.loads(run_tests("while True: pass", TESTS))
    assert result["success"] is False
    assert "sandbox timeout (1.0s)" in result["output"]


def test_run_tests_respects_the_task_deadline() -> None:
    deadline = time.monotonic() + 1
    result = json.loads(run_tests("while True: pass", TESTS, deadline))
    assert result["success"] is False
    assert "ran out of time" in result["output"]


def test_run_tests_hides_the_sandbox_internals() -> None:
    code = "def add(a, b): return a - b"

    output = json.loads(run_tests(code, TESTS))["output"]

    assert "core.py" not in output
    # What the LLM needs to correct its code is still there.
    assert 'File "<sandbox>", line 2' in output
    assert "AssertionError" in output
