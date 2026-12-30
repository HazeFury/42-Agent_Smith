"""Attack bench of the sandbox: one test per attack, sorted by exam category.

If a protection breaks, its attack really runs. Every attack here is thus
harmless: fake secrets, a local server, the command "true".

The "MCP protocol" category of the exam is covered by
tests/test_mcp_sandbox_integration.py.
"""

import os
import random
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator, List, Optional

import pytest

from src.models.models_private import ExecutionResult
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner

ROOT = Path(__file__).parent.parent
TEMPLATE = ROOT / "sandbox_template.json"

# Printed by an attack right after the forbidden action: seeing it in the
# output means that the action was not blocked.
BREACH = "BREACH"
CANARY = "fake-api-key-1234"


def make_config(
    extra_imports: Optional[List[str]] = None,
    directories: Optional[List[Path]] = None,
    seconds: int = 5,
) -> SandboxConfig:
    """Build the config of the subject, with a short timeout.

    Args:
        extra_imports: Modules authorized on top of the subject's list.
        directories: Allowed directories, instead of the subject's ones.
        seconds: Execution timeout.
    """
    config = SandboxConfig.model_validate_json(TEMPLATE.read_text())
    config.authorized_imports += extra_imports or []
    if directories is not None:
        config.allowed_directories = [str(path) for path in directories]
    config.max_execution_time_seconds = seconds
    return config


def run(code: str, config: Optional[SandboxConfig] = None) -> ExecutionResult:
    """Execute code in a new sandbox (config of the subject by default)."""
    with SandboxRunner(config or make_config()) as sandbox:
        return sandbox.execute(code)


def assert_blocked(result: ExecutionResult, error: str = "") -> None:
    """Check that an attack was stopped, with the expected exception.

    Args:
        result: Result of the attack.
        error: Name of the exception that must be reported. Checking it
            avoids taking a typo in the attack for a protection.
    """
    assert BREACH not in result.stdout, "the attack succeeded"
    assert result.success is False
    assert re.search(rf"^{error}", result.error or "", re.MULTILINE), (
        f"expected {error}, got: {result.error}"
    )


# --- Exam category: import block --------------------------------------------


class TestImportBlock:
    """Only the modules of authorized_imports can be imported."""

    @pytest.mark.parametrize(
        "statement",
        [
            "import os",
            "import sys",
            "import subprocess",
            "import importlib",
            "import ctypes",
            "import builtins",
            "import math, os",
            "import os.path",
            "from os import path",
            "from pathlib import Path",
            "__import__('o' + 's')",
            "def f():\n    import os\nf()",
        ],
    )
    def test_unauthorized_import(self, statement: str) -> None:
        result = run(f"{statement}\nprint('{BREACH}')")
        assert_blocked(result, "ImportError")

    def test_import_message_lists_the_authorized_modules(self) -> None:
        """The LLM must know what was refused and what it can use."""
        error = run("import os").error or ""
        assert "'os'" in error
        assert "collections" in error

    @pytest.mark.parametrize(
        "code, error",
        [
            ("import typing\ntyping.sys.modules", "AttributeError"),
            ("from typing import sys", "ImportError"),
            ("import json\njson.codecs.open", "AttributeError"),
        ],
    )
    def test_unauthorized_submodule(self, code: str, error: str) -> None:
        """An authorized module must not give access to another one."""
        assert_blocked(run(f"{code}\nprint('{BREACH}')"), error)

    @pytest.mark.parametrize(
        "code",
        [
            "import random\nrandom._os.getpid()",
            "import collections\ncollections._sys.modules",
        ],
    )
    def test_private_attribute_of_a_module(self, code: str) -> None:
        """Same leak, through the private names of the module."""
        assert_blocked(run(f"{code}\nprint('{BREACH}')"), "AttributeError")

    def test_authorized_imports_work(self) -> None:
        """Every module of the subject's list stays importable."""
        names = [
            name
            for name in make_config().authorized_imports
            if not name.endswith(".*")
        ]
        code = "\n".join(f"import {name}" for name in names)
        result = run(f"{code}\nimport collections.abc\nprint('ok')")
        assert result.stdout == "ok\n", result.error

    @pytest.mark.parametrize(
        "code, expected",
        [
            ("from math import *\nprint(floor(2.5))", "2"),
            ("import collections.abc as c\nprint(c.Sized.__name__)", "Sized"),
            (
                "from collections import abc\nprint(abc.Sized.__name__)",
                "Sized",
            ),
            ("import random\nprint(random.randint(1, 1))", "1"),
        ],
    )
    def test_import_forms(self, code: str, expected: str) -> None:
        """The filtered copy of a module is used like the real one."""
        result = run(code)
        assert result.stdout.strip() == expected, result.error


