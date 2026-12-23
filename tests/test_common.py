"""Tests for the shared base of the tools (swebench_tools/common.py).

A pure function: no runner, no files. What matters is that the model
is never left guessing — it must see that something is missing, and
how much.
"""

from __future__ import annotations

import pytest

from src.tools.swebench_tools.common import truncate

TEXT = "\n".join(f"line {i}" for i in range(1, 9))


def test_a_short_output_is_returned_untouched() -> None:
    assert truncate("a\nb", 10) == "a\nb"


def test_an_output_of_exactly_the_limit_is_untouched() -> None:
    """Nothing was left out, so no marker must claim otherwise."""
    assert truncate(TEXT, 8) == TEXT
    assert "Truncated" not in truncate(TEXT, 8)


def test_head_keeps_the_first_lines() -> None:
    """Search and read tools: the first results matter most."""
    assert truncate(TEXT, 3, "head").splitlines()[:3] == [
        "line 1", "line 2", "line 3",
    ]


def test_tail_keeps_the_last_lines() -> None:
    """Test runs: the errors and the summary are at the end."""
    assert truncate(TEXT, 3, "tail").splitlines()[-3:] == [
        "line 6", "line 7", "line 8",
    ]


def test_head_puts_the_marker_last() -> None:
    """The marker sits on the side where the text was cut."""
    assert truncate(TEXT, 3, "head").splitlines()[-1] == (
        "[Truncated: showing 3 of 8 lines]"
    )


def test_tail_puts_the_marker_first() -> None:
    assert truncate(TEXT, 3, "tail").splitlines()[0] == (
        "[Truncated: showing 3 of 8 lines]"
    )


@pytest.mark.parametrize("keep", ["head", "tail"])
def test_the_marker_is_a_line_of_its_own(keep: str) -> None:
    """Glued to a line, it could pass for part of the content."""
    for line in truncate(TEXT, 3, keep).splitlines():  # type: ignore[arg-type]
        assert line == "[Truncated: showing 3 of 8 lines]" or (
            "Truncated" not in line
        )


@pytest.mark.parametrize("keep", ["head", "tail"])
def test_the_marker_counts_the_whole_output(keep: str) -> None:
    """"of 8": the model needs the total to narrow its request."""
    assert "of 8 lines" in truncate(TEXT, 3, keep)  # type: ignore[arg-type]


def test_keeping_nothing_still_says_how_much_was_dropped() -> None:
    assert truncate(TEXT, 0) == "[Truncated: showing 0 of 8 lines]"


def test_an_empty_output_stays_empty() -> None:
    assert truncate("", 3) == ""


def test_the_trailing_newline_is_not_mistaken_for_a_line() -> None:
    """splitlines() ignores it, so 8 lines stay 8, not 9."""
    assert "of 8 lines" in truncate(TEXT + "\n", 3)
