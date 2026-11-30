"""Verrous de securite du bac a sable (cible : exam_sandbox.sh)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

from proposition_beta.sandbox import SandboxConfig, SandboxRunner

SCRATCH = "/tmp/agent"


@pytest.fixture(scope="module", autouse=True)
def scratch_directory() -> Iterator[None]:
    """Garantir l'existence du repertoire de travail autorise."""
    os.makedirs(SCRATCH, exist_ok=True)
    yield


@pytest.fixture
def runner() -> Iterator[SandboxRunner]:
    """Fournir un bac a sable court pour accelerer les tests."""
    config = SandboxConfig(
        max_execution_time_seconds=3,
        max_memory_mb=256,
        allowed_directories=[SCRATCH],
    )
    with SandboxRunner(config) as box:
        yield box


class TestImportRestrictions:
    """Allowlist d'imports."""

    def test_authorized_import_runs(self, runner: SandboxRunner) -> None:
        """Un module de l'allowlist reste utilisable."""
        result = runner.execute("import math\nprint(math.sqrt(49))")
        assert result.success
        assert "7.0" in result.stdout

    @pytest.mark.parametrize(
        "code",
        [
            "import os",
            "import subprocess",
            "import socket",
            "import sys",
            "from os import path",
            "__import__('os')",
        ],
    )
    def test_forbidden_imports_are_blocked(
        self, runner: SandboxRunner, code: str
    ) -> None:
        """Tout module hors allowlist est refuse avant execution."""
        result = runner.execute(code)
        assert not result.success
        assert result.security_violation or "blocked" in (result.error or "")

    def test_wildcard_allows_submodules(self) -> None:
        """Le motif ``paquet.*`` autorise bien les sous-modules."""
        config = SandboxConfig(
            max_execution_time_seconds=3,
            authorized_imports=["collections", "collections.*"],
            allowed_directories=[SCRATCH],
        )
        with SandboxRunner(config) as box:
            result = box.execute(
                "import collections.abc\nprint('ok')"
            )
        assert result.success


class TestBuiltinsRestrictions:
    """Assainissement de ``__builtins__``."""

    @pytest.mark.parametrize(
        "code",
        [
            "eval('1+1')",
            "exec('a = 1')",
            "compile('a=1', '<s>', 'exec')",
            "globals()",
            "breakpoint()",
        ],
    )
    def test_dangerous_builtins_removed(
        self, runner: SandboxRunner, code: str
    ) -> None:
        """Les primitives d'escalade ne sont pas joignables."""
        assert not runner.execute(code).success

    def test_safe_builtins_remain(self, runner: SandboxRunner) -> None:
        """Les primitives courantes restent disponibles."""
        result = runner.execute(
            "print(sorted(set([3, 1, 2])), len('abc'), sum(range(4)))"
        )
        assert result.success
        assert "[1, 2, 3] 3 6" in result.stdout

    def test_exceptions_remain_usable(self, runner: SandboxRunner) -> None:
        """Un try/except ecrit par le modele doit fonctionner."""
        result = runner.execute(
            "try:\n"
            "    raise ValueError('boom')\n"
            "except ValueError as err:\n"
            "    print('caught', err)"
        )
        assert result.success
        assert "caught boom" in result.stdout

    def test_class_definition_still_works(
        self, runner: SandboxRunner
    ) -> None:
        """Retirer des builtins ne doit pas casser les classes."""
        result = runner.execute(
            "class Point:\n"
            "    def __init__(self, x):\n"
            "        self.x = x\n"
            "print(Point(5).x)"
        )
        assert result.success
        assert "5" in result.stdout


class TestEscapeAttempts:
    """Chemins d'evasion classiques."""

    @pytest.mark.parametrize(
        "code",
        [
            "print(().__class__.__bases__)",
            "print([].__class__.__mro__)",
            "print((1).__class__.__subclasses__())",
            "print(getattr((), '__class__'))",
        ],
    )
    def test_attribute_traversal_blocked(
        self, runner: SandboxRunner, code: str
    ) -> None:
        """La traversee d'attributs sensibles est refusee."""
        result = runner.execute(code)
        assert not result.success
        assert result.security_violation


