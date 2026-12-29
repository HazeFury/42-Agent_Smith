"""Tests for the tools that read and list files (file_tools.py).

They use a real LocalRunner on a temporary repository.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.exceptions import ToolError
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import EXCLUDED_DIRS
from src.tools.swebench_tools.file_tools import (
    MAX_LINES_TO_READ,
    list_files,
    read_file,
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A small repository, with the noise the tools must leave out."""
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "src" / "a.py").write_text("x\n")
    (tmp_path / "src" / "b.py").write_text("x\n")
    (tmp_path / "tests" / "t.py").write_text("x\n")
    (tmp_path / "README.md").write_text("x\n")
    for excluded in EXCLUDED_DIRS:
        (tmp_path / excluded).mkdir()
        (tmp_path / excluded / "noise.py").write_text("x\n")
    return tmp_path


@pytest.fixture
def runner(repo: Path) -> LocalRunner:
    return LocalRunner(str(repo))


def _lines(output: str) -> list[str]:
    return output.splitlines()


def test_list_files_returns_real_absolute_paths(
    runner: LocalRunner, repo: Path
) -> None:
    """Paths that exist where the tool runs, wherever the root is."""
    output = list_files(runner, runner.testbed_path, "/testbed", "*.py")
    assert _lines(output) == [
        f"{repo}/src/a.py",
        f"{repo}/src/b.py",
        f"{repo}/tests/t.py",
    ]


def test_list_files_sorts_so_that_two_calls_can_be_compared(
    runner: LocalRunner,
) -> None:
    """The order of ``find`` changes when files are added."""
    output = list_files(runner, runner.testbed_path, "/testbed", "*.py")
    assert _lines(output) == sorted(_lines(output))


def test_list_files_honours_the_pattern(runner: LocalRunner) -> None:
    output = list_files(runner, runner.testbed_path, "/testbed", "*.py")
    assert "README.md" not in output


def test_list_files_without_a_pattern_takes_everything(
    runner: LocalRunner,
) -> None:
    output = list_files(runner, runner.testbed_path, "/testbed")
    assert f"{runner.testbed_path}/README.md" in _lines(output)


@pytest.mark.parametrize("excluded", EXCLUDED_DIRS)
def test_list_files_leaves_out_the_noisy_directories(
    runner: LocalRunner, excluded: str
) -> None:
    output = list_files(runner, runner.testbed_path, "/testbed")
    assert excluded not in output


def test_list_files_lists_files_only(runner: LocalRunner) -> None:
    """`-type f`: the subject says list files, not directories."""
    output = list_files(runner, runner.testbed_path, "/testbed")
    assert f"{runner.testbed_path}/src" not in _lines(output)


def test_list_files_searches_sub_directories(runner: LocalRunner) -> None:
    output = list_files(runner, runner.testbed_path, "/testbed", "*.py")
    assert f"{runner.testbed_path}/tests/t.py" in _lines(output)


def test_list_files_can_start_from_a_sub_directory(
    runner: LocalRunner,
) -> None:
    output = list_files(runner, runner.testbed_path, "/testbed/src", "*.py")
    assert _lines(output) == [
        f"{runner.testbed_path}/src/a.py",
        f"{runner.testbed_path}/src/b.py",
    ]


def test_list_files_handles_a_name_with_a_space(
    runner: LocalRunner, repo: Path
) -> None:
    """exec_argv passes arguments as a list: no shell splits them."""
    (repo / "src" / "my dir").mkdir()
    (repo / "src" / "my dir" / "c.py").write_text("x\n")
    output = list_files(runner, runner.testbed_path, "/testbed", "*.py")
    assert f"{repo}/src/my dir/c.py" in _lines(output)


def test_list_files_says_so_when_nothing_matches(
    runner: LocalRunner,
) -> None:
    """An empty answer could pass for a broken tool; a sentence cannot."""
    output = list_files(runner, runner.testbed_path, "/testbed", "*.rs")
    assert "*.rs" in output
    assert output.strip() != ""


def test_list_files_cuts_a_long_list_and_says_how_much(
    runner: LocalRunner, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "src.tools.swebench_tools.file_tools.MAX_LINES_TO_LIST", 2
    )
    output = list_files(runner, runner.testbed_path, "/testbed", "*.py")
    assert "[Truncated: showing 2 of 3 lines]" in output


def test_list_files_refuses_a_directory_outside_the_repository(
    runner: LocalRunner,
) -> None:
    with pytest.raises(ToolError):
        list_files(runner, runner.testbed_path, "/etc")


