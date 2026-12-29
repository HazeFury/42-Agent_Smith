"""Tests for the SWE-bench MCP server, started the way the grader does it.

The grader sets TESTBED_PATH to the root of a repository, starts
``python mcp_tools_swebench.py`` and calls the tools. Here the same is done
on a throwaway git repository, through the real stdio transport and without
any Docker container (the server falls back to its local mode).
"""

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterator

import pytest
from mcp.types import TextContent, TextResourceContents

from src.mcp.client import MCPClient
from src.models.models_private import MCPServerSpec
from tests.test_mcp_client import _free_port, _wait_for_port

ROOT = Path(__file__).parent.parent
SERVER_SCRIPT = ROOT / "mcp_tools_swebench.py"

MANDATORY_TOOLS = {
    "read_file",
    "edit_file",
    "list_files",
    "search_code",
    "search_function_or_class_definition_in_code",
    "find_references",
    "run_tests",
    "get_patch",
    "run_command",
}


EDIT_A = {
    "filepath": "/testbed/src/x.py", "old_str": "a = 1", "new_str": "a = 3"}


def make_repository(root: Path) -> Path:
    """Create a git repository with one committed Python file."""
    (root / "src").mkdir(parents=True)
    (root / "src" / "x.py").write_text(
        "a = 1\nb = 2\n\n\ndef f():\n    return a\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-qm", "init"],
        cwd=root, check=True)
    return root


def start_client(repository: Path | str) -> MCPClient:
    spec = MCPServerSpec(
        command=sys.executable,
        args=[str(SERVER_SCRIPT)],
        cwd=str(ROOT),
        env={"TESTBED_PATH": str(repository)},
    )
    client = MCPClient(spec, request_timeout_seconds=30)
    client.connect()
    return client


def text_of(result: object) -> str:
    """Text of a tool result, whether it succeeded or was refused."""
    content = getattr(result, "content")
    assert content and isinstance(content[0], TextContent)
    return content[0].text


@pytest.fixture(scope="module")
def shared_repository(
    tmp_path_factory: pytest.TempPathFactory,
) -> Path:
    return make_repository(tmp_path_factory.mktemp("shared_repository"))


@pytest.fixture(scope="module")
def client(shared_repository: Path) -> Iterator[MCPClient]:
    """One server for the tests that only read the repository."""
    started = start_client(shared_repository)
    yield started
    started.close()


@pytest.fixture
def fresh_repository(tmp_path: Path) -> Path:
    return make_repository(tmp_path / "repository")


@pytest.fixture
def fresh_client(fresh_repository: Path) -> Iterator[MCPClient]:
    """A server of its own, for the tests that edit the repository."""
    started = start_client(fresh_repository)
    yield started
    started.close()


# --- 1. what the server offers ----------------------------------------------

def test_the_nine_tools_are_listed(client: MCPClient) -> None:
    names = {tool.name for tool in client.list_tools()}

    assert names == MANDATORY_TOOLS


def test_the_guidelines_resource_is_readable(client: MCPClient) -> None:
    uris = [str(resource.uri) for resource in client.list_resources()]
    contents = client.read_resource("swebench://guidelines")

    assert uris == ["swebench://guidelines"]
    assert isinstance(contents[0], TextResourceContents)
    assert "final_answer(get_patch())" in contents[0].text


def test_the_prompt_renders_the_issue(client: MCPClient) -> None:
    names = [prompt.name for prompt in client.list_prompts()]
    rendered = client.get_prompt(
        "solve_swebench_task", {"problem_statement": "f returns the wrong a"})

    content = rendered.messages[0].content
    assert names == ["solve_swebench_task"]
    assert isinstance(content, TextContent)
    assert "f returns the wrong a" in content.text


# --- 2. the repository is found through TESTBED_PATH ------------------------

def test_read_file_numbers_the_lines_like_cat_n(client: MCPClient) -> None:
    result = client.call_tool("read_file", {"filepath": "/testbed/src/x.py"})

    assert result.is_error is False
    assert result.data.splitlines()[:2] == ["1: a = 1", "2: b = 2"]


def test_list_files_gives_real_paths(
    client: MCPClient, shared_repository: Path
) -> None:
    result = client.call_tool("list_files", {})

    assert result.data == f"{shared_repository}/src/x.py"


def test_a_returned_path_can_be_given_back(client: MCPClient) -> None:
    listed = client.call_tool("list_files", {})
    result = client.call_tool("read_file", {"filepath": listed.data})

    assert result.is_error is False
    assert result.data.startswith("1: a = 1")


@pytest.mark.parametrize("spelling", ["{parent}//{name}", "{parent}/./{name}"])
def test_an_untidy_testbed_path_is_cleaned_up(
    fresh_repository: Path, spelling: str
) -> None:
    """Otherwise find_references does not recognise the definition."""
    untidy = spelling.format(
        parent=fresh_repository.parent, name=fresh_repository.name)
    started = start_client(untidy)
    try:
        result = started.call_tool(
            "find_references",
            {"name": "f", "filepath": "/testbed/src/x.py", "line": 5})
    finally:
        started.close()

    assert result.data == "No reference to f found outside its definition."


# --- 3. the search tools answer in the format of the subject ----------------