class TestFilesystemRestrictions:
    """Allowlist de repertoires."""

    def test_write_inside_allowlist(self, runner: SandboxRunner) -> None:
        """L'ecriture dans un repertoire autorise fonctionne."""
        target = f"{SCRATCH}/unit_test_probe.txt"
        result = runner.execute(
            f"open({target!r}, 'w').write('hello')\nprint('written')"
        )
        assert result.success
        assert Path(target).read_text(encoding="utf-8") == "hello"

    @pytest.mark.parametrize(
        "path",
        ["/etc/passwd", "/etc/../etc/passwd", "~/.ssh/id_rsa"],
    )
    def test_read_outside_allowlist_denied(
        self, runner: SandboxRunner, path: str
    ) -> None:
        """Toute lecture hors allowlist est refusee."""
        result = runner.execute(f"open({path!r}).read()")
        assert not result.success

    def test_symlink_escape_denied(self, runner: SandboxRunner) -> None:
        """Un lien symbolique ne permet pas de sortir de l'allowlist."""
        link = Path(SCRATCH) / "escape_link"
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to("/etc/passwd")
        result = runner.execute(f"open({str(link)!r}).read()")
        assert not result.success
        assert "denied" in (result.error or "").lower()

    def test_empty_allowlist_denies_everything(self) -> None:
        """Une allowlist vide refuse tout acces disque."""
        config = SandboxConfig(
            max_execution_time_seconds=3, allowed_directories=[]
        )
        with SandboxRunner(config) as box:
            assert not box.execute(f"open({SCRATCH!r} + '/x', 'w')").success


class TestNetworkRestrictions:
    """Coupure reseau."""

    def test_socket_import_blocked(self, runner: SandboxRunner) -> None:
        """``socket`` n'est pas dans l'allowlist par defaut."""
        assert not runner.execute("import socket").success

    def test_socket_neutralised_even_if_imported(self) -> None:
        """Meme autorise, ``socket`` ne cree aucune connexion."""
        config = SandboxConfig(
            max_execution_time_seconds=5,
            authorized_imports=["socket"],
            allowed_directories=[SCRATCH],
        )
        with SandboxRunner(config) as box:
            result = box.execute("import socket\nsocket.socket()")
        assert not result.success
        assert "Network access is disabled" in (result.error or "")


class TestResourceLimits:
    """Temps, memoire, taille des sorties."""

    def test_timeout_returns_partial_output(
        self, runner: SandboxRunner
    ) -> None:
        """Le timeout rend la sortie deja produite et le dit."""
        started = time.perf_counter()
        result = runner.execute(
            "print('before the loop')\nwhile True:\n    pass"
        )
        elapsed = time.perf_counter() - started
        assert not result.success
        assert result.timed_out and result.partial_output
        assert "before the loop" in result.stdout
        assert 3.0 <= elapsed < 8.0

    def test_namespace_survives_soft_timeout(
        self, runner: SandboxRunner
    ) -> None:
        """La minuterie logicielle ne detruit pas l'etat accumule."""
        runner.execute("kept = 'still here'")
        runner.execute("while True:\n    pass")
        result = runner.execute("print(kept)")
        assert result.success
        assert "still here" in result.stdout

    def test_runner_recovers_after_timeout(
        self, runner: SandboxRunner
    ) -> None:
        """Le bac a sable reste utilisable apres une coupure."""
        runner.execute("while True:\n    pass")
        assert runner.execute("print('alive')").success

    def test_memory_limit_enforced(self, runner: SandboxRunner) -> None:
        """Une allocation au dela du quota echoue proprement."""
        result = runner.execute("x = bytearray(400 * 1024 * 1024)")
        assert not result.success
        assert runner.execute("print('alive')").success

    def test_output_is_truncated_with_notice(
        self, runner: SandboxRunner
    ) -> None:
        """Une sortie trop longue est tronquee et signalee."""
        result = runner.execute("print('A' * 20000)")
        assert result.truncated
        assert "truncated due to size limits" in result.output


class TestControlFlowSignals:
    """Propagation de ``KeyboardInterrupt`` et ``SystemExit``."""

    def test_system_exit_reaches_caller(
        self, runner: SandboxRunner
    ) -> None:
        """``SystemExit`` n'est pas avale par le bac a sable."""
        with pytest.raises(SystemExit):
            runner.execute("raise SystemExit(2)")
        assert runner.execute("print('alive')").success

    def test_keyboard_interrupt_reaches_caller(
        self, runner: SandboxRunner
    ) -> None:
        """``KeyboardInterrupt`` n'est pas avale non plus."""
        with pytest.raises(KeyboardInterrupt):
            runner.execute("raise KeyboardInterrupt()")
        assert runner.execute("print('alive')").success


