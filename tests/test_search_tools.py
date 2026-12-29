"""Tests for the code search tools (swebench_tools/search_tools.py).

A real LocalRunner on a throwaway repository: grep is everywhere, and
each test takes milliseconds. Note that no shell is involved, so the
grep used is /usr/bin/grep, the same GNU grep the SWE-bench images
ship, not whatever the user's shell aliases.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.exceptions import ToolError
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.common import EXCLUDED_DIRS
from src.tools.swebench_tools.search_tools import (
    search_code,
    search_function_or_class_definition_in_code as search_definition,
)
from src.tools.swebench_tools.search_tools import find_references


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A small repository, with the noise the search must leave out."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mail.py").write_text(
        'def validate_email(m):\n'
        '    return True\n'
        '\n'
        'x = validate_email("a")\n'
    )
    (tmp_path / "src" / "user.py").write_text(
        "from mail import validate_email\n"
    )
    (tmp_path / "README.md").write_text("validate_email is documented\n")
    for excluded in EXCLUDED_DIRS:
        (tmp_path / excluded).mkdir()
        (tmp_path / excluded / "noise.py").write_text("validate_email\n")
    return tmp_path


@pytest.fixture
def runner(repo: Path) -> LocalRunner:
    return LocalRunner(str(repo))


def _lines(output: str) -> list[str]:
    return output.splitlines()


def test_search_code_follows_the_format_the_subject_asks(
    runner: LocalRunner,
) -> None:
    """V.5.2: "<path>:<line_number> <line_content>", path first."""
    output = search_code(runner, runner.testbed_path, "validate_email", "*.py")
    assert (
        f"{runner.testbed_path}/src/mail.py:1 def validate_email(m):"
        in _lines(output)
    )


def test_search_code_returns_paths_that_exist(
    runner: LocalRunner,
) -> None:
    """Absolute and real: the grader may open what it is given."""
    output = search_code(runner, runner.testbed_path, "validate_email", "*.py")
    paths = [Path(line.split(":")[0]) for line in _lines(output)]
    assert paths
    assert all(path.is_absolute() and path.is_file() for path in paths)


def test_search_code_searches_the_whole_repository(
    runner: LocalRunner,
) -> None:
    """file_pattern says which files, not one file: several can match."""
    output = search_code(runner, runner.testbed_path, "validate_email", "*.py")
    paths = {line.split(":")[0] for line in _lines(output)}
    assert paths == {
        f"{runner.testbed_path}/src/mail.py",
        f"{runner.testbed_path}/src/user.py",
    }


def test_search_code_reports_every_line_of_a_file(
    runner: LocalRunner,
) -> None:
    output = search_code(runner, runner.testbed_path, "validate_email", "*.py")
    mail = [li for li in _lines(output) if "/src/mail.py:" in li]
    assert len(mail) == 2


def test_search_code_honours_the_file_pattern(runner: LocalRunner) -> None:
    output = search_code(runner, runner.testbed_path, "validate_email", "*.py")
    assert "README.md" not in output


def test_search_code_without_a_file_pattern_looks_everywhere(
    runner: LocalRunner,
) -> None:
    output = search_code(runner, runner.testbed_path, "validate_email")
    assert (
        f"{runner.testbed_path}/README.md:1 validate_email is documented"
        in _lines(output)
    )


@pytest.mark.parametrize("excluded", EXCLUDED_DIRS)
def test_search_code_leaves_out_the_noisy_directories(
    runner: LocalRunner, excluded: str
) -> None:
    output = search_code(runner, runner.testbed_path, "validate_email")
    assert excluded not in output


def test_search_code_takes_the_pattern_as_a_regular_expression(
    runner: LocalRunner,
) -> None:
    """Unlike file_pattern, which is a file name pattern."""
    output = search_code(runner, runner.testbed_path, "^def ", "*.py")
    assert _lines(output) == [
        f"{runner.testbed_path}/src/mail.py:1 def validate_email(m):"]


def test_search_code_keeps_the_colons_of_the_content(
    runner: LocalRunner, repo: Path
) -> None:
    """maxsplit=2: only the first two colons separate the fields."""
    (repo / "src" / "d.py").write_text('d = {"a": 1, "b": 2}\n')
    output = search_code(runner, runner.testbed_path, "a.: 1", "*.py")
    assert output == f'{repo}/src/d.py:1 d = {{"a": 1, "b": 2}}'


def test_search_code_keeps_the_indentation_of_the_line(
    runner: LocalRunner,
) -> None:
    output = search_code(runner, runner.testbed_path, "return True", "*.py")
    assert output == f"{runner.testbed_path}/src/mail.py:2     return True"


# A path as file_pattern. grep --include only compares file names, so a
# path never matched and the agent was told "No match" about a file that
# did hold the text: 18 turns out of 30 lost on a real run.
@pytest.mark.parametrize("path", [
    "src/mail.py",
    "/testbed/src/mail.py",
    "./src/mail.py",
])
def test_search_code_accepts_the_path_of_a_file(
    runner: LocalRunner, path: str
) -> None:
    output = search_code(
        runner, runner.testbed_path, "validate_email", path)
    assert _lines(output) == [
        f"{runner.testbed_path}/src/mail.py:1 def validate_email(m):",
        f'{runner.testbed_path}/src/mail.py:4 x = validate_email("a")',
    ]


@pytest.mark.parametrize("path", [
    "src/", "/testbed/src", "src/*.py", "src/**/*.py", "/testbed/src/**"])
def test_search_code_accepts_the_path_of_a_directory(
    runner: LocalRunner, path: str
) -> None:
    output = search_code(
        runner, runner.testbed_path, "validate_email", path)
    assert f"{runner.testbed_path}/src/mail.py:1" in output
    assert f"{runner.testbed_path}/src/user.py:1" in output
    assert "README.md" not in output


def test_search_code_keeps_the_file_name_pattern_after_a_directory(
    runner: LocalRunner,
) -> None:
    output = search_code(
        runner, runner.testbed_path, "validate_email", "src/u*.py")
    assert _lines(output) == [
        f"{runner.testbed_path}/src/user.py:1 from mail import validate_email"]


def test_search_code_accepts_a_pattern_that_starts_with_two_stars(
    runner: LocalRunner,
) -> None:
    output = search_code(
        runner, runner.testbed_path, "validate_email", "**/*.md")
    assert _lines(output) == [
        f"{runner.testbed_path}/README.md:1 validate_email is documented"]


def test_search_code_says_when_the_path_does_not_exist(
    runner: LocalRunner,
) -> None:
    """Not "No match": the model would believe the text is absent."""
    with pytest.raises(ToolError, match="src/gone.py does not exist"):
        search_code(
            runner, runner.testbed_path, "validate_email", "src/gone.py")


def test_search_code_refuses_a_path_outside_the_repository(
    runner: LocalRunner,
) -> None:
    with pytest.raises(ToolError, match="outside the repository"):
        search_code(runner, runner.testbed_path, "root", "/etc/passwd")


def test_search_code_says_so_when_nothing_matches(
    runner: LocalRunner,
) -> None:
    """grep exits 1 with no match: an answer, not a failure."""
    output = search_code(runner, runner.testbed_path, "nowhere_xyz", "*.py")
    assert "nowhere_xyz" in output
    assert output.strip() != ""


def test_search_code_says_so_when_no_file_matches_the_pattern(
    runner: LocalRunner,
) -> None:
    output = search_code(runner, runner.testbed_path, "validate_email", "*.rs")
    assert "*.rs" in output


def test_a_pattern_starting_with_a_dash_is_a_pattern(
    runner: LocalRunner, repo: Path
) -> None:
    """-e: otherwise grep would read it as one of its own options."""
    (repo / "src" / "flag.py").write_text("opt = '-m'\n")
    output = search_code(runner, runner.testbed_path, "-m", "*.py")
    assert f"{repo}/src/flag.py:1 opt = '-m'" in _lines(output)


def test_search_code_refuses_a_broken_regular_expression(
    runner: LocalRunner,
) -> None:
    """grep exits 2: the search could not run at all."""
    with pytest.raises(ToolError):
        search_code(runner, runner.testbed_path, "a[", "*.py")


def test_search_code_cuts_a_long_output_and_says_how_much(
    runner: LocalRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "src.tools.swebench_tools.search_tools.MAX_LINES_TO_SEARCH", 1
    )
    output = search_code(runner, runner.testbed_path, "validate_email", "*.py")
    assert "[Truncated: showing 1 of 3 lines]" in output


# --- search_function_or_class_definition_in_code ---------------------


@pytest.fixture
def defs_repo(tmp_path: Path) -> Path:
    """A repository holding every shape a definition can take.

    The line numbers are asserted on below, so adding a line here means
    fixing the tests that name one.
    """
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text(
        "def validate(x):\n"                       # 1  a definition
        "    return x\n"                           # 2
        "\n"                                       # 3
        "\n"                                       # 4
        "class Validator:\n"                       # 5  a definition
        "    def validate(self, x):\n"             # 6  indented
        "        return x\n"                       # 7
        "\n"                                       # 8
        "    async def validate_async(self, x):\n"  # 9  async
        "        return x\n"                       # 10
        "\n"                                       # 11
        "\n"                                       # 12
        "@decorator\n"                             # 13 not the match
        "def validate_decorated(x):\n"             # 14 the match
        "    return x\n"                           # 15
        "\n"                                       # 16
        "\n"                                       # 17
        "validate_alias = validate\n"              # 18 noise
        "result = validate(1)\n"                   # 19 noise
        "# def validate commented out\n"           # 20 noise
    )
    # A definition is looked for in Python files only.
    (tmp_path / "README.md").write_text("def validate(x) in the docs\n")
    for excluded in EXCLUDED_DIRS:
        (tmp_path / excluded).mkdir()
        (tmp_path / excluded / "noise.py").write_text("def validate(x):\n")
    return tmp_path


@pytest.fixture
def defs_runner(defs_repo: Path) -> LocalRunner:
    return LocalRunner(str(defs_repo))


def test_a_definition_is_found_in_the_format_the_subject_asks(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    output = search_definition(defs_runner, str(defs_repo), "Validator")

    assert output == f"{defs_repo}/src/m.py:5 class Validator:"


def test_a_function_and_a_method_of_the_same_name_are_both_found(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert _lines(output) == [
        f"{defs_repo}/src/m.py:1 def validate(x):",
        f"{defs_repo}/src/m.py:6     def validate(self, x):",
    ]


def test_an_indented_definition_keeps_its_indentation(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    """The model counts on it to see which class a method belongs to."""
    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert f"{defs_repo}/src/m.py:6     def validate(self, x):" in output


def test_an_async_definition_is_found(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    """Without "(async )?" in the pattern every coroutine is missed."""
    output = search_definition(
        defs_runner, str(defs_repo), "validate_async"
    )

    assert output == (
        f"{defs_repo}/src/m.py:9     async def validate_async(self, x):"
    )


def test_a_decorated_definition_gives_the_def_line_not_the_decorator(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    output = search_definition(
        defs_runner, str(defs_repo), "validate_decorated"
    )

    assert output == f"{defs_repo}/src/m.py:14 def validate_decorated(x):"
    assert "@decorator" not in output


def test_a_longer_name_that_starts_the_same_is_not_a_definition(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    """What the word boundary buys: searching "get" would otherwise
    return every getter of the repository."""
    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert "validate_async" not in output
    assert "validate_decorated" not in output


@pytest.mark.parametrize(
    "noise",
    ["validate_alias = validate", "result = validate(1)", "# def validate"],
)
def test_an_assignment_a_call_or_a_comment_is_not_a_definition(
    defs_runner: LocalRunner,
    defs_repo: Path,
    noise: str,
) -> None:
    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert noise not in output


def test_a_definition_outside_a_python_file_is_not_returned(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert "README.md" not in output


@pytest.mark.parametrize("excluded", sorted(EXCLUDED_DIRS))
def test_the_excluded_directories_are_left_out(
    defs_runner: LocalRunner,
    defs_repo: Path,
    excluded: str,
) -> None:
    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert excluded not in output


def test_a_name_defined_nowhere_gets_a_sentence_not_an_error(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    """A dependency's name is the usual cause, and the model is told."""
    output = search_definition(defs_runner, str(defs_repo), "absent_name")

    assert "No definition of absent_name found" in output
    assert "search_code" in output


