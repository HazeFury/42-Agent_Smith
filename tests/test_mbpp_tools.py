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


@pytest.mark.parametrize("name", ["SystemExit", "KeyboardInterrupt"])
def test_exit_in_the_tested_code_is_a_failure(name: str) -> None:
    """It must not stop the MCP server that runs run_tests."""
    data = _decode(run_tests(f"def add(a, b):\n    raise {name}", ADD_TESTS))
    assert data["success"] is False
    assert name in data["output"]


def test_too_much_memory_stops_the_run() -> None:
    """The next tests would fail only because f no longer exists."""
    data = _decode(
        run_tests(
            "def f(n):\n    return len(bytearray(n))",
            ["assert f(1000 ** 3) == 1000 ** 3", "assert f(1) == 1"],
        )
    )
    assert data["success"] is False
    assert "MEMORY LIMIT (512 MB)" in data["output"]
    assert "NameError" not in data["output"]


def test_total_budget_stops_slow_tests() -> None:
    """Slow but finite tests stop at the total budget, not after all."""
    slow = ["sum(range(5 * 10 ** 7))"] * 10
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


@pytest.mark.parametrize(
    ("code", "test"),
    [
        (
            "import re\nfrom collections import Counter\n"
            "def top(text):\n"
            "    words = re.findall(r'\\w+', text.lower())\n"
            "    return Counter(words).most_common(1)[0][0]",
            "assert top('a b A') == 'a'",
        ),
        (
            "import heapq as hq\nfrom typing import List\n"
            "def smallest(nums: List[int], k: int) -> List[int]:\n"
            "    hq.heapify(nums)\n"
            "    return [hq.heappop(nums) for _ in range(k)]",
            "assert smallest([3, 1, 2], 2) == [1, 2]",
        ),
        (
            "from functools import lru_cache, reduce\n"
            "@lru_cache(maxsize=None)\n"
            "def fib(n):\n    return n if n < 2 else fib(n - 1) + fib(n - 2)",
            "assert fib(30) == 832040",
        ),
        (
            "from typing import NamedTuple\n"
            "class P(NamedTuple):\n    x: int\n    y: int = 2\n"
            "class Node:\n"
            "    __slots__ = ('v',)\n"
            "    def __init__(self, v): self.v = v\n"
            "    def __eq__(self, o): return self.v == o.v\n"
            "    def __hash__(self): return hash(self.v)\n"
            "    def __repr__(self): return f'Node({self.v!r})'\n"
            "    @property\n    def double(self): return self.v * 2\n"
            "    @staticmethod\n    def of(v): return Node(v)",
            "assert repr({Node(1), Node.of(1)}) == '{Node(1)}' "
            "and Node(2).double == 4 and P(1).y == 2",
        ),
        (
            "import math, itertools, string, bisect, operator\n"
            "def f(xs):\n"
            "    xs = sorted(xs, key=operator.itemgetter(1))\n"
            "    total = math.prod(x for _, x in xs)\n"
            "    pairs = list(itertools.combinations(string.digits, 2))\n"
            "    return total, len(pairs), bisect.bisect([1, 3], 2)",
            "assert f([(0, 3), (0, 2)]) == (6, 45, 1)",
        ),
    ],
)
def test_legitimate_solutions_are_not_blocked(code: str, test: str) -> None:
    """Typical MBPP solutions pass under the restrictions of the sandbox."""
    data = _decode(run_tests(code, [test]))
    assert data["success"] is True, data["output"]