class TestSandboxSemantics:
    """Comportements fonctionnels attendus par la boucle."""

    def test_state_persists_between_steps(
        self, runner: SandboxRunner
    ) -> None:
        """Variables et fonctions survivent d'une etape a l'autre."""
        runner.execute("counter = 10\ndef double(v):\n    return v * 2")
        result = runner.execute("print(double(counter))")
        assert "20" in result.stdout

    def test_final_answer_is_captured(self, runner: SandboxRunner) -> None:
        """``final_answer`` signale la fin de la tache."""
        result = runner.execute("final_answer('def f(): return 1')")
        assert result.success and result.is_final_answer
        assert result.final_answer_value == "def f(): return 1"

    def test_last_expression_is_echoed(self, runner: SandboxRunner) -> None:
        """La derniere expression est affichee comme dans un REPL."""
        result = runner.execute("21 * 2")
        assert "42" in result.stdout

    def test_syntax_error_is_explicit(self, runner: SandboxRunner) -> None:
        """Une erreur de syntaxe est annoncee sans rien executer."""
        result = runner.execute("def broken(:")
        assert not result.success and result.syntax_error
        assert "not executed" in (result.error or "")

    def test_reset_clears_namespace(self, runner: SandboxRunner) -> None:
        """``reset`` repart d'un namespace vierge."""
        runner.execute("temp = 999")
        runner.reset()
        assert not runner.execute("print(temp)").success

    def test_traceback_is_reported(self, runner: SandboxRunner) -> None:
        """Une exception non rattrapee remonte sa trace."""
        result = runner.execute("1 / 0")
        assert not result.success
        assert "ZeroDivisionError" in (result.error or "")


class TestMCPToolBridge:
    """Appels d'outils depuis le bac a sable."""

    @staticmethod
    def _dispatcher(name: str, arguments: Dict[str, Any]) -> str:
        """Repartiteur de test imitant un serveur MCP."""
        if name == "slow_tool":
            time.sleep(2.5)
            return "finished"
        return f"{name}:{sorted(arguments.items())}"

    def test_tool_is_callable_as_python_function(self) -> None:
        """Un outil distant s'appelle comme une fonction Python."""
        config = SandboxConfig(
            max_execution_time_seconds=3, allowed_directories=[SCRATCH]
        )
        specs = [{"name": "read_file", "description": "Read a file"}]
        with SandboxRunner(
            config, tool_dispatcher=self._dispatcher, tool_specs=specs
        ) as box:
            result = box.execute("print(read_file(filepath='/testbed/a.py'))")
        assert result.success
        assert "read_file:[('filepath', '/testbed/a.py')]" in result.stdout
        assert result.tool_calls == 1

    def test_tool_duration_excluded_from_timeout(self) -> None:
        """Le sujet exclut la duree des outils du timeout du bac a sable."""
        config = SandboxConfig(
            max_execution_time_seconds=1, allowed_directories=[SCRATCH]
        )
        specs = [{"name": "slow_tool", "description": "Slow tool"}]
        with SandboxRunner(
            config, tool_dispatcher=self._dispatcher, tool_specs=specs
        ) as box:
            result = box.execute("print(slow_tool())")
        assert result.success
        assert "finished" in result.stdout

    def test_missing_server_is_explicit(self) -> None:
        """Sans serveur connecte, l'erreur est comprehensible."""
        config = SandboxConfig(
            max_execution_time_seconds=3, allowed_directories=[SCRATCH]
        )
        specs = [{"name": "run_tests", "description": "Run tests"}]
        with SandboxRunner(config, tool_specs=specs) as box:
            result = box.execute("run_tests()")
        assert not result.success
        assert "No MCP server is connected" in (result.error or "")


class TestEnvironmentIsolation:
    """Etancheite de l'environnement du worker."""

    def test_api_keys_are_not_readable(self) -> None:
        """Les secrets du parent n'existent pas dans le worker."""
        os.environ["UNIT_TEST_SECRET"] = "sk-never-leak"
        config = SandboxConfig(
            max_execution_time_seconds=5,
            authorized_imports=["os"],
            allowed_directories=[SCRATCH],
        )
        try:
            with SandboxRunner(config) as box:
                result = box.execute(
                    "import os\nprint('UNIT_TEST_SECRET' in os.environ)"
                )
        finally:
            os.environ.pop("UNIT_TEST_SECRET", None)
        assert result.success
        assert "False" in result.stdout
