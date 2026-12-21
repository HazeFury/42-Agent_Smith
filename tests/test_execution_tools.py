"""Tests for the tools that change the repository (execution_tools.py).

A real LocalRunner on a throwaway repository: the tools only need cat,
python3 and a copy, all of which the host has.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.exceptions import ToolError
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.execution_tools import edit_file


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with a Python file and a file that is not Python."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mail.py").write_text(
        "def validate(x):\n"
        "    return x\n"
        "\n"
        "\n"
        "def other(x):\n"
        "    return x\n"
    )
    (tmp_path / "docs.rst").write_text("Title\n=====\n\nSome text.\n")
    return tmp_path


@pytest.fixture
def runner(repo: Path) -> LocalRunner:
    return LocalRunner(str(repo))


def _content(repo: Path, name: str = "src/mail.py") -> str:
    return (repo / name).read_text()


# --- the edit itself -------------------------------------------------


def test_the_text_is_replaced_in_the_file(
    runner: LocalRunner,
    repo: Path,
) -> None:
    edit_file(
        runner, str(repo), "/testbed/src/mail.py",
        "def validate(x):", "def validate(x, strict):",
    )

    assert "def validate(x, strict):" in _content(repo)
    assert "def validate(x):" not in _content(repo)


def test_only_the_asked_text_changes(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The rest of the file must come back byte for byte."""
    edit_file(
        runner, str(repo), "/testbed/src/mail.py",
        "def validate(x):", "def validate(y):",
    )

    assert _content(repo) == (
        "def validate(y):\n"
        "    return x\n"
        "\n"
        "\n"
        "def other(x):\n"
        "    return x\n"
    )


def test_an_empty_new_str_deletes_the_text(
    runner: LocalRunner,
    repo: Path,
) -> None:
    edit_file(
        runner, str(repo), "/testbed/src/mail.py",
        "\n\ndef other(x):\n    return x\n", "",
    )

    assert "other" not in _content(repo)
    assert "def validate(x):" in _content(repo)


def test_a_multiline_new_str_is_written_as_it_is(
    runner: LocalRunner,
    repo: Path,
) -> None:
    edit_file(
        runner, str(repo), "/testbed/src/mail.py",
        "    return x\n\n",
        "    if x is None:\n        raise ValueError\n    return x\n\n",
    )

    assert "    if x is None:\n        raise ValueError\n" in _content(repo)


def test_the_indentation_is_kept_to_the_byte(
    runner: LocalRunner,
    tmp_path: Path,
) -> None:
    """A tab is not spaces: the file must come back unchanged."""
    (tmp_path / "tabbed.py").write_text("def f():\n\treturn 1\n")

    edit_file(
        LocalRunner(str(tmp_path)), str(tmp_path), "/testbed/tabbed.py",
        "return 1", "return 2",
    )

    assert (tmp_path / "tabbed.py").read_text() == "def f():\n\treturn 2\n"


@pytest.mark.parametrize(
    "special",
    ["a.b", "f(x)", "cost$", "path\\n", "a[0]", "x|y", "^start"],
)
def test_the_text_is_matched_literally_not_as_a_pattern(
    runner: LocalRunner,
    tmp_path: Path,
    special: str,
) -> None:
    """What str.replace buys over sed: these are characters, not a
    regular expression."""
    # In a comment: whatever the characters, the file stays valid
    # Python, and they are written literally, not re-escaped.
    (tmp_path / "m.py").write_text(f"# {special}\nvalue = 1\n")

    edit_file(
        LocalRunner(str(tmp_path)), str(tmp_path), "/testbed/m.py",
        special, "replaced",
    )

    assert "replaced" in (tmp_path / "m.py").read_text()


# --- the occurrence must be unique -----------------------------------


def test_a_text_that_is_absent_is_refused(
    runner: LocalRunner,
    repo: Path,
) -> None:
    before = _content(repo)

    with pytest.raises(ToolError) as err:
        edit_file(
            runner, str(repo), "/testbed/src/mail.py", "absent text", "x"
        )

    assert "is not in" in str(err.value)
    assert _content(repo) == before


