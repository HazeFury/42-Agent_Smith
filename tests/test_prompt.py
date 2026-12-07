"""Tests for the shortening of long observations."""

from src.core.prompt import MAX_OBSERVATION_CHARS, PromptManager

shorten = PromptManager.shorten_long_observation


def test_short_text_is_unchanged() -> None:
    assert shorten("short", 90) == "short"


def test_text_at_the_limit_is_unchanged() -> None:
    text = "x" * 90

    assert shorten(text, 90) == text


def test_long_text_keeps_head_and_tail() -> None:
    text = "A" * 30 + "B" * 500 + "C" * 60

    result = shorten(text, 90)

    # One third of the limit for the head, two thirds for the tail.
    assert result == (
        "A" * 30 + "\n[...500 characters removed...]\n" + "C" * 60
    )


def test_observation_is_shortened_but_not_the_feedback() -> None:
    output = "first line\n" + "x" * 5000 + "\nValueError: last line"
    feedback = "Warning: " + "y" * MAX_OBSERVATION_CHARS

    observation = PromptManager().format_observation(output, feedback)

    assert observation.startswith("Observation:\nfirst line\n")
    assert "characters removed" in observation
    assert observation.endswith(f"ValueError: last line\n{feedback}")
    assert len(observation) < MAX_OBSERVATION_CHARS + len(feedback) + 100
