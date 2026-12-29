"""Tests for edit_file and for the tools that run commands.

They use a real LocalRunner on a temporary repository.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.core.exceptions import ToolError
from src.models.models_private import CommandResult
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools.execution_tools import (
    EVAL_SCRIPT_PATH,
    get_patch,
    run_command,
    run_tests,
)
from src.tools.swebench_tools.file_tools import edit_file


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with a Python file and a file that is not Python."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mail.py").write_text(
        "def validate(x):\n    return x\n\n\ndef other(x):\n    return x\n"
    )
    (tmp_path / "docs.rst").write_text("Title\n=====\n\nSome text.\n")
    return tmp_path


@pytest.fixture
def runner(repo: Path) -> LocalRunner:
    return LocalRunner(str(repo))


def _content(repo: Path, name: str = "src/mail.py") -> str:
    return (repo / name).read_text()


def test_the_text_is_replaced_in_the_file(
    runner: LocalRunner,
    repo: Path,
) -> None:
    edit_file(
        runner,
        str(repo),
        "/testbed/src/mail.py",
        "def validate(x):",
        "def validate(x, strict):",
    )

    assert "def validate(x, strict):" in _content(repo)
    assert "def validate(x):" not in _content(repo)


def test_only_the_asked_text_changes(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The rest of the file must come back byte for byte."""
    edit_file(
        runner,
        str(repo),
        "/testbed/src/mail.py",
        "def validate(x):",
        "def validate(y):",
    )

    assert _content(repo) == (
        "def validate(y):\n    return x\n\n\ndef other(x):\n    return x\n"
    )


def test_an_empty_new_str_deletes_the_text(
    runner: LocalRunner,
    repo: Path,
) -> None:
    edit_file(
        runner,
        str(repo),
        "/testbed/src/mail.py",
        "\n\ndef other(x):\n    return x\n",
        "",
    )

    assert "other" not in _content(repo)
    assert "def validate(x):" in _content(repo)


def test_a_multiline_new_str_is_written_as_it_is(
    runner: LocalRunner,
    repo: Path,
) -> None:
    edit_file(
        runner,
        str(repo),
        "/testbed/src/mail.py",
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
        LocalRunner(str(tmp_path)),
        str(tmp_path),
        "/testbed/tabbed.py",
        "return 1",
        "return 2",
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
    """The text is not read as a regular expression."""
    # In a comment, so that the file is always valid Python.
    (tmp_path / "m.py").write_text(f"# {special}\nvalue = 1\n")

    edit_file(
        LocalRunner(str(tmp_path)),
        str(tmp_path),
        "/testbed/m.py",
        special,
        "replaced",
    )

    assert "replaced" in (tmp_path / "m.py").read_text()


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
            runner,
            str(repo),
            "/testbed/src/mail.py",
            "    return x\n",
            "    return 0\n",
        )

    assert "appears 2 times" in str(err.value)
    assert _content(repo) == before


