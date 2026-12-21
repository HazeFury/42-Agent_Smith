"""Tests for LocalRunner, the host-side twin of DockerManager.

The repository is a throwaway directory built by pytest's tmp_path; the
commands are real. What is checked is what LocalRunner adds on top of
run_subprocess: the working directory, the shell, and the parameters it
must accept to stay interchangeable with DockerManager.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from src.core.exceptions import AgentSmithException
from src.tools.local_runner import LocalRunner
from src.tools.process import TIMEOUT_EXIT_CODE


@pytest.fixture
def runner(tmp_path: Path) -> LocalRunner:
    """A runner on an empty throwaway repository."""
    return LocalRunner(str(tmp_path))


# --- exec_argv: no shell involved -------------------------------------


def test_exec_argv_returns_the_output_of_the_command(
    runner: LocalRunner,
) -> None:
    result = runner.exec_argv(["echo", "hi"])
    assert result.stdout == "hi\n"
    assert result.success is True


def test_exec_argv_passes_the_arguments_without_any_shell(
    runner: LocalRunner,
) -> None:
    """A `;` stays part of the argument instead of splitting it."""
    result = runner.exec_argv(["echo", "a; rm -rf /"])
    assert result.stdout == "a; rm -rf /\n"


def test_exec_argv_runs_in_the_testbed_by_default(
    runner: LocalRunner, tmp_path: Path
) -> None:
    result = runner.exec_argv(["pwd"])
    assert result.stdout.strip() == str(tmp_path)


def test_exec_argv_honours_a_custom_workdir(
    runner: LocalRunner, tmp_path: Path
) -> None:
    other = tmp_path / "sub"
    other.mkdir()
    result = runner.exec_argv(["pwd"], workdir=str(other))
    assert result.stdout.strip() == str(other)


def test_exec_argv_does_not_raise_on_a_failing_command(
    runner: LocalRunner,
) -> None:
    """A grep with no match exits non-zero: the caller wants to know."""
    result = runner.exec_argv(["false"])
    assert result.exit_code == 1
    assert result.success is False
    assert result.timed_out is False


def test_exec_argv_kills_a_command_that_runs_too_long(
    runner: LocalRunner,
) -> None:
    result = runner.exec_argv(["sleep", "5"], inner_timeout=0.3)
    assert result.timed_out is True
    assert result.exit_code == TIMEOUT_EXIT_CODE


def test_a_missing_program_becomes_a_business_exception(
    runner: LocalRunner,
) -> None:
    """FileNotFoundError is translated; no caller can recover from it."""
    with pytest.raises(AgentSmithException):
        runner.exec_argv(["nosuchprogram_xyz"])


# --- exec_shell: a shell, and no conda --------------------------------


def test_exec_shell_runs_the_command_through_a_shell(
    runner: LocalRunner,
) -> None:
    """`&&` only means something to a shell: proof bash is involved."""
    result = runner.exec_shell("echo a && echo b")
    assert result.stdout == "a\nb\n"
    assert result.success is True


def test_exec_shell_supports_a_pipe(runner: LocalRunner) -> None:
    result = runner.exec_shell("echo hello | tr a-z A-Z")
    assert result.stdout.strip() == "HELLO"


def test_exec_shell_runs_in_the_testbed_by_default(
    runner: LocalRunner, tmp_path: Path
) -> None:
    result = runner.exec_shell("pwd")
    assert result.stdout.strip() == str(tmp_path)


def test_exec_shell_honours_a_custom_workdir(
    runner: LocalRunner, tmp_path: Path
) -> None:
    other = tmp_path / "sub"
    other.mkdir()
    result = runner.exec_shell("pwd", workdir=str(other))
    assert result.stdout.strip() == str(other)


def test_exec_shell_keeps_stderr_apart_from_stdout(
    runner: LocalRunner,
) -> None:
    result = runner.exec_shell("echo out; echo err >&2")
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"


def test_exec_shell_does_not_raise_on_a_failing_command(
    runner: LocalRunner,
) -> None:
    result = runner.exec_shell("exit 3")
    assert result.exit_code == 3
    assert result.success is False
    assert result.timed_out is False


def test_exec_shell_passes_the_callers_delay_down(
    runner: LocalRunner,
) -> None:
    """The caller's delay must reach run_subprocess, not a default."""
    result = runner.exec_shell("sleep 5", inner_timeout=0.3)
    assert result.timed_out is True
    assert result.exit_code == TIMEOUT_EXIT_CODE