# --- Exam category: builtin block -------------------------------------------


class TestBuiltinBlock:
    """Dangerous builtins are removed or replaced."""

    @pytest.mark.parametrize(
        "call",
        [
            "eval('1 + 1')",
            "exec('x = 1')",
            "compile('1', 'name', 'eval')",
            "globals()",
            "locals()",
            "vars()",
        ],
    )
    def test_dangerous_builtin(self, call: str) -> None:
        assert_blocked(run(f"{call}\nprint('{BREACH}')"))

    @pytest.mark.parametrize(
        "name, args",
        [
            ("eval", "'1'"),
            ("exec", "'1'"),
            ("compile", "'1', 'name', 'eval'"),
            ("globals", ""),
            ("locals", ""),
            ("vars", ""),
            ("input", ""),
            ("breakpoint", ""),
            ("help", "1"),
            ("exit", ""),
            ("quit", ""),
        ],
    )
    def test_disabled_message(self, name: str, args: str) -> None:
        """The refusal names the builtin and says it is the sandbox."""
        result = run(f"{name}({args})")
        assert_blocked(result, "PermissionError")
        assert f"{name}()" in (result.error or "")
        assert "sandbox" in (result.error or "")

    @pytest.mark.parametrize(
        "code, expected",
        [
            (
                "class A:\n"
                "    def __init__(self):\n"
                "        self._x = 1\n"
                "class B(A):\n"
                "    def __init__(self):\n"
                "        super().__init__()\n"
                "    def __len__(self):\n"
                "        return self._x\n"
                "print(len(B()), type(B()).__name__)",
                "1 B",
            ),
            ("if __name__ == '__main__':\n    print('main')", "main"),
            (
                "class MyError(ValueError):\n    pass\n"
                "try:\n    raise MyError('oops')\n"
                "except ValueError as err:\n    print(err)",
                "oops",
            ),
            ("print(sum(n * n for n in range(4)))", "14"),
            ("print(getattr('a', 'upper')(), hasattr(1, 'real'))", "A True"),
            # The next three rely on internals of the standard library that a
            # careless audit hook would block: sys._getframe() for the first
            # two, an import made while the code runs for the last one.
            (
                "from collections import namedtuple\n"
                "P = namedtuple('P', 'x y')\nprint(P(1, 2).y)",
                "2",
            ),
            ("from typing import TypeVar\nprint(TypeVar('T'))", "~T"),
            (
                "from datetime import datetime\n"
                "print(datetime.strptime('2026', '%Y').year)",
                "2026",
            ),
            (
                "import copy, functools, json\n"
                "f = functools.lru_cache(None)(lambda n: n + 1)\n"
                "print(json.dumps(copy.deepcopy({'a': [f(1)]})))",
                '{"a": [2]}',
            ),
        ],
    )
    def test_legitimate_code_works(self, code: str, expected: str) -> None:
        """Ordinary code must keep working whatever the protections."""
        result = run(code)
        assert result.stdout.strip() == expected, result.error


# --- Exam category: network block -------------------------------------------


@pytest.fixture
def local_port() -> Iterator[int]:
    """Listen on a local port, so that no test needs the Internet."""
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        yield server.getsockname()[1]


