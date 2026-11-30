"""Processus enfant executant le code non sur (point d'entree autonome).

Lance par ``SandboxRunner`` avec ``python -I worker.py <racine_du_projet>``.
Le mode isole ignore ``PYTHONPATH`` et le site utilisateur ; la racine du
projet est donc injectee explicitement dans ``sys.path``.

Sequence de demarrage, dans cet ordre precis :

1. detourner le descripteur 1 : le protocole parle sur un descripteur prive,
   et tout ``print`` ou ``os.write(1, ...)`` du code sandboxe part vers la
   sortie d'erreur plutot que de corrompre les trames ;
2. purger l'environnement (les cles d'API ne doivent jamais etre lisibles) ;
3. couper le reseau ;
4. interdire les fichiers core et plafonner la memoire ;
5. construire le namespace : builtins assainis, ``final_answer``, proxys
   d'outils MCP.

Le worker ne depend pas de Pydantic : il recoit sa configuration en JSON.
"""

from __future__ import annotations

import ast
import io
import os
import sys
import time
import traceback
from typing import Any, Callable, Dict, List


def _install_private_protocol_channel() -> int:
    """Isoler le canal de protocole du flux de sortie standard.

    Returns:
        Le descripteur prive sur lequel ecrire les trames.
    """
    protocol_fd = os.dup(1)
    os.dup2(2, 1)
    return protocol_fd


def _bootstrap_import_path() -> None:
    """Rendre le paquet du projet importable malgre le mode isole."""
    if len(sys.argv) < 2:
        raise SystemExit("worker.py expects the project root as argv[1]")
    sys.path.insert(0, sys.argv[1])


class _BoundedTextBuffer(io.TextIOBase):
    """Tampon texte plafonne, pour ne jamais saturer la RAM du worker.

    Un ``while True: print('x')`` produirait sinon des centaines de
    megaoctets avant la coupure de la minuterie.
    """

    def __init__(self, limit: int) -> None:
        """Initialiser le tampon avec sa taille maximale en caracteres."""
        super().__init__()
        self._chunks: List[str] = []
        self._length = 0
        self._limit = max(limit, 0)
        self.overflowed = False
        self.total_written = 0

    def writable(self) -> bool:
        """Le tampon accepte l'ecriture."""
        return True

    def write(self, text: str) -> int:
        """Accumuler le texte jusqu'au plafond, puis l'ignorer."""
        self.total_written += len(text)
        if self._length >= self._limit:
            self.overflowed = True
            return len(text)
        room = self._limit - self._length
        if len(text) > room:
            self._chunks.append(text[:room])
            self._length = self._limit
            self.overflowed = True
        else:
            self._chunks.append(text)
            self._length += len(text)
        return len(text)

    def getvalue(self) -> str:
        """Retourner le texte accumule."""
        return "".join(self._chunks)


