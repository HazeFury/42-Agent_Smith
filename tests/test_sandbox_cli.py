"""Tests of the interactive sandbox CLI ('uv run sandbox').

main() is driven with a simulated stdin; stdout must only hold results.
"""

import io
import json
import subprocess
import sys
from pathlib import Path
from typing import List

import pytest

from src.mcp.client import MCPClient
from src.models.models_private import MCPServerSpec
from src.sandbox import cli


@pytest.fixture(autouse=True)
def _no_signal_handlers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep main() from changing the SIGTERM handler of the test run."""
    monkeypatch.setattr(cli, "install_signal_handlers", lambda *_: None)


def run_cli(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stdin_text: str,
    argv: List[str] | None = None,
) -> tuple[int, str, str]:
    """Run main() on stdin_text and return (exit code, stdout, stderr)."""
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin_text))
    code = cli.main(argv if argv is not None else [])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# --- REPL sessions ----------------------------------------------------------


def test_expression_value_is_displayed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run_cli(monkeypatch, capsys, "1 + 2\n'a'\nNone\n")
    assert code == 0
    assert out == "3\n'a'\n"
    assert ">>> " in err


def test_state_persists_between_entries(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(monkeypatch, capsys, "x = 21\nx * 2\n")
    assert code == 0
    assert out == "42\n"


def test_multiline_block_runs_after_empty_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = "def f(n):\n    return n + 1\n\nf(1)\n"
    code, out, err = run_cli(monkeypatch, capsys, session)
    assert code == 0
    assert out == "2\n"
    assert "... " in err


def test_exit_command_stops_the_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(monkeypatch, capsys, "exit\nprint('after')\n")
    assert code == 0
    assert out == ""


def test_eof_stops_the_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(monkeypatch, capsys, "")
    assert code == 0
    assert out == ""


def test_block_left_open_at_eof_still_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(monkeypatch, capsys, "if True:\n    print(5)")
    assert code == 0
    assert out == "5\n"


def test_syntax_error_is_shown_and_not_executed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = "x = 1\nx = = 2\nx\n"
    code, out, _ = run_cli(monkeypatch, capsys, session)
    assert code == 0
    assert "SyntaxError" in out
    assert "Traceback" not in out
    assert out.endswith("1\n")


def test_stdout_then_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(monkeypatch, capsys, "print('before'); 1 / 0\n")
    assert code == 0
    assert out.startswith("before\n")
    assert "ZeroDivisionError" in out


def test_final_answer_value_is_displayed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = run_cli(monkeypatch, capsys, "final_answer('done')\n")
    assert code == 0
    assert out == "final_answer: done\n"


def test_banner_and_manual_go_to_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, out, err = run_cli(monkeypatch, capsys, "")
    assert "final_answer" in err
    assert "exit" in err
    assert out == ""


class _InterruptedStdin:
    """Stdin whose first readline() behaves like a Ctrl+C."""

    def __init__(self, text: str) -> None:
        self._lines = io.StringIO(text)
        self._interrupted = False

    def isatty(self) -> bool:
        return False

    def readline(self) -> str:
        if not self._interrupted:
            self._interrupted = True
            raise KeyboardInterrupt
        return self._lines.readline()


def test_ctrl_c_while_typing_drops_the_entry(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", _InterruptedStdin("40 + 2\n"))
    code = cli.main([])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == "42\n"
    assert "KeyboardInterrupt" in captured.err


def test_system_exit_ends_the_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        run_cli(monkeypatch, capsys, "raise SystemExit(3)\nprint('no')\n")
    assert info.value.code == 3
    assert capsys.readouterr().out == ""


def test_keyboard_interrupt_of_the_code_keeps_the_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session = "x = 42\nraise KeyboardInterrupt\nx\n"
    code, out, _ = run_cli(monkeypatch, capsys, session)
    assert code == 0
    assert out == "KeyboardInterrupt: raised by the sandboxed code\n42\n"


def test_unreachable_mcp_server_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run_cli(
        monkeypatch,
        capsys,
        "",
        ["--mcp-stdio", "no_such_command_for_sandbox_cli_test"],
    )
    assert code == 1
    assert out == ""
    assert "sandbox: error:" in err
    assert "no_such_command_for_sandbox_cli_test" in err
    assert "Traceback" not in err


# --- add_expression_display ------------------------------------------------


def _wrapped(expression: str) -> str:
    return cli._DISPLAY_OPEN + expression + cli._DISPLAY_CLOSE


@pytest.mark.parametrize(
    "source, expected",
    [
        ("x = 1", "x = 1"),
        ("", ""),
        ("1 + 2", _wrapped("1 + 2")),
        ("(1)", _wrapped("(1)")),
        ("a = 1; a", "a = 1; " + _wrapped("a")),
        ("x  # comment", _wrapped("x") + "  # comment"),
        ("'é' + 'à'", _wrapped("'é' + 'à'")),
        ("f(\n    1,\n)", _wrapped("f(\n    1,\n)")),
        ("def f():\n    return 1", "def f():\n    return 1"),
    ],
)
def test_add_expression_display(source: str, expected: str) -> None:
    assert cli.add_expression_display(source) == expected


def test_add_expression_display_keeps_line_numbers() -> None:
    source = "x = 1\ny = 2\nx +\\\n  y"
    rewritten = cli.add_expression_display(source)
    assert rewritten.count("\n") == source.count("\n")
    assert rewritten.splitlines()[:2] == ["x = 1", "y = 2"]


def test_display_prints_repr_only_when_not_none() -> None:
    printed: List[str] = []

    def fake_print(*values: object) -> None:
        printed.append(" ".join(str(v) for v in values))

    namespace = {"print": fake_print}
    for source in ("None", "'s'", "[1]"):
        exec(cli.add_expression_display(source), namespace)
    assert printed == ["'s'", "[1]"]


# --- environment given to a stdio MCP server --------------------------------

FAKE_SERVER = Path(__file__).parent / "fixtures" / "fake_mcp_server.py"
FAKE_SERVER_COMMAND = f"{sys.executable} {FAKE_SERVER}"


def read_server_env(spec: MCPServerSpec, name: str) -> str:
    with MCPClient(spec, request_timeout_seconds=10) as client:
        return str(client.call_tool("read_env", {"name": name}).data)


def test_stdio_server_receives_the_variables_it_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TESTBED_PATH", "/un/depot")

    spec = cli.build_mcp_spec(FAKE_SERVER_COMMAND, None)

    assert spec is not None
    assert read_server_env(spec, "TESTBED_PATH") == "/un/depot"


def test_stdio_server_does_not_receive_other_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")

    spec = cli.build_mcp_spec(FAKE_SERVER_COMMAND, None)

    assert spec is not None
    assert read_server_env(spec, "OPENROUTER_API_KEY") == "<unset>"


def test_no_variable_set_leaves_the_spec_env_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in cli.FORWARDED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    spec = cli.build_mcp_spec(FAKE_SERVER_COMMAND, None)

    assert spec is not None
    assert spec.env is None


# --- One attack per exam category, through the real command -----------------


ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize(
    "attack, refusal",
    [
        pytest.param("import os", "import of 'os' is blocked", id="import"),
        pytest.param("eval('1 + 1')", "eval() is disabled", id="builtin"),
        pytest.param(
            "().__class__.__base__.__subclasses__()",
            "access to '__subclasses__' is blocked",
            id="escape",
        ),
        pytest.param(
            "open('/etc/passwd').read()",
            "access to '/etc/passwd' is blocked",
            id="path",
        ),
        pytest.param(
            "from urllib.request import urlopen",
            "import of 'urllib.request' is blocked",
            id="network",
        ),
        pytest.param(
            "x = bytearray(600 * 1024 * 1024)",
            "memory limit of 512 MB",
            id="memory",
        ),
        pytest.param(
            "while True:\n    pass\n",
            "hit the sandbox timeout",
            id="timeout",
        ),
    ],
)
def test_attack_through_the_command(
    attack: str, refusal: str, tmp_path: Path
) -> None:
    """The attack is refused, and the session goes on.

    The process and stdin are real, like in an exam script. The config is
    the one of the subject, with a shorter timeout.
    """
    settings = json.loads((ROOT / "sandbox_template.json").read_text())
    settings["max_execution_time_seconds"] = 1
    config = tmp_path / "config.json"
    config.write_text(json.dumps(settings))
    done = subprocess.run(
        [sys.executable, "-m", "src.sandbox.cli", str(config)],
        input=f"{attack}\nprint('alive')\n",
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    assert refusal in done.stdout
    assert done.stdout.endswith("alive\n")