SEARCH_LINE = re.compile(r"^/\S+\.py:\d+ .*$")


@pytest.mark.parametrize("tool, arguments, expected", [
    ("search_code", {"pattern": "a = 1"}, "src/x.py:1 a = 1"),
    ("search_function_or_class_definition_in_code", {"name": "f"},
     "src/x.py:5 def f():"),
    ("find_references",
     {"name": "a", "filepath": "/testbed/src/x.py", "line": 1},
     "src/x.py:6     return a"),
])
def test_search_tools_use_the_subject_format(
    client: MCPClient,
    shared_repository: Path,
    tool: str,
    arguments: dict[str, object],
    expected: str,
) -> None:
    result = client.call_tool(tool, arguments)

    assert result.data == f"{shared_repository}/{expected}"
    assert SEARCH_LINE.match(result.data)


# --- 4. an edit really changes the repository and shows in the patch --------

def test_edit_then_get_patch_gives_a_git_diff(
    fresh_client: MCPClient,
) -> None:
    edit = fresh_client.call_tool("edit_file", EDIT_A)
    patch = fresh_client.call_tool("get_patch", {})

    assert edit.is_error is False
    assert patch.data.startswith("diff --git a/src/x.py b/src/x.py")
    assert "-a = 1" in patch.data
    assert "+a = 3" in patch.data


def test_edit_changes_the_file_of_the_repository_not_a_copy(
    fresh_client: MCPClient, fresh_repository: Path
) -> None:
    fresh_client.call_tool("edit_file", EDIT_A)

    on_disk = (fresh_repository / "src" / "x.py").read_text(encoding="utf-8")
    assert on_disk.startswith("a = 3\n")


def test_get_patch_says_so_when_nothing_changed(client: MCPClient) -> None:
    result = client.call_tool("get_patch", {})

    assert result.is_error is False
    assert result.data.startswith("The patch is empty")


# --- 5. run_command reports exit code, stdout and stderr --------------------

def test_run_command_reports_the_three_values(client: MCPClient) -> None:
    result = client.call_tool("run_command", {"command": "echo hi"})

    assert result.data == (
        "--- exit_code ---\n0\n--- stdout ---\nhi\n--- stderr ---\n(empty)")


def test_a_failing_command_is_an_answer_not_an_error(
    client: MCPClient,
) -> None:
    result = client.call_tool("run_command", {"command": "ls /no/such/dir"})

    assert result.is_error is False
    assert "--- exit_code ---\n2" in result.data


# --- 6. nothing outside the repository can be reached -----------------------

@pytest.mark.parametrize("tool, arguments", [
    ("read_file", {"filepath": "/etc/passwd"}),
    ("read_file", {"filepath": "/testbed/../../etc/passwd"}),
    ("list_files", {"directory": "/etc"}),
    ("edit_file",
     {"filepath": "/etc/hosts", "old_str": "a", "new_str": "b"}),
    ("run_command", {"command": "ls", "workdir": "/etc"}),
])
def test_a_path_outside_the_repository_is_refused(
    client: MCPClient, tool: str, arguments: dict[str, object]
) -> None:
    result = client.call_tool(tool, arguments)

    assert result.is_error is True
    assert "outside the repository" in text_of(result)


# --- 7. no Docker container: the local mode is used -------------------------

def test_run_tests_without_a_script_says_so(client: MCPClient) -> None:
    result = client.call_tool("run_tests", {})

    assert result.is_error is True
    assert "No eval_script configured" in text_of(result)


# --- the same server over streamable HTTP -----------------------------------

@pytest.fixture
def http_client(fresh_repository: Path) -> Iterator[MCPClient]:
    """The server started on its own port, then reached by its URL.

    Over HTTP the server is not started by the client, so TESTBED_PATH is
    given to the server process itself.
    """
    port = _free_port()
    server = subprocess.Popen(
        [sys.executable, str(SERVER_SCRIPT),
         "--transport", "http", "--port", str(port)],
        cwd=ROOT,
        env={**os.environ, "TESTBED_PATH": str(fresh_repository)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_for_port(port, timeout_seconds=30)
        spec = MCPServerSpec.from_url(f"http://127.0.0.1:{port}/mcp")
        with MCPClient(spec, request_timeout_seconds=30) as started:
            yield started
    finally:
        server.kill()
        server.wait(timeout=5)


def test_http_lists_the_nine_tools(http_client: MCPClient) -> None:
    names = {tool.name for tool in http_client.list_tools()}

    assert names == MANDATORY_TOOLS


def test_http_reads_the_repository_of_testbed_path(
    http_client: MCPClient,
) -> None:
    result = http_client.call_tool(
        "read_file", {"filepath": "/testbed/src/x.py"})

    assert result.data.splitlines()[:2] == ["1: a = 1", "2: b = 2"]


def test_http_edit_then_patch(http_client: MCPClient) -> None:
    http_client.call_tool("edit_file", EDIT_A)
    patch = http_client.call_tool("get_patch", {})

    assert "+a = 3" in patch.data


def test_http_refuses_a_path_outside_the_repository(
    http_client: MCPClient,
) -> None:
    result = http_client.call_tool("read_file", {"filepath": "/etc/passwd"})

    assert result.is_error is True
    assert "outside the repository" in text_of(result)
