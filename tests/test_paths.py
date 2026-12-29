"""Tests for resolve_path, the single gate the nine tools go through.

Pure string work: no Docker, no files on disk. Two repository roots are
used throughout, because the function must behave in both modes: a host
directory (the grader's isolated test) and /testbed (the container).
"""

from __future__ import annotations

import pytest

from src.core.exceptions import ToolError
from src.tools.swebench_tools.paths import resolve_path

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


@pytest.mark.parametrize("testbed", [LOCAL, CONTAINER])
def test_a_real_path_is_accepted_as_it_is(testbed: str) -> None:
    """The tools return real paths: they must be usable as arguments."""
    assert resolve_path(f"{testbed}/src/a.py", testbed) == (
        f"{testbed}/src/a.py"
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
