"""Tests for resolve_path, the single gate the nine tools go through.

Pure string work: no Docker, no files on disk. Two repository roots are
used throughout, because the function must behave in both modes: a host
directory (the grader's isolated test) and /testbed (the container).
"""

from __future__ import annotations

import pytest

from src.core.exceptions import ToolError
from src.tools.swebench_tools.paths import resolve_path, to_prompt_path

LOCAL = "/home/user/repo"
CONTAINER = "/testbed"


# --- what the model asks for, translated ------------------------------


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
def test_a_path_under_the_prompt_root_becomes_a_real_path(
    testbed: str,
) -> None:
    assert resolve_path("/testbed/src/a.py", testbed) == f"{testbed}/src/a.py"


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
def test_a_relative_path_is_relative_to_the_repository(
    testbed: str,
) -> None:
    assert resolve_path("src/a.py", testbed) == f"{testbed}/src/a.py"


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
def test_the_repository_root_itself_is_accepted(testbed: str) -> None:
    """list_files('/testbed') is typically the agent's very first call."""
    assert resolve_path("/testbed", testbed) == testbed


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
def test_a_messy_but_legitimate_path_is_cleaned_up(testbed: str) -> None:
    assert (
        resolve_path("/testbed/./src//a.py", testbed)
        == f"{testbed}/src/a.py"
    )


def test_in_container_mode_the_translation_changes_nothing() -> None:
    """One prompt and one code path: here the translation is a no-op."""
    assert resolve_path("/testbed/src/a.py", CONTAINER) == "/testbed/src/a.py"


# --- what must be refused ---------------------------------------------


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
@pytest.mark.parametrize(
    "escape",
    [
        "/testbed/../etc/passwd",
        "/testbed/src/../../etc/passwd",
        "../../etc/passwd",
        "/etc/passwd",
        "/opt/miniconda3/lib/python3.11/site-packages/sqlparse/sql.py",
    ],
)
def test_a_path_outside_the_repository_is_refused(
    testbed: str, escape: str
) -> None:
    with pytest.raises(ToolError):
        resolve_path(escape, testbed)


def test_a_sibling_of_the_prompt_root_is_not_inside_it() -> None:
    """/testbed_other starts with /testbed as text, but is a neighbour."""
    with pytest.raises(ToolError):
        resolve_path("/testbed_other/x.py", LOCAL)


def test_a_sibling_of_the_real_root_is_not_inside_it() -> None:
    """The same trap, on the other root: repo_private is not repo."""
    with pytest.raises(ToolError):
        resolve_path("/home/user/repo_private/x.py", LOCAL)


# --- the refusal must be usable by the model --------------------------


def test_the_error_quotes_what_the_model_wrote() -> None:
    """Not the host path: the model has never heard of it."""
    with pytest.raises(ToolError) as err:
        resolve_path("/etc/passwd", LOCAL)
    message = str(err.value)
    assert "/etc/passwd" in message
    assert LOCAL not in message


def test_the_error_says_what_to_do_instead() -> None:
    """The message goes back as an observation: it must redirect."""
    with pytest.raises(ToolError) as err:
        resolve_path("../../etc/passwd", LOCAL)
    message = str(err.value)
    assert "/testbed" in message
    assert "inside" in message


# --- the way back: to_prompt_path ------------------------------------


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
def test_a_real_path_becomes_the_path_the_model_knows(testbed: str) -> None:
    assert (
        to_prompt_path(f"{testbed}/src/a.py", testbed)
        == "/testbed/src/a.py"
    )


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
def test_the_root_itself_comes_back_as_the_prompt_root(testbed: str) -> None:
    assert to_prompt_path(testbed, testbed) == "/testbed"


def test_in_container_mode_the_way_back_changes_nothing() -> None:
    assert (
        to_prompt_path("/testbed/src/a.py", CONTAINER)
        == "/testbed/src/a.py"
    )


def test_a_path_outside_the_repository_is_left_alone() -> None:
    """It should not happen; hiding it would be worse than showing it."""
    assert to_prompt_path("/etc/passwd", LOCAL) == "/etc/passwd"


def test_a_sibling_of_the_root_is_not_rewritten() -> None:
    """repo_private is not under repo, whatever the text says."""
    assert (
        to_prompt_path("/home/user/repo_private/x.py", LOCAL)
        == "/home/user/repo_private/x.py"
    )


@pytest.mark.parametrize(
    "given", ["/testbed/src/a.py", "src/a.py", "/testbed"]
)
def test_the_two_functions_undo_each_other(given: str) -> None:
    """resolve_path then to_prompt_path gives back a /testbed path."""
    real = resolve_path(given, LOCAL)
    assert to_prompt_path(real, LOCAL) == resolve_path(given, CONTAINER)