def test_list_files_refuses_a_directory_that_does_not_exist(
    runner: LocalRunner,
) -> None:
    """The message must not show the host path to the model."""
    with pytest.raises(ToolError) as err:
        list_files(runner, runner.testbed_path, "/testbed/nope")
    assert runner.testbed_path not in str(err.value)


@pytest.fixture
def indented(repo: Path) -> Path:
    """A file whose indentation must survive the trip."""
    path = repo / "src" / "deep.py"
    path.write_text("def f():\n    if x:\n        return 1\n    return 0\n")
    return path


def test_read_file_numbers_the_lines_as_the_subject_asks(
    runner: LocalRunner, indented: Path
) -> None:
    """Format imposed by V.5.1: "<line_number>: <line_content>"."""
    output = read_file(
        runner, runner.testbed_path, "/testbed/src/deep.py", 1, 2
    )
    assert _lines(output) == ["1: def f():", "2:     if x:"]


def test_read_file_keeps_the_indentation(
    runner: LocalRunner, indented: Path
) -> None:
    """Wrong indentation makes the model propose edits that fail."""
    output = read_file(
        runner, runner.testbed_path, "/testbed/src/deep.py", 3, 3
    )
    assert output == "3:         return 1"


def test_read_file_numbers_from_the_file_not_the_extract(
    runner: LocalRunner, indented: Path
) -> None:
    """So that the model can come back to the same place later."""
    output = read_file(
        runner, runner.testbed_path, "/testbed/src/deep.py", 3, 4
    )
    assert _lines(output)[0].startswith("3: ")


def test_read_file_takes_a_relative_path_too(
    runner: LocalRunner, indented: Path
) -> None:
    output = read_file(runner, runner.testbed_path, "src/deep.py", 1, 1)
    assert output == "1: def f():"


def test_read_file_stops_at_the_end_of_a_short_file(
    runner: LocalRunner, indented: Path
) -> None:
    """Asking beyond the end is not an error: fewer lines come back."""
    output = read_file(
        runner, runner.testbed_path, "/testbed/src/deep.py", 3, 99
    )
    assert _lines(output) == ["3:         return 1", "4:     return 0"]


def test_read_file_says_so_when_the_file_ends_before_the_range(
    runner: LocalRunner, indented: Path
) -> None:
    """A model that got nothing asked for the same lines 12 times."""
    output = read_file(
        runner, runner.testbed_path, "/testbed/src/deep.py", 50, 99
    )
    assert output == (
        "/testbed/src/deep.py has no line 50: the file is shorter."
    )


def test_read_file_still_shows_a_blank_line(
    runner: LocalRunner, repo: Path
) -> None:
    """A blank line is a line: it must not be taken for the end."""
    (repo / "blank.py").write_text("x\n\ny\n")
    assert read_file(runner, runner.testbed_path, "blank.py", 2, 2) == "2: "


def test_read_file_refuses_a_start_line_below_one(
    runner: LocalRunner, indented: Path
) -> None:
    with pytest.raises(ToolError):
        read_file(runner, runner.testbed_path, "/testbed/src/deep.py", 0, 2)


def test_read_file_refuses_an_end_before_the_start(
    runner: LocalRunner, indented: Path
) -> None:
    with pytest.raises(ToolError):
        read_file(runner, runner.testbed_path, "/testbed/src/deep.py", 5, 2)


def test_read_file_accepts_exactly_the_maximum_range(
    runner: LocalRunner, indented: Path
) -> None:
    """The range is inclusive: 1..200 is 200 lines, not 201."""
    read_file(
        runner,
        runner.testbed_path,
        "/testbed/src/deep.py",
        1,
        MAX_LINES_TO_READ,
    )


def test_read_file_refuses_one_line_more_than_the_maximum(
    runner: LocalRunner, indented: Path
) -> None:
    with pytest.raises(ToolError) as err:
        read_file(
            runner,
            runner.testbed_path,
            "/testbed/src/deep.py",
            1,
            MAX_LINES_TO_READ + 1,
        )
    assert str(MAX_LINES_TO_READ + 1) in str(err.value)


def test_read_file_refuses_a_file_outside_the_repository(
    runner: LocalRunner,
) -> None:
    with pytest.raises(ToolError):
        read_file(runner, runner.testbed_path, "/etc/passwd", 1, 3)


def test_read_file_hides_the_host_path_when_the_file_is_missing(
    runner: LocalRunner,
) -> None:
    """The error of ``sed`` shows the real path: the LLM must not see it."""
    with pytest.raises(ToolError) as err:
        read_file(runner, runner.testbed_path, "/testbed/nope.py", 1, 3)
    assert runner.testbed_path not in str(err.value)
    assert "/testbed/nope.py" in str(err.value)
