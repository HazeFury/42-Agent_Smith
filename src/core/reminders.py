"""Notes added to the observations to keep a long run on track.

Measured on SWE-bench: the LLM reads the same lines again and again without
ever editing (sympy-14711), or keeps checking a fix that is already right
until it runs out of iterations. It cannot notice either by itself, since
its old observations are removed from the conversation.
"""

import ast
import re
from typing import Any

DEFAULT_EDIT_REMINDER_STEP = 6
# From this many replies left, a run with a fix is told to submit it.
SUBMIT_REMINDER_REPLIES = 5
# First line printed by edit_file on success.
EDITED = re.compile(r"^Edited \S+", re.MULTILINE)
TESTBED_PREFIX = "/testbed/"
READ_PARAMETERS = ("filepath", "start_line", "end_line")
READ_DEFAULTS: dict[str, Any] = {"start_line": 1, "end_line": 200}


def find_calls(code: str) -> list[ast.Call]:
    """Return the calls of plain functions, or [] if the code is invalid."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError):
        return []
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]


def calls_function(code: str, name: str) -> bool:
    """Tell whether the code calls the function of that name."""
    return any(
        isinstance(call.func, ast.Name) and call.func.id == name
        for call in find_calls(code)
    )


def find_reads(code: str) -> list[tuple[str, set[int]]]:
    """Return the file and the lines of each read_file() of the code.

    A call whose arguments are not literals is left out.
    """
    reads: list[tuple[str, set[int]]] = []
    for call in find_calls(code):
        if not isinstance(call.func, ast.Name) or call.func.id != "read_file":
            continue
        arguments = dict(READ_DEFAULTS)
        try:
            for name, value in zip(READ_PARAMETERS, call.args):
                arguments[name] = ast.literal_eval(value)
            for keyword in call.keywords:
                if keyword.arg is not None:
                    arguments[keyword.arg] = ast.literal_eval(keyword.value)
            lines = set(
                range(arguments["start_line"], arguments["end_line"] + 1)
            )
            path = str(arguments["filepath"]).removeprefix(TESTBED_PREFIX)
        except (ValueError, TypeError, KeyError):
            continue
        reads.append((path, lines))
    return reads


class SWEBenchReminders:
    """Write the note that follows each observation of a SWE-bench run.

    Three things: how many replies are left, that a call was already made,
    and what is still missing (an edit, the tests, the submission).
    One instance serves one run.
    """

    def __init__(
        self,
        max_iterations: int,
        edit_reminder_step: int = DEFAULT_EDIT_REMINDER_STEP,
    ) -> None:
        """Start a run.

        Args:
            max_iterations: Limit of the run.
            edit_reminder_step: From this step on, a run without any edit
                is told to make one.
        """
        self.max_iterations = max_iterations
        self.edit_reminder_step = edit_reminder_step
        self.edited = False
        self.tested = False
        self._codes: dict[str, int] = {}
        self._lines: dict[str, dict[int, int]] = {}

    def note(self, step: int, code: str, output: str) -> str:
        """Record a step and return what to tell the LLM about it.

        Args:
            step: 1-indexed step number.
            code: Code that was executed, empty if none was.
            output: What it printed.
        """
        parts = [f"[Reply {step} of {self.max_iterations} used."]
        is_edit = calls_function(code, "edit_file")
        if is_edit:
            # Even refused: edit_file then asks to read the file again.
            self._lines.clear()
            self._codes = {
                key: first for key, first in self._codes.items()
                if not find_reads(key)
            }
        if is_edit and EDITED.search(output):
            self.edited = True
            # The prompt asks for the tests right after the edit.
            self.tested = calls_function(code, "run_tests")
            # The files changed: running the same thing again makes sense.
            self._codes.clear()
        else:
            if calls_function(code, "run_tests"):
                self.tested = True
            repeated = self._repetition(step, code, output)
            if repeated:
                parts.append(repeated)
        advice = self._advice(step)
        if advice:
            parts.append(advice)
        return " ".join(parts) + "]"

    def _repetition(self, step: int, code: str, output: str) -> str:
        """Say at which step the same thing was already done, if any."""
        key = code.strip()
        if not key:
            return ""
        first = self._codes.setdefault(key, step)
        if first != step:
            return (
                f"You already ran this exact code at reply {first}, with "
                f"nothing changed since: do something else."
            )
        if "[error]" in output:
            return ""
        reads = find_reads(code)
        seen: set[int] = set()
        all_seen = bool(reads)
        for path, lines in reads:
            known = self._lines.setdefault(path, {})
            if not lines or not lines <= known.keys():
                all_seen = False
            seen.update(known[line] for line in lines if line in known)
            for line in lines:
                known.setdefault(line, step)
        if not all_seen:
            return ""
        replies = ", ".join(str(number) for number in sorted(seen))
        return (
            f"You already read these lines (reply {replies}): conclude from "
            f"them now instead of reading them again."
        )

    def _advice(self, step: int) -> str:
        """Say what the run still lacks, if it is time to."""
        if not self.edited:
            if step < self.edit_reminder_step:
                return ""
            return (
                "Nothing is edited yet: make your best fix with edit_file "
                "now, then check it with run_tests(). A wrong edit can be "
                "corrected, no edit always fails."
            )
        if self.max_iterations - step <= SUBMIT_REMINDER_REPLIES:
            return "Submit your fix now: final_answer(get_patch())."
        if not self.tested:
            return "run_tests() has not been run since your last edit."
        return (
            "The tests ran on your current fix. If those of the issue "
            "passed, submit now: final_answer(get_patch()). Otherwise "
            "correct the fix."
        )
