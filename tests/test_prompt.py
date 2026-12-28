"""Tests for PromptManager: observations and system prompt."""

from src.core.prompt import (
    MANUAL_END,
    MANUAL_START,
    MAX_OBSERVATION_CHARS,
    SYSTEM_PROMPT,
    PromptManager,
    keep_sandbox_frames,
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


REAL_TRACEBACK = '''[error]
Traceback (most recent call last):
  File "/home/user/agent_smith/src/sandbox/core.py", line 137, \
in _execute_code_in_worker
    exec(compiled_code, worker_globals)
  File "<sandbox>", line 9, in <module>
AssertionError: 3
'''


def test_runner_frames_are_dropped() -> None:
    kept = keep_sandbox_frames(REAL_TRACEBACK)

    assert "core.py" not in kept
    assert "exec(compiled_code" not in kept
    assert '  File "<sandbox>", line 9, in <module>' in kept
    assert kept.endswith("AssertionError: 3\n")
    assert kept.startswith('[error]\nTraceback (most recent call last):\n')


def test_a_sandbox_frame_keeps_its_source_and_caret_lines() -> None:
    text = (
        'Traceback (most recent call last):\n'
        '  File "/runner/core.py", line 137, in _run\n'
        '    exec(code, ns)\n'
        '  File "<sandbox>", line 4, in <module>\n'
        '    total = a + b\n'
        '            ~~^~~\n'
        'TypeError: unsupported operand\n'
    )

    kept = keep_sandbox_frames(text)

    assert "    total = a + b\n" in kept
    assert "            ~~^~~\n" in kept
    assert "exec(code, ns)" not in kept


def test_text_without_any_frame_is_unchanged() -> None:
    assert keep_sandbox_frames("got 3 expected 4\n") == "got 3 expected 4\n"


def test_a_traceback_without_a_sandbox_frame_is_unchanged() -> None:
    """A runner bug must not be hidden: nothing is dropped."""
    text = (
        'Traceback (most recent call last):\n'
        '  File "/runner/core.py", line 42, in execute\n'
        '    self._dispatch()\n'
        'RuntimeError: worker died\n'
    )

    assert keep_sandbox_frames(text) == text


def test_several_sandbox_frames_are_all_kept() -> None:
    text = (
        'Traceback (most recent call last):\n'
        '  File "/runner/core.py", line 137, in _run\n'
        '    exec(code, ns)\n'
        '  File "<sandbox>", line 9, in <module>\n'
        '  File "<sandbox>", line 5, in solve\n'
        'ZeroDivisionError: division by zero\n'
    )

    kept = keep_sandbox_frames(text)

    assert kept.count('File "<sandbox>"') == 2
    assert "core.py" not in kept


def test_the_observation_of_a_failed_assert_shows_only_the_code() -> None:
    observation = PromptManager().format_observation(REAL_TRACEBACK)

    assert "core.py" not in observation
    assert "AssertionError: 3" in observation
    assert observation.startswith("Observation:\n[error]\n")


def test_the_frames_of_the_exec_ed_solution_are_kept() -> None:
    """The prompt makes the LLM exec() its solution, so the frame that
    names the failing function is reported under "<string>"."""
    text = (
        'Traceback (most recent call last):\n'
        '  File "/runner/core.py", line 137, in _run\n'
        '    exec(code, ns)\n'
        '  File "<sandbox>", line 9, in <module>\n'
        '  File "<string>", line 3, in add\n'
        'ZeroDivisionError: division by zero\n'
    )

    kept = keep_sandbox_frames(text)

    assert '  File "<string>", line 3, in add\n' in kept
    assert "core.py" not in kept


def test_the_printed_output_before_a_traceback_is_kept() -> None:
    """The LLM only sees what it prints, so stdout must survive."""
    text = (
        'checking add\n'
        '\n'
        '[error]\n'
        'Traceback (most recent call last):\n'
        '  File "/runner/core.py", line 137, in _run\n'
        '    exec(code, ns)\n'
        '  File "<sandbox>", line 8, in <module>\n'
        'AssertionError: -1\n'
    )

    kept = keep_sandbox_frames(text)

    assert kept.startswith("checking add\n")
    assert "exec(code, ns)" not in kept


def test_system_prompt_without_manual_is_unchanged() -> None:
    assert PromptManager().build_system_prompt() == SYSTEM_PROMPT


def test_manual_is_added_in_a_delimited_section() -> None:
    manual = "Functions available in the sandbox:\n- final_answer(answer)"

    prompt = PromptManager(manual).build_system_prompt()

    assert prompt.startswith(SYSTEM_PROMPT)
    assert prompt.endswith(f"{MANUAL_START}\n{manual}\n{MANUAL_END}")


def test_instructions_come_between_the_common_prompt_and_the_manual() -> None:
    prompt = PromptManager(
        "the manual", instructions="the rules"
    ).build_system_prompt()

    assert prompt == (
        f"{SYSTEM_PROMPT}\n\nthe rules\n\n"
        f"{MANUAL_START}\nthe manual\n{MANUAL_END}"
    )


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


def test_observation_settings_can_be_changed() -> None:
    manager = PromptManager("", 90, "(print something)")

    assert manager.format_observation(" ") == (
        "Observation:\n(print something)"
    )
    assert "[...10 characters removed...]" in manager.format_observation(
        "x" * 100
    )