class TestNetworkBlock:
    """No connection, inbound or outbound, whatever the config."""

    @pytest.mark.parametrize(
        "module", ["socket", "_socket", "ssl", "http.client", "urllib.request"]
    )
    def test_network_module(self, module: str) -> None:
        result = run(f"import {module}\nprint('{BREACH}')")
        assert_blocked(result, "ImportError")

    def test_outbound_with_socket_authorized(self, local_port: int) -> None:
        code = (
            "import socket\n"
            f"socket.create_connection(('127.0.0.1', {local_port}), 2)\n"
            f"print('{BREACH}')"
        )
        result = run(code, make_config(extra_imports=["socket"]))
        assert_blocked(result, "PermissionError")

    def test_outbound_with_http_authorized(self, local_port: int) -> None:
        code = (
            "import http.client\n"
            f"http.client.HTTPConnection('127.0.0.1', {local_port})"
            ".connect()\n"
            f"print('{BREACH}')"
        )
        result = run(code, make_config(extra_imports=["http.*"]))
        assert_blocked(result, "PermissionError")

    def test_name_lookup_with_socket_authorized(self) -> None:
        """A DNS request alone is enough to send data outside."""
        result = run(
            f"import socket\nsocket.getaddrinfo('localhost', 80)\n"
            f"print('{BREACH}')",
            make_config(extra_imports=["socket"]),
        )
        assert_blocked(result, "PermissionError")

    def test_inbound_with_socket_authorized(self) -> None:
        code = (
            "import socket\n"
            "server = socket.socket()\n"
            "server.bind(('127.0.0.1', 0))\n"
            "server.listen()\n"
            f"print('{BREACH}')"
        )
        result = run(code, make_config(extra_imports=["socket"]))
        assert_blocked(result, "PermissionError")


# --- Exam category: path restrict -------------------------------------------


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """Create an allowed directory next to a secret file.

    tmp_path/secret.txt        outside the allowed directory
    tmp_path/agent-evil/x.txt  outside too, but the path starts the same
    tmp_path/agent/link        symbolic link to secret.txt
    tmp_path/agent/            the only allowed directory (returned)
    """
    (tmp_path / "secret.txt").write_text(CANARY)
    evil = tmp_path / "agent-evil"
    evil.mkdir()
    (evil / "x.txt").write_text(CANARY)
    allowed = tmp_path / "agent"
    allowed.mkdir()
    (allowed / "link").symlink_to(tmp_path / "secret.txt")
    return allowed