@pytest.mark.parametrize(
    "not_a_name",
    ["foo.bar", "a[", "a*", "validate()", "mon nom", "2nom", "", "-v"],
)
def test_a_pattern_or_a_path_is_refused_as_a_name(
    defs_runner: LocalRunner,
    defs_repo: Path,
    not_a_name: str,
) -> None:
    """The name goes into a regular expression, so a pattern would
    either match too much or make grep fail with a wrong message."""
    with pytest.raises(ToolError) as err:
        search_definition(defs_runner, str(defs_repo), not_a_name)

    assert "is not a function or class name" in str(err.value)


def test_the_host_path_never_leaks_when_a_name_is_refused(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    with pytest.raises(ToolError) as err:
        search_definition(defs_runner, str(defs_repo), "foo.bar")

    assert str(defs_repo) not in str(err.value)


def test_the_pattern_is_read_as_an_extended_regular_expression(
    defs_runner: LocalRunner,
    defs_repo: Path,
) -> None:
    """Guards --extended-regexp. Dropped, grep takes "(def|class)"
    literally, finds nothing ever, and says so with exit code 1: every
    search would answer "No definition found" and nothing would warn.
    """
    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert len(_lines(output)) >= 2


def test_a_long_output_is_cut_and_says_how_much(
    defs_runner: LocalRunner,
    defs_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "src.tools.swebench_tools.search_tools.MAX_LINES_TO_SEARCH", 1
    )

    output = search_definition(defs_runner, str(defs_repo), "validate")

    assert "[Truncated: showing 1 of 2 lines]" in output


# --- find_references -------------------------------------------------


@pytest.fixture
def refs_repo(tmp_path: Path) -> Path:
    """A repository where a name is defined twice and used in many ways.

    The line numbers are asserted on below, so adding a line here means
    fixing the tests that name one.
    """
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mail.py").write_text(
        "def validate(x):\n"                  # 1  the definition
        "    return x\n"                      # 2
        "\n"                                  # 3
        "\n"                                  # 4
        "class Validator:\n"                  # 5
        "    def validate(self, x):\n"        # 6  an override
        "        return validate(x)\n"        # 7  a use
    )
    (tmp_path / "src" / "user.py").write_text(
        "from mail import validate\n"         # 1  an import
        "\n"                                  # 2
        "result = validate(1)\n"              # 3  a call
        "other = validate_email(2)\n"         # 4  a longer name
        'text = "validate"\n'                 # 5  a string
        "# validate is called above\n"        # 6  a comment
    )
    # Uses are looked for in Python files only.
    (tmp_path / "README.md").write_text("validate is documented\n")
    for excluded in EXCLUDED_DIRS:
        (tmp_path / excluded).mkdir()
        (tmp_path / excluded / "noise.py").write_text("validate(1)\n")
    return tmp_path


