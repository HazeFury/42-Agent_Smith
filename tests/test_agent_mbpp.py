"""Tests for the command line entry point of the MBPP agent."""

from pathlib import Path

import pytest

from agent_mbpp import MBPP_INSTRUCTIONS, build_task_prompt
from src.core.agent_cli import check_output_path
from src.models.models_public import MBPPTaskInput


def test_a_file_path_is_accepted(tmp_path: Path) -> None:
    check_output_path(tmp_path / "mbpp_solution.json")


def test_a_missing_parent_is_created(tmp_path: Path) -> None:
    """to_file would create it anyway: better now than after the run."""
    check_output_path(tmp_path / "cache" / "mbpp_solution.json")

    assert (tmp_path / "cache").is_dir()


def test_an_existing_file_is_accepted(tmp_path: Path) -> None:
    """A rerun overwrites its own solution."""
    target = tmp_path / "mbpp_solution.json"
    target.write_text("{}")

    check_output_path(target)


def test_a_directory_is_refused(tmp_path: Path) -> None:
    """The moulinette reads back the path it passed, so we name nothing."""
    with pytest.raises(SystemExit) as info:
        check_output_path(tmp_path)

    message = str(info.value)
    assert "must be a file, not a directory" in message
    # The message shows what to type instead.
    assert "<benchmark>_solution.json" in message


def test_a_directory_given_with_a_slash_is_refused(tmp_path: Path) -> None:
    """``--output evaluations/`` is the way the mistake is really made."""
    with pytest.raises(SystemExit):
        check_output_path(Path(f"{tmp_path}/"))


def test_an_unwritable_parent_is_refused(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o500)
    try:
        with pytest.raises(SystemExit) as info:
            check_output_path(locked / "mbpp_solution.json")
    finally:
        locked.chmod(0o700)

    assert "not writable" in str(info.value)


def test_a_parent_that_is_a_file_is_refused(tmp_path: Path) -> None:
    """mkdir cannot turn a file into a directory."""
    not_a_dir = tmp_path / "taken"
    not_a_dir.write_text("")

    with pytest.raises(SystemExit) as info:
        check_output_path(not_a_dir / "mbpp_solution.json")

    assert "cannot be created" in str(info.value)


def test_the_user_prompt_holds_the_task_without_the_instructions() -> None:
    """The instructions are in the system prompt, saved in solution.json."""
    prompt = build_task_prompt(MBPPTaskInput(
        task_id=1,
        task_definition="Add two numbers.",
        function_definition="def add(a, b):",
        test_list=["assert add(2, 3) == 5"],
    ))

    assert prompt.startswith("Task:\nAdd two numbers.")
    assert "assert add(2, 3) == 5" in prompt
    assert MBPP_INSTRUCTIONS not in prompt