def test_a_text_that_appears_twice_is_refused_and_says_how_many(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """Editing the first one would change code that was never read."""
    before = _content(repo)

    with pytest.raises(ToolError) as err:
        edit_file(
            runner, str(repo), "/testbed/src/mail.py",
            "    return x\n", "    return 0\n",
        )

    assert "appears 2 times" in str(err.value)
    assert _content(repo) == before


def test_the_refusal_shows_the_invisible_characters(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """!r in the message: a trailing space is the usual cause of a miss,
    and the model cannot see it otherwise."""
    with pytest.raises(ToolError) as err:
        edit_file(
            runner, str(repo), "/testbed/src/mail.py", "return x \n", "x"
        )

    assert "'return x \\n'" in str(err.value)


# --- the path is checked, because this tool writes --------------------


@pytest.mark.parametrize(
    "escaping",
    ["/etc/passwd", "/testbed/../outside.py", "../../outside.py"],
)
def test_a_path_outside_the_repository_is_refused(
    runner: LocalRunner,
    repo: Path,
    escaping: str,
) -> None:
    with pytest.raises(ToolError):
        edit_file(runner, str(repo), escaping, "anything", "x")


def test_a_refused_path_writes_nothing(
    runner: LocalRunner,
    repo: Path,
    tmp_path: Path,
) -> None:
    """The only tool of the nine that can destroy something."""
    outside = tmp_path.parent / "outside.py"
    outside.write_text("untouched\n")

    with pytest.raises(ToolError):
        edit_file(
            runner, str(repo), "/testbed/../outside.py", "untouched", "x"
        )

    assert outside.read_text() == "untouched\n"


def test_a_missing_file_is_refused(
    runner: LocalRunner,
    repo: Path,
) -> None:
    with pytest.raises(ToolError) as err:
        edit_file(runner, str(repo), "/testbed/nope.py", "a", "b")

    assert "Could not read" in str(err.value)


def test_the_host_path_never_leaks_in_a_refusal(
    runner: LocalRunner,
    repo: Path,
) -> None:
    with pytest.raises(ToolError) as err:
        edit_file(runner, str(repo), "/testbed/nope.py", "a", "b")

    assert str(repo) not in str(err.value)


# --- the syntax check ------------------------------------------------


def test_a_good_edit_says_so_and_nothing_more(
    runner: LocalRunner,
    repo: Path,
) -> None:
    output = edit_file(
        runner, str(repo), "/testbed/src/mail.py",
        "return x\n\n", "return x + 1\n\n",
    )

    assert output == "Edited /testbed/src/mail.py."


def test_a_broken_edit_is_reported_with_its_line(
    runner: LocalRunner,
    repo: Path,
) -> None:
    output = edit_file(
        runner, str(repo), "/testbed/src/mail.py",
        "    return x\n\n\n", "    return x +\n\n\n",
    )

    assert "SyntaxError" in output
    assert "line 2" in output
    assert "another edit_file" in output


def test_a_broken_edit_keeps_the_change(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """Said, not undone: the model repairs with a second call, and
    telling it nothing happened would send it round in circles."""
    edit_file(
        runner, str(repo), "/testbed/src/mail.py",
        "    return x\n\n\n", "    return x +\n\n\n",
    )

    assert "return x +\n" in _content(repo)


def test_a_file_that_is_not_python_is_not_parsed(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """A valid .rst does not parse as Python, and the model must not be
    sent to fix an error it did not make."""
    output = edit_file(
        runner, str(repo), "/testbed/docs.rst", "Title", "Titre"
    )

    assert output == "Edited /testbed/docs.rst."
    assert "Titre" in _content(repo, "docs.rst")


def test_the_check_parses_and_does_not_run_the_file(
    runner: LocalRunner,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """ast.parse reads the code; import would obey it."""
    (tmp_path / "loud.py").write_text("print('RAN')\nvalue = 1\n")

    edit_file(
        LocalRunner(str(tmp_path)), str(tmp_path), "/testbed/loud.py",
        "value = 1", "value = 2",
    )

    assert "RAN" not in capfd.readouterr().out