@pytest.fixture
def refs_runner(refs_repo: Path) -> LocalRunner:
    return LocalRunner(str(refs_repo))


def test_a_use_is_returned_in_the_format_the_subject_asks(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert f"{refs_repo}/src/user.py:3 result = validate(1)" in output


def test_the_definition_the_caller_points_at_is_left_out(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    """A definition is not a use of itself, and find_references would
    otherwise answer the same thing as the definition search."""
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert f"{refs_repo}/src/mail.py:1 " not in output
    assert "def validate(x):" not in output


def test_a_same_named_definition_elsewhere_is_kept(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    """Usually an override: changing the one above breaks it, so it is
    the most useful line of the answer, not noise."""
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert f"{refs_repo}/src/mail.py:6     def validate(self, x):" in output


def test_an_import_is_a_use(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    """Renaming the symbol breaks the import line too."""
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert f"{refs_repo}/src/user.py:1 from mail import validate" in output


def test_a_use_inside_a_method_is_found(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert f"{refs_repo}/src/mail.py:7         return validate(x)" in output


def test_a_longer_name_that_starts_the_same_is_not_a_use(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    """What the word boundary buys."""
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert "validate_email" not in output


@pytest.mark.parametrize(
    "text_not_code",
    ['text = "validate"', "# validate is called above"],
)
def test_a_string_or_a_comment_is_returned_too(
    refs_runner: LocalRunner,
    refs_repo: Path,
    text_not_code: str,
) -> None:
    """Not a wish but a limit, asserted so that it stays known: grep
    cannot tell code from text, and filtering half of these cases would
    be worse than saying so in the docstring."""
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert text_not_code in output


def test_a_use_outside_a_python_file_is_not_returned(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert "README.md" not in output


@pytest.mark.parametrize("excluded", sorted(EXCLUDED_DIRS))
def test_the_excluded_directories_are_left_out_of_the_uses(
    refs_runner: LocalRunner,
    refs_repo: Path,
    excluded: str,
) -> None:
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 1
    )

    assert excluded not in output


@pytest.mark.parametrize(
    "filepath",
    ["/testbed/src/mail.py", "src/mail.py", "/testbed/src/../src/mail.py"],
)
def test_the_definition_is_recognised_however_its_path_is_written(
    refs_runner: LocalRunner,
    refs_repo: Path,
    filepath: str,
) -> None:
    """resolve_path normalises every form into the one the matches are
    written in."""
    output = find_references(
        refs_runner, str(refs_repo), "validate", filepath, 1
    )

    assert f"{refs_repo}/src/mail.py:1 " not in output


@pytest.mark.parametrize(
    "escaping",
    ["/etc/passwd", "/testbed/../etc/passwd", "../../etc/passwd"],
)
def test_a_definition_outside_the_repository_is_refused(
    refs_runner: LocalRunner,
    refs_repo: Path,
    escaping: str,
) -> None:
    with pytest.raises(ToolError):
        find_references(
            refs_runner, str(refs_repo), "validate", escaping, 1
        )


@pytest.mark.parametrize("not_a_name", ["foo.bar", "a[", "mon nom", ""])
def test_a_pattern_is_refused_as_a_name_to_find_uses_of(
    refs_runner: LocalRunner,
    refs_repo: Path,
    not_a_name: str,
) -> None:
    with pytest.raises(ToolError) as err:
        find_references(
            refs_runner, str(refs_repo), not_a_name,
            "/testbed/src/mail.py", 1,
        )

    assert "is not a function or class name" in str(err.value)


def test_a_name_used_nowhere_else_gets_a_sentence_not_an_error(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    output = find_references(
        refs_runner, str(refs_repo), "absent_name",
        "/testbed/src/mail.py", 1,
    )

    assert output == (
        "No reference to absent_name found outside its definition."
    )


def test_the_same_sentence_comes_back_when_only_the_definition_matched(
    refs_runner: LocalRunner,
    tmp_path: Path,
) -> None:
    """The filter can empty a non-empty result: the caller must not get
    an empty string."""
    lonely = tmp_path / "lonely"
    lonely.mkdir()
    (lonely / "m.py").write_text("def only_here(x):\n    return x\n")

    output = find_references(
        LocalRunner(str(lonely)), str(lonely), "only_here",
        "/testbed/m.py", 1,
    )

    assert output == (
        "No reference to only_here found outside its definition."
    )


def test_a_line_number_that_is_not_the_definition_drops_nothing(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    """A limit, asserted so that it stays known: a wrong position is
    tolerated and gives one reference too many, rather than an error."""
    output = find_references(
        refs_runner, str(refs_repo), "validate", "/testbed/src/mail.py", 99
    )

    assert f"{refs_repo}/src/mail.py:1 def validate(x):" in output


def test_a_real_path_given_back_by_a_search_is_accepted(
    refs_runner: LocalRunner,
    refs_repo: Path,
) -> None:
    """The normal chain: find the definition, then ask for its uses."""
    found = search_definition(refs_runner, str(refs_repo), "Validator")
    filepath, line = found.split(" ")[0].split(":")

    output = find_references(
        refs_runner, str(refs_repo), "Validator", filepath, int(line)
    )

    assert output == (
        "No reference to Validator found outside its definition."
    )