def test_exec_shell_accepts_use_conda_and_ignores_it(
    runner: LocalRunner,
) -> None:
    """There is no conda on the host: the parameter exists for symmetry."""
    result = runner.exec_shell("echo hi", use_conda=True)
    assert result.stdout.strip() == "hi"


def test_exec_shell_inherits_no_stdin(runner: LocalRunner) -> None:
    """input=b"": `cat` must not eat the server's JSON-RPC pipe (B.4)."""
    result = runner.exec_shell("cat")
    assert result.stdout == ""
    assert result.success is True


# --- interchangeable with DockerManager --------------------------------


def test_both_runners_accept_the_same_keyword_arguments(
    runner: LocalRunner,
) -> None:
    """The tools call either runner with the same names, or they break."""
    from src.tools.docker_manager import DockerManager

    for method in ("exec_argv", "exec_shell", "copy_in"):
        local = getattr(LocalRunner, method).__code__
        docker = getattr(DockerManager, method).__code__
        names = local.co_varnames[:local.co_argcount]
        assert names == docker.co_varnames[:docker.co_argcount], method


def test_a_missing_program_is_named_in_the_error(
    runner: LocalRunner, tmp_path: Path
) -> None:
    with pytest.raises(AgentSmithException) as err:
        runner.exec_argv(["nosuchprogram_xyz"])
    assert "nosuchprogram_xyz does not exist" in str(err.value)
    assert str(tmp_path) in str(err.value)


def test_a_missing_workdir_is_named_instead_of_the_program(
    runner: LocalRunner, tmp_path: Path
) -> None:
    """`echo` exists: the error must blame the directory, not the program."""
    missing = tmp_path / "absent"
    with pytest.raises(AgentSmithException) as err:
        runner.exec_argv(["echo", "hi"], workdir=str(missing))
    assert f"{missing} does not exist" in str(err.value)


# --- copy_in: the host has no container to cross ----------------------


def test_copy_in_writes_the_content_at_the_destination(
    runner: LocalRunner, tmp_path: Path
) -> None:
    source = tmp_path / "eval.sh"
    source.write_text("echo hi\n")
    destination = tmp_path / "repo" / "eval.sh"
    destination.parent.mkdir()

    runner.copy_in(source, str(destination))

    assert destination.read_text() == "echo hi\n"
    assert source.exists(), "copy_in copies, it does not move"


def test_copy_in_overwrites_an_existing_file(
    runner: LocalRunner, tmp_path: Path
) -> None:
    """An edited file replaces the old one, with nothing of it left."""
    source = tmp_path / "new.py"
    source.write_text("new\n")
    destination = tmp_path / "old.py"
    destination.write_text("much longer previous content\n")

    runner.copy_in(source, str(destination))

    assert destination.read_text() == "new\n"


def test_copy_in_keeps_the_executable_bit(
    runner: LocalRunner, tmp_path: Path
) -> None:
    """The eval_script is copied in to be run: chmod +x must survive."""
    source = tmp_path / "eval.sh"
    source.write_text("echo hi\n")
    source.chmod(0o755)
    destination = tmp_path / "copied.sh"

    runner.copy_in(source, str(destination))

    assert os.access(destination, os.X_OK)


def test_a_missing_source_raises_instead_of_failing_silently(
    runner: LocalRunner, tmp_path: Path
) -> None:
    """DockerManager.copy_in raises here too: both must agree."""
    missing = tmp_path / "absent.sh"
    with pytest.raises(AgentSmithException) as err:
        runner.copy_in(missing, str(tmp_path / "destination.sh"))
    assert str(missing) in str(err.value)


def test_a_missing_destination_directory_raises(
    runner: LocalRunner, tmp_path: Path
) -> None:
    source = tmp_path / "eval.sh"
    source.write_text("echo hi\n")
    destination = tmp_path / "absent" / "eval.sh"

    with pytest.raises(AgentSmithException) as err:
        runner.copy_in(source, str(destination))
    assert str(destination) in str(err.value)


def test_copying_a_file_onto_itself_raises(
    runner: LocalRunner, tmp_path: Path
) -> None:
    """shutil.SameFileError is an OSError: it must not escape untouched."""
    source = tmp_path / "eval.sh"
    source.write_text("echo hi\n")

    with pytest.raises(AgentSmithException):
        runner.copy_in(source, str(source))
    assert source.read_text() == "echo hi\n"
