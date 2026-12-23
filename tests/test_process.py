"""Tests for run_subprocess, the one place a command becomes a result.

Real commands, run for real: `echo` and `sh` are everywhere and each
test takes milliseconds. What is checked is the translation into a
CommandResult, not the commands themselves.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.tools.process import TIMEOUT_EXIT_CODE, run_subprocess


def test_successful_command_is_reported_as_success() -> None:
    result = run_subprocess(["echo", "hi"], timeout=5)
    assert result.stdout == "hi\n"
    assert result.stderr == ""
    assert result.exit_code == 0
    assert result.timed_out is False
    assert result.success is True


def test_a_failing_command_is_not_an_error() -> None:
    """A grep with no match exits non-zero: information, not a crash."""
    result = run_subprocess(["false"], timeout=5)
    assert result.exit_code == 1
    assert result.success is False
    assert result.timed_out is False


def test_stderr_is_kept_apart_from_stdout() -> None:
    result = run_subprocess(
        ["sh", "-c", "echo out; echo err >&2"], timeout=5
    )
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"


def test_a_command_that_runs_too_long_is_killed_and_flagged() -> None:
    result = run_subprocess(["sleep", "5"], timeout=0.3)
    assert result.timed_out is True
    assert result.exit_code == TIMEOUT_EXIT_CODE
    assert result.success is False


def test_a_killed_command_keeps_what_it_had_already_said() -> None:
    """The partial output is the only clue left about a hung command."""
    result = run_subprocess(
        ["sh", "-c", "echo early; sleep 5"], timeout=0.5
    )
    assert result.timed_out is True
    assert result.stdout.strip() == "early"
    # The notice names the command and the delay, for the logs.
    assert "was killed after 0.5s" in result.stderr


def test_undecodable_bytes_do_not_crash_the_decoding() -> None:
    r"""errors="replace": a byte cut in half must not raise."""
    result = run_subprocess(["sh", "-c", r"printf '\377'"], timeout=5)
    assert result.stdout == "�"
    assert result.success is True


def test_cwd_decides_where_the_command_runs(tmp_path: Path) -> None:
    result = run_subprocess(["pwd"], timeout=5, cwd=str(tmp_path))
    assert result.stdout.strip() == str(tmp_path)


def test_a_missing_program_is_left_to_the_caller() -> None:
    """Only the caller knows whether docker or the command was missing."""
    with pytest.raises(FileNotFoundError):
        run_subprocess(["nosuchprogram_xyz"], timeout=5)


def test_a_missing_cwd_raises_the_same_exception(tmp_path: Path) -> None:
    """Both causes arrive as FileNotFoundError; filename tells them apart."""
    missing = tmp_path / "absent"
    with pytest.raises(FileNotFoundError) as err:
        run_subprocess(["echo", "hi"], timeout=5, cwd=str(missing))
    assert err.value.filename == str(missing)


def test_stdin_is_closed_so_a_reader_gets_eof() -> None:
    """input=b"": `cat` must not eat the server's JSON-RPC pipe (B.4)."""
    result = run_subprocess(["cat"], timeout=5)
    assert result.stdout == ""
    assert result.success is True


def test_the_given_stdin_reaches_the_command() -> None:
    result = run_subprocess(["cat"], timeout=5, stdin="é\n".encode())
    assert result.stdout == "é\n"