def test_the_refusal_shows_the_invisible_characters(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The LLM must see a trailing space, the usual cause of a refusal."""
    with pytest.raises(ToolError) as err:
        edit_file(
            runner, str(repo), "/testbed/src/mail.py", "return x \n", "x"
        )

    assert "'return x \\n'" in str(err.value)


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


def test_a_good_edit_says_so_and_nothing_more(
    runner: LocalRunner,
    repo: Path,
) -> None:
    output = edit_file(
        runner,
        str(repo),
        "/testbed/src/mail.py",
        "return x\n\n",
        "return x + 1\n\n",
    )

    assert output == "Edited /testbed/src/mail.py."


def test_a_broken_edit_is_reported_with_its_line(
    runner: LocalRunner,
    repo: Path,
) -> None:
    output = edit_file(
        runner,
        str(repo),
        "/testbed/src/mail.py",
        "    return x\n\n\n",
        "    return x +\n\n\n",
    )

    assert "SyntaxError" in output
    assert "line 2" in output
    assert "another edit_file" in output


def test_a_broken_edit_keeps_the_change(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The edit is reported but not undone: the LLM can fix it."""
    edit_file(
        runner,
        str(repo),
        "/testbed/src/mail.py",
        "    return x\n\n\n",
        "    return x +\n\n\n",
    )

    assert "return x +\n" in _content(repo)


def test_a_file_that_is_not_python_is_not_parsed(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """A valid .rst file is not valid Python: no error must be reported."""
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
        LocalRunner(str(tmp_path)),
        str(tmp_path),
        "/testbed/loud.py",
        "value = 1",
        "value = 2",
    )

    assert "RAN" not in capfd.readouterr().out


START = ">>>>> Start Test Output"
END = ">>>>> End Test Output"


def _script(body: str, trace: bool = True) -> str:
    """Build a bash script similar to a real eval_script.

    It activates conda, restores the test files before and after the tests, and
    writes the markers with ``:``. This command prints nothing, so the markers
    only appear in the trace of ``set -x``, on stderr.
    """
    return (
        f"set -u{'x' if trace else ''}o pipefail\n"
        "echo 'activating conda'\n"
        "echo 'git checkout tests'\n"
        f": '{START}'\n"
        f"{body}\n"
        f": '{END}'\n"
        "echo 'git checkout tests again'\n"
    )


@pytest.fixture
def anywhere(tmp_path: Path) -> LocalRunner:
    """run_tests needs no repository: the script carries everything."""
    return LocalRunner(str(tmp_path))


def test_only_the_part_between_the_markers_is_reported(
    anywhere: LocalRunner,
) -> None:
    output = run_tests(
        anywhere, _script("printf 'test_a PASSED\\ntest_b FAILED\\n'")
    )

    assert output.endswith("test_a PASSED\ntest_b FAILED")


@pytest.mark.parametrize(
    "noise",
    ["activating conda", "git checkout tests", "git checkout tests again"],
)
def test_the_noise_around_the_tests_is_dropped(
    anywhere: LocalRunner,
    noise: str,
) -> None:
    """Only the test output is kept, to save the tokens of the LLM."""
    output = run_tests(anywhere, _script("echo 'test_a PASSED'"))

    assert noise not in output


def test_the_markers_themselves_are_not_reported(
    anywhere: LocalRunner,
) -> None:
    output = run_tests(anywhere, _script("echo 'test_a PASSED'"))

    assert START not in output
    assert END not in output


def test_the_marker_line_itself_is_never_half_kept(
    anywhere: LocalRunner,
) -> None:
    """The whole line of the marker is removed, with its ``+ : '``."""
    output = run_tests(anywhere, _script("echo 'test_a PASSED'"))

    assert output.endswith("test_a PASSED")
    assert "+ :" not in output
    assert not output.endswith("'")


def test_a_script_whose_markers_are_not_traced_still_works(
    anywhere: LocalRunner,
) -> None:
    """Without ``set -x`` there is no marker: the raw output is returned."""
    output = run_tests(anywhere, _script("echo 'test_a PASSED'", trace=False))

    assert "markers not found" in output
    assert "test_a PASSED" in output


def test_the_two_streams_are_merged(
    anywhere: LocalRunner,
) -> None:
    """The test failures can be on stderr: both outputs are needed."""
    output = run_tests(
        anywhere,
        _script("echo 'on stdout'\necho 'on stderr' >&2"),
    )

    assert "on stdout" in output
    assert "on stderr" in output


def test_a_script_without_markers_falls_back_to_the_raw_end(
    anywhere: LocalRunner,
) -> None:
    """The LLM must always learn something about its tests."""
    output = run_tests(anywhere, "echo 'unexpected script'")

    assert "markers not found" in output
    assert "unexpected script" in output


def test_a_script_with_only_the_first_marker_falls_back(
    anywhere: LocalRunner,
) -> None:
    output = run_tests(anywhere, f"echo '{START}'\necho 'test_a PASSED'")

    assert "markers not found" in output
    assert "test_a PASSED" in output


def test_an_end_marker_before_a_start_marker_falls_back(
    anywhere: LocalRunner,
) -> None:
    """An empty result would look like tests that passed."""
    output = run_tests(
        anywhere, f"echo '{END}'\necho '{START}'\necho 'test_a PASSED'"
    )

    assert "markers not found" in output


def test_a_run_that_times_out_says_so_and_not_something_else(
    anywhere: LocalRunner,
) -> None:
    """The LLM must see the timeout, not "markers not found"."""
    output = run_tests(
        anywhere,
        f"echo '{START}'\nsleep 5\necho '{END}'",
        inner_timeout=0.3,
    )

    assert "did not finish within" in output
    assert "markers not found" not in output


def test_a_long_test_output_keeps_its_end(
    anywhere: LocalRunner,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A test run ends with its failures and its summary."""
    monkeypatch.setattr(
        "src.tools.swebench_tools.execution_tools.MAX_LINES_TO_REPORT", 2
    )

    output = run_tests(
        anywhere,
        _script("printf 'first\\nmiddle\\nlast\\n1 failed, 2 passed\\n'"),
    )

    assert "1 failed, 2 passed" in output
    assert "first" not in output
    assert "of 5 lines" in output


def test_the_script_is_copied_before_it_is_run(
    tmp_path: Path,
) -> None:
    """Without the copy, the script would not be found."""
    calls: list[str] = []
    runner = LocalRunner(str(tmp_path))
    real_copy_in, real_exec_shell = runner.copy_in, runner.exec_shell

    def spy_copy_in(host_path: Path, container_path: str) -> None:
        calls.append(f"copy_in:{container_path}")
        real_copy_in(host_path, container_path)

    def spy_exec_shell(
        command: str,
        workdir: str | None = None,
        inner_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        calls.append(f"exec_shell:{command}")
        return real_exec_shell(command, workdir, inner_timeout, use_conda)

    runner.copy_in = spy_copy_in  # type: ignore[method-assign]
    runner.exec_shell = spy_exec_shell  # type: ignore[method-assign]

    run_tests(runner, _script("echo 'test_a PASSED'"))

    assert calls == [
        f"copy_in:{EVAL_SCRIPT_PATH}",
        f"exec_shell:bash {EVAL_SCRIPT_PATH} 2>&1",
    ]


def test_the_script_is_written_outside_the_repository(
    anywhere: LocalRunner,
) -> None:
    """A file left in /testbed would be added to the patch."""
    assert not EVAL_SCRIPT_PATH.startswith("/testbed")


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real git repository with one commit, so that HEAD exists."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mail.py").write_text(
        "def validate(x):\n    return x\n"
    )
    subprocess.run(
        "git init -q . && git config user.email a@b.c "
        "&& git config user.name agent && git add -A "
        "&& git commit -qm init",
        shell=True,
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    return tmp_path


@pytest.fixture
def git_runner(git_repo: Path) -> LocalRunner:
    return LocalRunner(str(git_repo))


def test_a_changed_file_is_in_the_patch(
    git_runner: LocalRunner,
    git_repo: Path,
) -> None:
    (git_repo / "src" / "mail.py").write_text(
        "def validate(x):\n    return x + 1\n"
    )

    patch = get_patch(git_runner)

    assert "--- a/src/mail.py" in patch
    assert "+    return x + 1" in patch


def test_a_created_file_is_in_the_patch(
    git_runner: LocalRunner,
    git_repo: Path,
) -> None:
    """Without ``git add -A``, a new file would be missing."""
    (git_repo / "src" / "helper.py").write_text("VALUE = 1\n")

    patch = get_patch(git_runner)

    assert "new file mode" in patch
    assert "src/helper.py" in patch


def test_a_deleted_file_is_in_the_patch(
    git_runner: LocalRunner,
    git_repo: Path,
) -> None:
    (git_repo / "src" / "mail.py").unlink()

    patch = get_patch(git_runner)

    assert "deleted file mode" in patch


def test_an_untouched_repository_gets_a_sentence_not_an_empty_string(
    git_runner: LocalRunner,
) -> None:
    """The sentence tells the LLM what to do."""
    patch = get_patch(git_runner)

    assert "patch is empty" in patch
    assert "edit_file" in patch


def test_a_long_patch_is_not_cut(
    git_runner: LocalRunner,
    git_repo: Path,
) -> None:
    """The patch is the answer itself: cutting it makes it invalid."""
    (git_repo / "src" / "big.py").write_text(
        "".join(f"line_{i} = {i}\n" for i in range(500))
    )

    patch = get_patch(git_runner)

    assert "line_499 = 499" in patch
    assert "Truncated" not in patch


def test_a_git_that_cannot_run_is_an_error_not_an_empty_patch(
    tmp_path: Path,
) -> None:
    """An error of git must not look like an empty patch."""
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()

    with pytest.raises(ToolError) as err:
        get_patch(LocalRunner(str(not_a_repo)))

    assert "Could not read the patch" in str(err.value)


def test_the_file_mode_noise_is_turned_off(
    git_repo: Path,
) -> None:
    """Docker changes permissions; the subject asks for this flag."""
    calls: list[str] = []
    runner = LocalRunner(str(git_repo))
    real_exec_shell = runner.exec_shell

    def spy(
        command: str,
        workdir: str | None = None,
        inner_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        calls.append(f"{command}|use_conda={use_conda}")
        return real_exec_shell(command, workdir, inner_timeout, use_conda)

    runner.exec_shell = spy  # type: ignore[method-assign]
    get_patch(runner)

    assert calls == [
        "git add -A && git -c core.fileMode=false diff HEAD|use_conda=False"
    ]


def _section(output: str, name: str) -> str:
    """The body of one section of the three-part output."""
    after = output.split(f"--- {name} ---\n", 1)[1]
    return after.split("\n--- ", 1)[0]


def test_a_command_that_works_reports_its_three_parts(
    runner: LocalRunner,
    repo: Path,
) -> None:
    output = run_command(runner, str(repo), "echo hello")

    assert _section(output, "exit_code") == "0"
    assert _section(output, "stdout") == "hello"
    assert _section(output, "stderr") == "(empty)"


def test_a_command_that_fails_is_an_answer_not_an_error(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The subject asks for the exit code, even when it is not zero."""
    output = run_command(runner, str(repo), "exit 3")

    assert _section(output, "exit_code") == "3"


def test_the_two_streams_stay_apart(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The subject asks for stdout and stderr in two parts."""
    output = run_command(runner, str(repo), "echo out; echo err >&2")

    assert _section(output, "stdout") == "out"
    assert _section(output, "stderr") == "err"


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("echo a && echo b", "a\nb"),
        ("echo hello | tr a-z A-Z", "HELLO"),
        ("echo written > out.txt; cat out.txt", "written"),
    ],
)
def test_the_shell_is_a_real_shell(
    runner: LocalRunner,
    repo: Path,
    command: str,
    expected: str,
) -> None:
    """Pipes and ``&&`` must work."""
    output = run_command(runner, str(repo), command)

    assert _section(output, "stdout") == expected


def test_the_headings_survive_a_long_output(
    runner: LocalRunner,
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each part is shortened alone, so the exit code is always shown."""
    monkeypatch.setattr(
        "src.tools.swebench_tools.execution_tools.MAX_LINES_TO_REPORT", 2
    )

    output = run_command(runner, str(repo), "seq 1 20")

    assert _section(output, "exit_code") == "0"
    assert output.startswith("--- exit_code ---")
    assert "--- stdout ---" in output
    assert "--- stderr ---" in output
    assert "20" in output
    assert "of 20 lines" in output


@pytest.mark.parametrize(
    "workdir", ["/testbed/src", "src", "/testbed/src/../src"]
)
def test_the_workdir_is_read_the_way_the_model_writes_it(
    runner: LocalRunner,
    repo: Path,
    workdir: str,
) -> None:
    output = run_command(runner, str(repo), "ls", workdir=workdir)

    assert _section(output, "stdout") == "mail.py"


def test_the_workdir_defaults_to_the_repository_root(
    runner: LocalRunner,
    repo: Path,
) -> None:
    output = run_command(runner, str(repo), "ls")

    assert "docs.rst" in _section(output, "stdout")


@pytest.mark.parametrize("escaping", ["/etc", "/testbed/../..", "../../etc"])
def test_a_workdir_outside_the_repository_is_refused(
    runner: LocalRunner,
    repo: Path,
    escaping: str,
) -> None:
    with pytest.raises(ToolError):
        run_command(runner, str(repo), "ls", workdir=escaping)


def test_a_workdir_that_does_not_exist_is_a_tool_error(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The LLM can fix this error by giving another directory."""
    with pytest.raises(ToolError) as err:
        run_command(runner, str(repo), "ls", workdir="/testbed/absent")

    assert "does not exist" in str(err.value)


def test_a_command_that_hangs_says_so_and_not_124(
    runner: LocalRunner,
    repo: Path,
) -> None:
    """The LLM would not know that the exit code 124 means a timeout."""
    output = run_command(runner, str(repo), "sleep 5", inner_timeout=0.3)

    assert _section(output, "exit_code") == "timed out after 0.3s"


def test_conda_is_left_on(
    repo: Path,
) -> None:
    """The LLM needs the Python environment of the project."""
    seen: list[bool] = []
    runner = LocalRunner(str(repo))
    real_exec_shell = runner.exec_shell

    def spy(
        command: str,
        workdir: str | None = None,
        inner_timeout: float | None = None,
        use_conda: bool = True,
    ) -> CommandResult:
        seen.append(use_conda)
        return real_exec_shell(command, workdir, inner_timeout, use_conda)

    runner.exec_shell = spy  # type: ignore[method-assign]
    run_command(runner, str(repo), "true")

    assert seen == [True]


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf .",
        "rm -r src",
        "rm -fr /testbed",
        "rm -R build",
        "rm --recursive build",
        "ls && rm -rf build",
        "git reset --hard",
        "git reset --hard HEAD~1",
        "git clean -fd",
        "git checkout .",
        "git checkout -- .",
        "git restore .",
        "git stash",
        "sudo ls",
        "dd if=/dev/zero of=/dev/sda",
    ],
)
def test_a_destructive_command_is_refused_and_not_run(
    runner: LocalRunner, repo: Path, command: str
) -> None:
    with pytest.raises(ToolError, match="Command refused"):
        run_command(runner, str(repo), command)


@pytest.mark.parametrize(
    "command",
    [
        "rm nothing.txt",
        "rm -f nothing.txt",
        "git checkout -- src/mail.py",
        "git diff",
        "git status",
        "echo confirm",
        "grep -rn firmware .",
    ],
)
def test_an_ordinary_command_is_not_refused(
    runner: LocalRunner, repo: Path, command: str
) -> None:
    output = run_command(runner, str(repo), command)
    assert "--- exit_code ---" in output


def test_a_refused_command_leaves_the_repository_untouched(
    runner: LocalRunner, repo: Path
) -> None:
    with pytest.raises(ToolError):
        run_command(runner, str(repo), "rm -rf src")
    assert (repo / "src").exists()