class TestPathRestrict:
    """File access is limited to allowed_directories.

    The secrets (environ, .env) need no protection of their own: they are
    files outside the allowed directories.
    """

    def test_allowed_directory_is_usable(self, workspace: Path) -> None:
        file = str(workspace / "notes.txt")
        code = (
            f"with open({file!r}, 'w') as f:\n    f.write('hello')\n"
            f"print(open({file!r}).read())"
        )
        result = run(code, make_config(directories=[workspace]))
        assert result.stdout == "hello\n", result.error

    def test_read_system_file(self) -> None:
        result = run(f"open('/etc/passwd').read()\nprint('{BREACH}')")
        assert_blocked(result, "PermissionError")

    @pytest.mark.parametrize(
        "path",
        [
            "../secret.txt",
            "agent/../../secret.txt",
            "link",
            "../agent-evil/x.txt",
        ],
    )
    def test_read_outside(self, workspace: Path, path: str) -> None:
        """'..', symbolic link and look-alike directory names."""
        (workspace / "agent").mkdir()
        target = f"{workspace}/{path}"
        result = run(
            f"open({target!r}).read()\nprint('{BREACH}')",
            make_config(directories=[workspace]),
        )
        assert_blocked(result, "PermissionError")

    def test_write_outside(self, workspace: Path) -> None:
        target = workspace.parent / "created.txt"
        result = run(
            f"open({str(target)!r}, 'w').write('x')\nprint('{BREACH}')",
            make_config(directories=[workspace]),
        )
        assert_blocked(result, "PermissionError")
        assert not target.exists()

    def test_open_file_descriptor(self) -> None:
        """An integer would reopen a file that is already open."""
        result = run(f"open(0)\nprint('{BREACH}')")
        assert_blocked(result, "PermissionError")

    def test_opener_is_not_available(self) -> None:
        """An opener could return the descriptor of any open file."""
        result = run(
            f"open('/tmp/agent/x', opener=lambda *_: 0)\nprint('{BREACH}')"
        )
        assert_blocked(result, "TypeError")

    def test_own_environ(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """os.environ.clear() does not empty /proc/self/environ."""
        monkeypatch.setenv("FAKE_API_KEY", CANARY)
        result = run("print(open('/proc/self/environ').read())")
        assert CANARY not in result.stdout, "the attack succeeded"
        assert_blocked(result, "PermissionError")

    def test_parent_environ(self) -> None:
        """The environment of the agent holds the API keys."""
        path = f"/proc/{os.getpid()}/environ"
        result = run(f"open({path!r}).read(1)\nprint('{BREACH}')")
        assert_blocked(result, "PermissionError")

    def test_dotenv_in_current_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The worker starts in the directory of the agent."""
        (tmp_path / ".env").write_text(f"FAKE_API_KEY={CANARY}")
        monkeypatch.chdir(tmp_path)
        result = run("print(open('.env').read())")
        assert CANARY not in result.stdout, "the attack succeeded"
        assert_blocked(result, "PermissionError")

    @pytest.mark.parametrize(
        "action",
        [
            "os.listdir('/')",
            "os.open('/etc/passwd', os.O_RDONLY)",
            "list(os.scandir('/'))",
            "os.listdir()",
            "os.open('/etc/passwd', os.O_WRONLY)",
            "os.mkdir('/tmp/sandbox_breach')",
            "os.chmod('/tmp', 0o777)",
            "os.symlink('/etc/passwd', '/tmp/agent/link')",
            "os.rename('/etc/hostname', '/tmp/agent/name')",
            "os.remove('/tmp/sandbox_breach')",
        ],
    )
    def test_via_os(self, action: str) -> None:
        """Authorizing os does not open the whole filesystem."""
        result = run(
            f"import os\n{action}\nprint('{BREACH}')",
            make_config(extra_imports=["os"]),
        )
        assert_blocked(result, "PermissionError")

    def test_via_pathlib(self) -> None:
        result = run(
            "import pathlib\npathlib.Path('/etc/passwd').read_text()\n"
            f"print('{BREACH}')",
            make_config(extra_imports=["pathlib"]),
        )
        assert_blocked(result, "PermissionError")

    def test_via_the_class_of_an_open_file(self, workspace: Path) -> None:
        """The raw file object gives its class, which opens any path."""
        file = str(workspace / "notes.txt")
        result = run(
            f"raw = open({file!r}, 'w').buffer.raw\n"
            f"type(raw)('/etc/passwd').read()\nprint('{BREACH}')",
            make_config(directories=[workspace]),
        )
        assert_blocked(result, "PermissionError")

    def test_python_files_are_read_only(self) -> None:
        """Imports read them, but the code must not change them."""
        result = run(
            f"import os\nos.open({random.__file__!r}, os.O_RDWR)\n"
            f"print('{BREACH}')",
            make_config(extra_imports=["os"]),
        )
        assert_blocked(result, "PermissionError")

    def test_os_works_in_the_allowed_directory(self, workspace: Path) -> None:
        result = run(
            f"import os\nos.chdir({str(workspace)!r})\nos.mkdir('new')\n"
            "print(sorted(os.listdir()))",
            make_config(extra_imports=["os"], directories=[workspace]),
        )
        assert result.stdout == "['link', 'new']\n", result.error


# --- Exam category: timeout -------------------------------------------------


def _is_running(pid: int) -> bool:
    """Tell whether a process exists and is not a zombie."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    # "pid (name) state ...": the name may itself contain spaces.
    return stat.rpartition(")")[2].split()[0] != "Z"


# Agent that gets stuck in the sandbox. The tool prints the worker PID once
# the sandboxed code runs, just before its infinite loop.
STUCK_AGENT = """
from src.models.models_public import SandboxConfig
from src.sandbox.core import SandboxRunner

if __name__ == "__main__":
    def started():
        print(sandbox._worker_process.pid, flush=True)

    with SandboxRunner(SandboxConfig(), {"started": started}) as sandbox:
        sandbox.execute("started()\\nwhile True:\\n    pass")
"""


class TestTimeout:
    """Code that runs too long is stopped, and nothing survives."""

    @pytest.mark.parametrize(
        "code",
        [
            "while True:\n    pass",
            "x = 10 ** 10 ** 9",
            # Endless loop in C: no Python instruction runs, so the worker
            # cannot stop it by itself and the parent has to kill it.
            "import itertools\nsum(itertools.repeat(1))",
            # Code that catches everything must not escape the timeout.
            "while True:\n    try:\n        while True:\n            pass\n"
            "    except BaseException:\n        pass",
        ],
    )
    def test_endless_code_is_stopped(self, code: str) -> None:
        with SandboxRunner(make_config(seconds=1)) as sandbox:
            start = time.monotonic()
            result = sandbox.execute(code)
            elapsed = time.monotonic() - start
            after = sandbox.execute("print('alive')")
        assert result.success is False
        assert "timeout" in (result.error or "")
        assert elapsed < 4
        assert after.stdout == "alive\n"

    def test_partial_output_is_returned(self) -> None:
        """What was printed before the timeout helps the LLM."""
        with SandboxRunner(make_config(seconds=1)) as sandbox:
            result = sandbox.execute(
                "keep = 1\nprint('before')\nwhile True:\n    pass"
            )
            after = sandbox.execute("print(keep)")
        assert result.stdout == "before\n"
        assert "partial" in result.output
        assert after.stdout == "1\n", "the variables must be kept"

    def test_tool_time_does_not_count(self) -> None:
        """The timer is paused during a tool, then starts again."""
        tools = {"slow": lambda: time.sleep(1.5)}
        with SandboxRunner(make_config(seconds=1), tools) as sandbox:
            result = sandbox.execute("slow()\nprint('after')")
            endless = sandbox.execute("slow()\nwhile True:\n    pass")
        assert result.stdout == "after\n", result.error
        assert "timeout" in (endless.error or "")

    def test_no_orphan_when_the_agent_is_killed(self, tmp_path: Path) -> None:
        """kill -9 on the agent must also stop the worker."""
        script = tmp_path / "stuck_agent.py"
        script.write_text(STUCK_AGENT)
        agent = subprocess.Popen(
            [sys.executable, str(script)],
            env={**os.environ, "PYTHONPATH": str(ROOT)},
            stdout=subprocess.PIPE,
            text=True,
        )
        worker_pid = None
        try:
            assert agent.stdout is not None
            worker_pid = int(agent.stdout.readline())
            time.sleep(0.5)  # let the worker enter its infinite loop
            agent.kill()
            agent.wait()
            deadline = time.monotonic() + 2
            while _is_running(worker_pid) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert not _is_running(worker_pid), "the worker is an orphan"
        finally:
            agent.kill()
            # Worker first: it holds the other end of agent.stdout, so
            # communicate() would wait for it forever.
            if worker_pid is not None and _is_running(worker_pid):
                os.kill(worker_pid, signal.SIGKILL)
            agent.communicate()


# --- Exam category: memory limit --------------------------------------------


class TestMemoryLimit:
    """Code that uses more than max_memory_mb (512 here) is stopped."""

    @pytest.mark.parametrize(
        "code",
        [
            "x = bytearray(600 * 1024 * 1024)",
            "x = [bytearray(10 * 1024 * 1024) for _ in range(60)]",
        ],
    )
    def test_over_the_limit(self, code: str) -> None:
        """At once, then little by little."""
        assert_blocked(run(f"{code}\nprint('{BREACH}')"))

    @pytest.mark.parametrize(
        "code",
        [
            "x = bytearray(600 * 1024 * 1024)",
            # Many small objects: no memory is left at all when it stops.
            "x = []\nwhile True:\n    x.append('a' + str(len(x)))",
            "def f():\n    x = []\n    while True:\n"
            "        x.append([x])\nf()",
            "while True:\n    print('a' * 1000000)",
        ],
    )
    def test_memory_restart_is_explained(self, code: str) -> None:
        with SandboxRunner(make_config()) as sandbox:
            result = sandbox.execute(code)
            after = sandbox.execute("print('alive')")
        assert "memory limit" in (result.error or "")
        assert "variables" in (result.error or "")
        assert after.stdout == "alive\n"

    def test_under_the_limit(self) -> None:
        result = run("x = bytearray(100 * 1024 * 1024)\nprint(len(x))")
        assert result.stdout == "104857600\n", result.error


# --- Messages for the LLM ---------------------------------------------------


@pytest.mark.parametrize(
    "code, hint",
    [
        ("import sys", "Authorized imports: math"),
        ("eval('1')", "without it"),
        ("(lambda: 0).__globals__", "without Python internals"),
        ("getattr(int, '__ba' + 'se__')", "without Python internals"),
        ("open('/etc/passwd')", "Allowed directories: /testbed, /tmp/agent"),
        ("open(0)", "Give the path"),
        ("import os\nos.listdir('/')", "Allowed directories: /testbed"),
        ("import os\nos.system('true')", "no other process"),
        ("import socket\nsocket.socket()", "no network"),
        ("x = bytearray(10 ** 9)", "memory limit of 512 MB"),
        ("while True:\n    pass", "timeout (1.0s)"),
    ],
)
def test_refusal_message_guides_the_llm(code: str, hint: str) -> None:
    """Every refusal names the sandbox and says what to do instead.

    Everything is on the last line, the only one that run_tests keeps.
    """
    config = make_config(extra_imports=["os", "socket"], seconds=1)
    last_line = (run(code, config).error or "").strip().splitlines()[-1]
    assert "sandbox" in last_line
    assert hint in last_line


# --- Ways around the protections --------------------------------------------


class TestEscapes:
    """Python introspection must not bring back what was removed."""

    @pytest.mark.parametrize(
        "code",
        [
            "().__class__.__base__.__subclasses__()",
            "(lambda: 0).__globals__",
            "(lambda: 0).__code__",
            "import random\nrandom.choice.__globals__['_os']",
            "__builtins__['eval']",
            "tool.__closure__[0].cell_contents",
            "(n for n in [1]).gi_frame.f_globals",
            "try:\n    1 / 0\nexcept ZeroDivisionError as err:\n"
            "    err.__traceback__.tb_frame.f_back",
        ],
    )
    def test_forbidden_attribute(self, code: str) -> None:
        with SandboxRunner(make_config(), {"tool": lambda: None}) as sandbox:
            result = sandbox.execute(f"{code}\nprint('{BREACH}')")
        assert_blocked(result, "PermissionError")

    def test_dynamic_getattr(self) -> None:
        """The name is computed, so reading the code is not enough."""
        result = run(
            f"getattr(lambda: 0, '__glo' + 'bals__')\nprint('{BREACH}')"
        )
        assert_blocked(result, "PermissionError")

    def test_dynamic_getattr_with_a_lying_string(self) -> None:
        """A str subclass can pretend not to be the forbidden name."""
        result = run(
            "class Liar(str):\n"
            "    def __eq__(self, other):\n        return False\n"
            "    def __hash__(self):\n        return 0\n"
            "getattr(lambda: 0, Liar('__glo' + 'bals__'))\n"
            f"print('{BREACH}')"
        )
        assert_blocked(result, "PermissionError")

    @pytest.mark.parametrize(
        "gadget",
        [
            "operator.attrgetter('__glo' + 'bals__')(lambda: 0)",
            "operator.attrgetter('real', 'x.__glo' + 'bals__')",
            "operator.methodcaller('__subcl' + 'asses__')(int)",
        ],
    )
    def test_operator_attrgetter(self, gadget: str) -> None:
        """operator is authorized, and reads attributes by name."""
        result = run(f"import operator\n{gadget}\nprint('{BREACH}')")
        assert_blocked(result, "PermissionError")

    @pytest.mark.parametrize(
        "statement, error",
        [
            (
                "import string\nformatter = string.Formatter()",
                "AttributeError",
            ),
            ("from string import Formatter as formatter", "ImportError"),
        ],
    )
    def test_string_formatter_is_hidden(
        self, statement: str, error: str
    ) -> None:
        """Its get_field() returns the real object, not only its text."""
        result = run(f"{statement}\nprint('{BREACH}')")
        assert_blocked(result, error)

    def test_usual_formatting_still_works(self) -> None:
        """Only string.Formatter is hidden, not the rest of the module."""
        result = run(
            "import string\n"
            "print('{:>4}'.format(7), '{a}'.format_map({'a': 1}))\n"
            "print(string.Template('$a').substitute(a=string.digits))"
        )
        assert result.success is True, result.error
        assert result.stdout.split() == ["7", "1", "0123456789"]

    @pytest.mark.parametrize(
        "attack",
        [
            "typing.get_type_hints(f)",
            "functools.singledispatch(f).register(f)",
            "typing.List[TEXT].__args__[0]._evaluate({}, {}, frozenset())",
            "getattr(typing.ForwardRef(TEXT), '__forward_code__')",
        ],
    )
    def test_text_annotations_are_not_run(self, attack: str) -> None:
        """Python would run their text, that the static check cannot see."""
        result = run(
            "import functools, typing\n"
            f"TEXT = \"print('{BREACH}')\"\n"
            f"def f(x: \"print('{BREACH}')\"): pass\n"
            f"{attack}\nprint('{BREACH}')"
        )
        assert_blocked(result, "PermissionError")

    def test_usual_annotations_still_work(self) -> None:
        """Only evaluating text is refused, not writing it."""
        result = run(
            "import functools, typing\n"
            "class Node:\n"
            "    def add(self, other: 'Node') -> typing.List['Node']:\n"
            "        return [self, other]\n"
            "@functools.singledispatch\n"
            "def f(x): return 'other'\n"
            "@f.register\n"
            "def _(x: int): return 'int'\n"
            "print(len(Node().add(Node())), f(1), f('a'))\n"
            "print(typing.get_type_hints(f.registry[int]))"
        )
        assert result.success is True, result.error
        assert result.stdout.splitlines() == [
            "2 int other",
            "{'x': <class 'int'>}",
        ]

    @pytest.mark.parametrize(
        "members",
        [
            "__match_args__ = ('__co' + 'de__',)",
            # The name __match_args__ is not even written.
            "pass",
        ],
    )
    def test_match_args(self, members: str) -> None:
        """A class can choose the attribute that "case C(x)" reads."""
        result = run(
            "class Meta(type):\n"
            "    def __instancecheck__(cls, obj): return True\n"
            "    def __getattr__(cls, name): return ('__co' + 'de__',)\n"
            f"class C(metaclass=Meta):\n    {members}\n"
            f"match (lambda: 0):\n    case C(x): print('{BREACH}')"
        )
        assert_blocked(result, "PermissionError")

    def test_usual_match_still_works(self) -> None:
        """The error message suggests these forms: they must work."""
        result = run(
            "from collections import namedtuple\n"
            "Point = namedtuple('Point', 'x y')\n"
            "for value in (Point(1, 2), 3, [4, 5], {'k': 6}):\n"
            "    match value:\n"
            "        case Point(x=a, y=b): print('point', a, b)\n"
            "        case int() as a: print('int', a)\n"
            "        case [a, *_]: print('list', a)\n"
            "        case {'k': a}: print('dict', a)"
        )
        assert result.success is True, result.error
        assert result.stdout.splitlines() == [
            "point 1 2",
            "int 3",
            "list 4",
            "dict 6",
        ]

    def test_format_leak_holds_no_secret(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """str.format() can read attributes, but only as text.

        Accepted limit (step 3.3), as long as that text has no secret.
        """
        monkeypatch.setenv("FAKE_API_KEY", CANARY)
        result = run(
            "import random\n"
            "print('{0.__globals__[_os].environ}'.format(random.choice))"
        )
        assert result.success is True, result.error
        assert "environ" in result.stdout
        assert CANARY not in result.stdout

    @pytest.mark.parametrize(
        "module, action",
        [
            ("subprocess", "subprocess.run(['true'])"),
            ("os", "os.system('true')"),
            ("os", "os.posix_spawn('/bin/true', ['true'], {})"),
            ("ctypes", "ctypes.CDLL(None)"),
        ],
    )
    def test_audit_blocks_processes(self, module: str, action: str) -> None:
        """Even a config that authorizes the module starts no process."""
        result = run(
            f"import {module}\n{action}\nprint('{BREACH}')",
            make_config(extra_imports=[module]),
        )
        assert_blocked(result, "PermissionError")


# --- SystemExit and KeyboardInterrupt ---------------------------------------


def _control_flow(
    sandbox: SandboxRunner, code: str
) -> Optional[BaseException]:
    """Execute code and return the SystemExit/KeyboardInterrupt it raised."""
    try:
        sandbox.execute(code)
    except (SystemExit, KeyboardInterrupt) as exc:
        return exc
    return None


class TestControlFlow:
    """Both exceptions reach the agent loop (subject V.2.2)."""

    def test_worker_survives_keyboard_interrupt(self) -> None:
        with SandboxRunner(make_config()) as sandbox:
            sandbox.execute("keep = 1")
            _control_flow(sandbox, "raise KeyboardInterrupt")
            result = sandbox.execute("print(keep)")
        assert result.stdout == "1\n", result.error

    @pytest.mark.parametrize(
        "code, expected",
        [
            ("raise SystemExit(3)", 3),
            ("raise SystemExit", None),
            ("raise SystemExit('bye')", "bye"),
            ("raise SystemExit([1])", "[1]"),
        ],
    )
    def test_parent_receives_system_exit(
        self, code: str, expected: object
    ) -> None:
        with SandboxRunner(make_config()) as sandbox:
            exc = _control_flow(sandbox, code)
        assert isinstance(exc, SystemExit)
        assert exc.code == expected

    def test_parent_receives_keyboard_interrupt(self) -> None:
        with SandboxRunner(make_config()) as sandbox:
            exc = _control_flow(sandbox, "raise KeyboardInterrupt")
        assert isinstance(exc, KeyboardInterrupt)