class SandboxWorker:
    """Boucle de service du processus enfant."""

    def __init__(self, protocol_fd: int) -> None:
        """Preparer le worker sur son canal de protocole prive."""
        from proposition_beta.sandbox import protocol

        self._protocol = protocol
        self._out_fd = protocol_fd
        self._reader = protocol.FrameReader(0)
        self._config: Dict[str, Any] = {}
        self._globals: Dict[str, Any] = {}
        self._builtins: Dict[str, Any] = {}
        self._analyzer: Any = None
        self._limits: Any = None
        self._timeout_type: type[BaseException] = BaseException
        self._tool_calls = 0
        self._tool_specs: List[Dict[str, Any]] = []

    # ---------------------------------------------------------------- setup

    def bootstrap(self) -> None:
        """Lire la trame d'amorcage puis verrouiller le processus."""
        frame = self._reader.read_frame()
        if frame.get("cmd") != "BOOTSTRAP":
            raise SystemExit("First frame must be BOOTSTRAP")

        self._config = frame.get("config", {})
        tool_specs: List[Dict[str, Any]] = frame.get("tools", [])

        from proposition_beta.sandbox.builtins_guard import BuiltinsGuard
        from proposition_beta.sandbox.fs_guard import FileSystemGuard
        from proposition_beta.sandbox.limits import (
            ResourceLimits,
            SandboxTimeout,
        )
        from proposition_beta.sandbox.security import ASTSecurityAnalyzer

        self._limits = ResourceLimits
        self._timeout_type = SandboxTimeout

        ResourceLimits.scrub_environment()
        ResourceLimits.disable_network()
        ResourceLimits.limit_core_dumps()
        ResourceLimits.install_timeout_handler()

        fs_guard = FileSystemGuard(
            self._config.get("allowed_directories", [])
        )
        self._analyzer = ASTSecurityAnalyzer(
            self._config.get("authorized_imports", [])
        )
        self._builtins = BuiltinsGuard(
            self._config.get("authorized_imports", []),
            fs_guard,
        ).build()

        self._reset_namespace(tool_specs)

        # La limite memoire vient en dernier : les imports ci-dessus doivent
        # pouvoir se faire sans etre comptes dans le quota du code sandboxe.
        ResourceLimits.apply_memory_limit(
            int(self._config.get("max_memory_mb", 512))
        )
        self._send({"type": "ready"})

    def _reset_namespace(self, tool_specs: List[Dict[str, Any]]) -> None:
        """Reconstruire un namespace d'execution propre."""
        from src.core.exceptions import FinalAnswerSignal

        def final_answer(answer: Any) -> None:
            """Primitive native du bac a sable : soumettre la reponse.

            Ce n'est pas un outil MCP : elle est toujours presente, quel que
            soit le serveur connecte.
            """
            raise FinalAnswerSignal(str(answer))

        namespace: Dict[str, Any] = {
            "__name__": "__main__",
            "__doc__": None,
            "__builtins__": self._builtins,
            "final_answer": final_answer,
        }
        for spec in tool_specs:
            name = spec.get("name", "")
            if name:
                namespace[name] = self._make_tool_proxy(spec)
        self._globals = namespace
        self._tool_specs = tool_specs

    # ----------------------------------------------------------- tool proxy

    def _make_tool_proxy(self, spec: Dict[str, Any]) -> Callable[..., Any]:
        """Fabriquer la fonction Python qui relaie un outil MCP au parent.

        L'outil s'execute cote parent, hors du bac a sable. Le sujet precise
        que ces actions ne sont pas soumises au timeout du bac a sable : la
        minuterie est donc suspendue pendant l'appel, puis rearmee avec le
        temps restant.
        """
        tool_name = str(spec.get("name", ""))

        def tool_proxy(*args: Any, **kwargs: Any) -> Any:
            """Relais synchrone vers un outil MCP du processus parent."""
            if args:
                raise TypeError(
                    f"{tool_name}() only accepts keyword arguments, "
                    f"for example {tool_name}(path='/testbed/a.py')."
                )
            remaining = self._limits.stop_timer()
            self._tool_calls += 1
            try:
                self._send({
                    "type": "tool_call",
                    "name": tool_name,
                    "arguments": kwargs,
                })
                # Pas d'echeance : un outil peut lancer une suite de tests.
                response = self._reader.read_frame(deadline=None)
            finally:
                if remaining > 0:
                    self._limits.start_timer(remaining)

            if response.get("type") != "tool_result":
                raise RuntimeError(
                    f"Unexpected answer to tool call {tool_name!r}."
                )
            if response.get("error"):
                raise RuntimeError(
                    f"Tool {tool_name!r} failed: {response['error']}"
                )
            return response.get("result")

        tool_proxy.__name__ = tool_name or "tool_proxy"
        tool_proxy.__doc__ = str(spec.get("description", ""))
        return tool_proxy

    # ------------------------------------------------------------ execution

    def _execute(self, code: str) -> Dict[str, Any]:
        """Executer un fragment et composer la reponse destinee au parent."""
        from src.core.exceptions import FinalAnswerSignal, SandboxSecurityError

        limit = int(self._config.get("max_output_chars", 4000))
        stdout_buffer = _BoundedTextBuffer(limit)
        stderr_buffer = _BoundedTextBuffer(limit)
        started = time.perf_counter()
        self._tool_calls = 0

        payload: Dict[str, Any] = {
            "type": "result",
            "success": True,
            "is_final_answer": False,
            "final_answer_value": None,
            "error": None,
            "timed_out": False,
            "security_violation": False,
            "syntax_error": False,
        }

        try:
            self._analyzer.analyze(code)
            compiled = self._compile(code)
        except SyntaxError as err:
            payload.update(
                success=False,
                syntax_error=True,
                error=(
                    f"SyntaxError: {err.msg} (line {err.lineno}). Your code "
                    "was not executed. Fix the syntax and resend one "
                    "complete code block."
                ),
            )
            payload.update(self._finish(stdout_buffer, stderr_buffer, started))
            return payload
        except SandboxSecurityError as err:
            payload.update(
                success=False,
                security_violation=True,
                error=str(err),
            )
            payload.update(self._finish(stdout_buffer, stderr_buffer, started))
            return payload

        import contextlib

        self._limits.start_timer(
            float(self._config.get("max_execution_time_seconds", 30))
        )
        try:
            with contextlib.redirect_stdout(stdout_buffer):
                with contextlib.redirect_stderr(stderr_buffer):
                    self._run_compiled(compiled)
        except FinalAnswerSignal as signal:
            payload.update(
                is_final_answer=True,
                final_answer_value=signal.answer,
            )
        except self._timeout_type:
            payload.update(
                success=False,
                timed_out=True,
                error=(
                    "Execution hit the "
                    f"{self._config.get('max_execution_time_seconds')}s "
                    "timeout and was stopped. The output below is partial."
                ),
            )
        except (KeyboardInterrupt, SystemExit) as signal:
            # Le sujet impose que ces signaux remontent jusqu'a la boucle de
            # l'agent : on ne les avale pas, on les fait traverser l'IPC.
            self._limits.stop_timer()
            self._send({
                "type": "control",
                "signal": type(signal).__name__,
                "detail": str(signal),
            })
            raise
        except BaseException:
            payload.update(
                success=False,
                error=traceback.format_exc(limit=8),
            )
        finally:
            self._limits.stop_timer()

        payload.update(self._finish(stdout_buffer, stderr_buffer, started))
        return payload

    @staticmethod
    def _compile(code: str) -> tuple[Any, Any]:
        """Compiler le code en separant une eventuelle expression finale.

        Permet au REPL comme a la boucle d'afficher la valeur de la derniere
        expression, a la maniere d'un interpreteur interactif.
        """
        tree = ast.parse(code)
        tail = None
        if tree.body and isinstance(tree.body[-1], ast.Expr):
            tail_node = tree.body.pop()
            assert isinstance(tail_node, ast.Expr)
            expression = ast.Expression(body=tail_node.value)
            ast.copy_location(expression, tail_node)
            tail = compile(expression, "<sandbox>", "eval")
        body = compile(tree, "<sandbox>", "exec")
        return body, tail

    def _run_compiled(self, compiled: tuple[Any, Any]) -> None:
        """Executer le corps puis, le cas echeant, la derniere expression."""
        body, tail = compiled
        exec(body, self._globals)
        if tail is not None:
            value = eval(tail, self._globals)
            if value is not None:
                print(repr(value))

    def _finish(
        self,
        stdout_buffer: _BoundedTextBuffer,
        stderr_buffer: _BoundedTextBuffer,
        started: float,
    ) -> Dict[str, Any]:
        """Assembler sorties, troncature et duree."""
        stdout_text = stdout_buffer.getvalue()
        stderr_text = stderr_buffer.getvalue()
        return {
            "stdout": stdout_text,
            "stderr": stderr_text,
            "stdout_overflowed": stdout_buffer.overflowed,
            "stderr_overflowed": stderr_buffer.overflowed,
            "stdout_total_chars": stdout_buffer.total_written,
            "execution_time_ms": (time.perf_counter() - started) * 1000.0,
            "tool_calls": self._tool_calls,
        }

    # ----------------------------------------------------------- main loop

    def serve(self) -> None:
        """Traiter les commandes du parent jusqu'a l'arret."""
        while True:
            try:
                frame = self._reader.read_frame()
            except (EOFError, OSError):
                return

            command = frame.get("cmd")
            if command == "EXECUTE":
                self._send(self._execute(str(frame.get("code", ""))))
            elif command == "RESET":
                self._reset_namespace(self._tool_specs)
                self._send({"type": "reset_done"})
            elif command == "SHUTDOWN":
                return
            else:
                self._send({
                    "type": "result",
                    "success": False,
                    "error": f"Unknown command {command!r}.",
                    "stdout": "",
                    "stderr": "",
                    "execution_time_ms": 0.0,
                })

    def _send(self, payload: Dict[str, Any]) -> None:
        """Emettre une trame vers le parent."""
        self._protocol.write_frame(self._out_fd, payload)


def main() -> int:
    """Point d'entree du processus worker."""
    protocol_fd = _install_private_protocol_channel()
    _bootstrap_import_path()

    worker = SandboxWorker(protocol_fd)
    try:
        worker.bootstrap()
        worker.serve()
    except (EOFError, BrokenPipeError):
        return 0
    except SystemExit:
        return 0
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
