"""Tests for PromptManager: observations and system prompt."""

from src.core.prompt import (
    MANUAL_END,
    MANUAL_START,
    MAX_OBSERVATION_CHARS,
    SYSTEM_PROMPT,
    PromptManager,
)
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner
from tests.test_mcp_client import STDIO_SPEC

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


def test_system_prompt_without_manual_is_unchanged() -> None:
    assert PromptManager().build_system_prompt() == SYSTEM_PROMPT


def test_manual_is_added_in_a_delimited_section() -> None:
    manual = "Functions available in the sandbox:\n- final_answer(answer)"

    prompt = PromptManager(manual).build_system_prompt()

    assert prompt.startswith(SYSTEM_PROMPT)
    assert prompt.endswith(f"{MANUAL_START}\n{manual}\n{MANUAL_END}")


def test_sandbox_manual_reaches_the_system_prompt() -> None:
    config = SandboxConfig(max_execution_time_seconds=5)
    with SandboxRunner(config, mcp_spec=STDIO_SPEC) as sandbox:
        manual = sandbox.manual

    prompt = PromptManager(manual).build_system_prompt()

    assert "zorglub_multiply(a: int, b: int) -> int" in prompt
    assert "final_answer(answer)" in prompt


def test_sandbox_manual_without_server_has_only_final_answer() -> None:
    with SandboxRunner(SandboxConfig()) as sandbox:
        manual = sandbox.manual

    assert "final_answer(answer)" in manual
    assert "mcp_" not in manual
