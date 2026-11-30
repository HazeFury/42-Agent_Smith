"""``SandboxRunner`` : pilotage du processus worker depuis le parent.

Choix d'architecture, en reponse au sujet (Section V.2) :

- **Processus separe, pas thread** : seul moyen de tuer du code emballe et
  d'imposer un quota memoire.
- **``subprocess`` et non ``multiprocessing``** : ``multiprocessing.Pipe``
  desserialise du pickle, ce qui ferait d'une compromission du worker une
  execution de code arbitraire dans le parent. ``subprocess`` permet en plus
  de controler ``env`` (les cles d'API n'entrent jamais dans l'enfant) et
  d'ouvrir une session dediee pour tuer tout le groupe de processus.
- **Worker persistant** : le namespace survit d'une etape a l'autre, comme
  l'exige le sujet pour le mode code-agent et le REPL.
- **Timeout a deux niveaux** : une minuterie logicielle dans le worker rend
  une sortie *partielle*, puis une echeance dure cote parent tue le groupe
  si le worker ne repond plus (boucle C ininterruptible, par exemple).
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import (
    Any,
    Callable,
    Coroutine,
    Dict,
    List,
    NoReturn,
    Optional,
    TypeVar,
)

from proposition_beta.sandbox import protocol
from proposition_beta.sandbox.config import SandboxConfig
from proposition_beta.sandbox.mcp import (
    MCPClient,
    MCPToolDefinition,
    build_tool_manual,
)
from proposition_beta.sandbox.result import SandboxExecutionResult
from src.core.exceptions import AgentSmithException, MCPCommunicationError
from src.core.logger import get_logger

logger = get_logger(__name__)

#: Signature du repartiteur d'outils fourni par la couche MCP.
ToolDispatcher = Callable[[str, Dict[str, Any]], str]

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_WORKER_PATH = Path(__file__).resolve().parent / "worker.py"

#: Variables d'environnement transmises au worker. Volontairement minimal.
_WORKER_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "TZ")


_T = TypeVar("_T")


class SandboxStartupError(AgentSmithException):
    """Le processus worker n'a pas pu demarrer."""


class _AsyncBridge:
    """Boucle asyncio dediee, hebergee dans son propre thread.

    Le client MCP est asynchrone, alors que ``execute`` est synchrone et
    tourne le plus souvent dans un thread de travail (``asyncio.to_thread``
    cote boucle agentique). Lui donner sa propre boucle resout deux
    problemes d'un coup :

    - **pas d'interblocage** : la boucle qui sert les appels d'outils n'est
      jamais celle de l'agent, donc l'une n'attend jamais l'autre ;
    - **contexte unique** : toutes les coroutines MCP s'executent dans la
      meme boucle et le meme thread, ce qu'exigent les sessions MCP
      construites sur des groupes de taches anyio.
    """

    def __init__(self) -> None:
        """Demarrer la boucle dediee en arriere-plan."""
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_forever,
            name="sandbox-mcp",
            daemon=True,
        )
        self._thread.start()

    def _run_forever(self) -> None:
        """Faire tourner la boucle jusqu'a l'arret."""
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(
        self,
        coroutine: Coroutine[Any, Any, _T],
        timeout: Optional[float] = None,
    ) -> _T:
        """Executer une coroutine sur la boucle dediee et attendre.

        Args:
            coroutine: Coroutine a executer.
            timeout: Echeance en secondes. ``None`` attend indefiniment,
                ce qui est le comportement voulu pour un appel d'outil :
                le sujet exclut sa duree du timeout du bac a sable.
        """
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        return future.result(timeout)

    def close(self) -> None:
        """Arreter la boucle dediee et son thread."""
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5.0)
        if not self._loop.is_running():
            self._loop.close()


class SandboxRunner:
    """Execute du code non sur dans un worker isole et persistant.

    Attributes:
        config: Limites et allowlists appliquees au worker.
    """

    def __init__(
        self,
        config: Optional[SandboxConfig] = None,
        mcp_client: Optional[MCPClient] = None,
        tool_dispatcher: Optional[ToolDispatcher] = None,
        tool_specs: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Preparer le bac a sable et demarrer le worker.

        Args:
            config: Configuration du bac a sable (defauts du sujet sinon).
            mcp_client: Client MCP dont la sandbox prend la propriete. Elle
                s'y connecte via ``connect_mcp``, en derive les outils du
                namespace et le manuel du prompt, et le ferme dans
                ``close``. Le client reste dans le processus parent, aux
                cotes du worker et jamais dedans : le domaine restreint
                n'a pas de reseau, et la duree des outils ne doit pas
                compter dans le timeout.
            tool_dispatcher: Repartiteur synchrone de remplacement. Sert
                aux tests et aux outils purement locaux ; prioritaire sur
                ``mcp_client`` quand les deux sont fournis.
            tool_specs: Schemas d'outils exposes sans passer par MCP.
        """
        self.config = config or SandboxConfig()
        self._mcp_client = mcp_client
        self._mcp_tools: List[MCPToolDefinition] = []
        self._bridge: Optional[_AsyncBridge] = None
        self._tool_dispatcher = tool_dispatcher
        self._tool_specs = list(tool_specs or [])
        self._process: Optional[subprocess.Popen[bytes]] = None
        self._reader: Optional[protocol.FrameReader] = None
        self._stdin_fd: Optional[int] = None
        self._lock = threading.Lock()
        self._restarts = 0
        self._start_worker()

    # ------------------------------------------------------- cycle de vie

    def _worker_environment(self) -> Dict[str, str]:
        """Construire l'environnement minimal du worker."""
        env = {
            key: os.environ[key]
            for key in _WORKER_ENV_KEYS
            if key in os.environ
        }
        env.setdefault("PATH", "/usr/bin:/bin")
        # Empeche l'ecriture de .pyc et la mise en tampon des diagnostics.
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        return env

    def _start_worker(self) -> None:
        """Demarrer (ou relancer) le processus worker et l'amorcer."""
        self._terminate_worker()
        try:
            process = subprocess.Popen(
                [sys.executable, "-I", str(_WORKER_PATH), str(_PROJECT_ROOT)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=None,
                env=self._worker_environment(),
                cwd=str(_PROJECT_ROOT),
                close_fds=True,
                start_new_session=True,
            )
        except OSError as err:
            raise SandboxStartupError(
                f"Unable to start the sandbox worker: {err}"
            ) from err

        assert process.stdin is not None and process.stdout is not None
        self._process = process
        self._stdin_fd = process.stdin.fileno()
        self._reader = protocol.FrameReader(process.stdout.fileno())

        try:
            protocol.write_frame(self._stdin_fd, {
                "cmd": "BOOTSTRAP",
                "config": self.config.to_worker_payload(),
                "tools": self._tool_specs,
            })
            ready = self._reader.read_frame(
                deadline=time.monotonic() + 15.0
            )
        except (OSError, EOFError, protocol.FrameTimeout,
                protocol.FrameProtocolError) as err:
            self._terminate_worker()
            raise SandboxStartupError(
                f"The sandbox worker did not come up: {err}"
            ) from err

        if ready.get("type") != "ready":
            self._terminate_worker()
            raise SandboxStartupError(
                f"Unexpected worker handshake: {ready!r}"
            )

    def _terminate_worker(self) -> None:
        """Tuer le worker et tout le groupe de processus qu'il a engendre.

        ``start_new_session=True`` fait du worker un chef de groupe : tuer le
        groupe elimine aussi les sous-processus qu'un outil aurait laisses,
        ce qu'un simple ``terminate()`` ne ferait pas.
        """
        process = self._process
        self._process = None
        self._reader = None
        self._stdin_fd = None
        if process is None:
            return

        for stream in (process.stdin, process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

        if process.poll() is not None:
            return

        for sig, grace in ((signal.SIGTERM, 1.0), (signal.SIGKILL, 1.0)):
            try:
                os.killpg(os.getpgid(process.pid), sig)
            except (ProcessLookupError, PermissionError, OSError):
                break
            try:
                process.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                continue

    # ------------------------------------------------------------ execution

    def execute(self, code: str) -> SandboxExecutionResult:
        """Executer du code dans le bac a sable.

        Args:
            code: Source Python generee par le LLM.

        Returns:
            Le resultat enrichi, jamais une exception metier : toute anomalie
            est convertie en observation exploitable par le LLM.

        Raises:
            KeyboardInterrupt: Propage depuis le code sandboxe.
            SystemExit: Propage depuis le code sandboxe.
        """
        with self._lock:
            return self._execute_locked(code)

    def _execute_locked(self, code: str) -> SandboxExecutionResult:
        """Corps de ``execute`` sous verrou."""
        restarts_before = self._restarts
        if self._process is None or self._process.poll() is not None:
            self._restart("worker was not running")

        assert self._stdin_fd is not None and self._reader is not None
        started = time.perf_counter()
        soft_timeout = float(self.config.max_execution_time_seconds)
        hard_deadline = (
            time.monotonic() + soft_timeout + self.config.kill_grace_seconds
        )

        try:
            protocol.write_frame(
                self._stdin_fd, {"cmd": "EXECUTE", "code": code}
            )
        except (BrokenPipeError, OSError) as err:
            self._restart(f"broken pipe while dispatching: {err}")
            return self._failure(
                "The sandbox worker was restarted before your code could "
                "run, so nothing was executed. All variables from previous "
                "steps are gone.",
                started,
                namespace_reset=True,
                restarts=self._restarts - restarts_before,
            )

        while True:
            try:
                frame = self._reader.read_frame(deadline=hard_deadline)
            except protocol.FrameTimeout:
                self._restart("hard deadline reached")
                return self._failure(
                    f"Execution hit the {soft_timeout:.0f}s timeout and the "
                    "sandbox had to be killed, so no output could be "
                    "recovered. Every variable, import and function from "
                    "previous steps is gone: redefine what you need. Split "
                    "the work into smaller steps.",
                    started,
                    timed_out=True,
                    partial_output=True,
                    namespace_reset=True,
                    restarts=self._restarts - restarts_before,
                )
            except (EOFError, protocol.FrameProtocolError) as err:
                self._restart(f"worker died: {err}")
                return self._failure(
                    "The sandbox worker died during execution (most likely "
                    "the memory limit of "
                    f"{self.config.max_memory_mb} MB was exceeded). Every "
                    "variable, import and function from previous steps is "
                    "gone: redefine what you need.",
                    started,
                    namespace_reset=True,
                    restarts=self._restarts - restarts_before,
                )

            kind = frame.get("type")
            if kind == "tool_call":
                self._serve_tool_call(frame)
                # Un outil MCP s'execute hors du bac a sable : le sujet
                # exclut sa duree du timeout, l'echeance dure est donc
                # repoussee d'autant.
                hard_deadline = (
                    time.monotonic()
                    + soft_timeout
                    + self.config.kill_grace_seconds
                )
                continue
            if kind == "control":
                return self._propagate_control(frame)
            if kind == "result":
                return self._build_result(
                    frame, started, self._restarts - restarts_before
                )
            logger.warning("Unexpected frame from worker: %r", kind)

    def _serve_tool_call(self, frame: Dict[str, Any]) -> None:
        """Executer un outil cote parent et renvoyer son resultat.

        L'outil s'execute hors du domaine restreint : ni allowlist, ni
        timeout du bac a sable ne s'y appliquent, conformement au sujet.
        """
        name = str(frame.get("name", ""))
        arguments = frame.get("arguments", {})
        assert self._stdin_fd is not None

        payload: Dict[str, Any]
        try:
            result = self._dispatch_tool(name, arguments)
            payload = {"type": "tool_result", "result": result}
        except Exception as err:  # un outil ne doit jamais tuer la boucle
            logger.warning("Tool %s failed: %s", name, err)
            payload = {"type": "tool_result", "error": str(err)}

        try:
            protocol.write_frame(self._stdin_fd, payload)
        except (BrokenPipeError, OSError) as err:
            logger.warning("Could not answer tool call %s: %s", name, err)

    def _dispatch_tool(self, name: str, arguments: Dict[str, Any]) -> str:
        """Router un appel d'outil vers le repartiteur ou le client MCP."""
        if self._tool_dispatcher is not None:
            return self._tool_dispatcher(name, arguments)

        if self._mcp_client is None or self._bridge is None:
            raise LookupError(
                f"No MCP server is connected, so {name!r} is unavailable."
            )

        # Aucune echeance : la duree d'un outil est hors du timeout.
        result = self._bridge.run(
            self._mcp_client.call_tool(name, arguments)
        )
        return result if isinstance(result, str) else str(result)

    # ------------------------------------------------------------------ MCP

    def connect_mcp(
        self,
        *,
        stdio: Optional[str] = None,
        http: Optional[str] = None,
        timeout: float = 30.0,
    ) -> List[MCPToolDefinition]:
        """Connecter la sandbox a un serveur MCP et exposer ses outils.

        La sandbox est l'unique proprietaire de la session : elle ouvre le
        transport, decouvre les outils, les injecte dans le namespace du
        worker sous forme de fonctions Python, et fermera la session dans
        ``close``.

        Args:
            stdio: Commande du serveur a lancer en sous-processus.
            http: URL d'un serveur joignable en streamable HTTP.
            timeout: Echeance de la connexion et de la decouverte.

        Returns:
            Les outils decouverts, normalises.

        Raises:
            SandboxStartupError: Aucun client MCP n'a ete confie a la
                sandbox.
            MCPCommunicationError: Echec de connexion ou de decouverte.

        Note:
            Le worker est relance pour que son namespace contienne les
            nouveaux outils : appeler cette methode avant de resoudre une
            tache, pas au milieu.
        """
        if self._mcp_client is None:
            raise SandboxStartupError(
                "No MCP client was given to the sandbox: pass "
                "mcp_client=... to SandboxRunner."
            )

        if self._bridge is None:
            self._bridge = _AsyncBridge()

        try:
            if stdio:
                self._bridge.run(
                    self._mcp_client.connect_stdio(stdio), timeout
                )
            elif http:
                self._bridge.run(self._mcp_client.connect_http(http), timeout)
            discovered = self._bridge.run(
                self._mcp_client.list_tools(), timeout
            )
        except Exception as err:
            raise MCPCommunicationError(
                f"Could not reach the MCP server: {err}"
            ) from err

        self._mcp_tools = [
            MCPToolDefinition.from_any(tool) for tool in discovered
        ]
        self._tool_specs = [tool.to_spec() for tool in self._mcp_tools]
        logger.info(
            "MCP server connected, %d tool(s) exposed.", len(self._mcp_tools)
        )

        with self._lock:
            self._start_worker()
        return list(self._mcp_tools)

    @property
    def tools(self) -> List[MCPToolDefinition]:
        """Outils actuellement exposes dans le namespace."""
        return list(self._mcp_tools)

    def tool_manual(self) -> str:
        """Generer le manuel d'outils destine au prompt systeme.

        Il est deduit des seuls schemas du serveur connecte : brancher un
        autre serveur change le manuel sans modifier une ligne de code.
        """
        return build_tool_manual(self._mcp_tools)

    def _close_mcp(self) -> None:
        """Fermer la session MCP et la boucle dediee."""
        if self._mcp_client is not None and self._bridge is not None:
            try:
                self._bridge.run(self._mcp_client.close(), 10.0)
            except Exception as err:
                logger.warning("Could not close the MCP session: %s", err)
        if self._bridge is not None:
            self._bridge.close()
            self._bridge = None

    def _propagate_control(self, frame: Dict[str, Any]) -> NoReturn:
        """Relayer ``KeyboardInterrupt`` / ``SystemExit`` dans le parent."""
        self._restart("control signal from sandbox")
        signal_name = str(frame.get("signal", ""))
        detail = str(frame.get("detail", ""))
        if signal_name == "KeyboardInterrupt":
            raise KeyboardInterrupt(detail or "raised inside the sandbox")
        raise SystemExit(detail or "raised inside the sandbox")

    # -------------------------------------------------------------- helpers

    def _restart(self, reason: str) -> None:
        """Relancer le worker en tracant la cause."""
        logger.warning("Restarting the sandbox worker (%s).", reason)
        self._restarts += 1
        self._start_worker()

    def _failure(
        self,
        message: str,
        started: float,
        *,
        timed_out: bool = False,
        partial_output: bool = False,
        namespace_reset: bool = False,
        restarts: int = 0,
    ) -> SandboxExecutionResult:
        """Construire un resultat d'echec lisible par le LLM."""
        return SandboxExecutionResult(
            stdout="",
            stderr="",
            output=f"[error]\n{message}",
            success=False,
            error=message,
            execution_time_ms=(time.perf_counter() - started) * 1000.0,
            timed_out=timed_out,
            partial_output=partial_output,
            namespace_reset=namespace_reset,
            worker_restarts=restarts,
        )

    def _build_result(
        self,
        frame: Dict[str, Any],
        started: float,
        restarts: int,
    ) -> SandboxExecutionResult:
        """Convertir une trame ``result`` en modele Pydantic."""
        stdout = str(frame.get("stdout", ""))
        stderr = str(frame.get("stderr", ""))
        error = frame.get("error")
        timed_out = bool(frame.get("timed_out", False))
        overflowed = bool(frame.get("stdout_overflowed", False)) or bool(
            frame.get("stderr_overflowed", False)
        )
        total_chars = int(frame.get("stdout_total_chars", len(stdout)))

        parts: List[str] = []
        if stdout:
            parts.append(stdout)
        if stderr:
            parts.append(f"[stderr]\n{stderr}")
        if overflowed:
            parts.append(
                f"... [Tool output was truncated due to size limits: "
                f"showing the first {self.config.max_output_chars} of "
                f"{total_chars} characters] ..."
            )
        if error:
            parts.append(f"[error]\n{error}")
        output = "\n".join(parts)

        return SandboxExecutionResult(
            stdout=stdout,
            stderr=stderr,
            output=output,
            success=bool(frame.get("success", True)),
            is_final_answer=bool(frame.get("is_final_answer", False)),
            final_answer_value=frame.get("final_answer_value"),
            truncated=overflowed,
            truncated_chars=total_chars if overflowed else None,
            execution_time_ms=float(
                frame.get(
                    "execution_time_ms",
                    (time.perf_counter() - started) * 1000.0,
                )
            ),
            error=str(error) if error else None,
            timed_out=timed_out,
            partial_output=timed_out,
            security_violation=bool(frame.get("security_violation", False)),
            syntax_error=bool(frame.get("syntax_error", False)),
            tool_calls=int(frame.get("tool_calls", 0)),
            worker_restarts=restarts,
        )

    # ------------------------------------------------------------- controle

    def reset(self) -> None:
        """Vider le namespace d'execution sans relancer le processus."""
        with self._lock:
            if self._process is None or self._process.poll() is not None:
                self._start_worker()
                return
            assert self._stdin_fd is not None and self._reader is not None
            try:
                protocol.write_frame(self._stdin_fd, {"cmd": "RESET"})
                self._reader.read_frame(deadline=time.monotonic() + 5.0)
            except (OSError, EOFError, protocol.FrameTimeout,
                    protocol.FrameProtocolError):
                self._start_worker()

    def close(self) -> None:
        """Arreter proprement le worker et liberer les ressources."""
        with self._lock:
            if self._process is not None and self._process.poll() is None:
                try:
                    assert self._stdin_fd is not None
                    protocol.write_frame(
                        self._stdin_fd, {"cmd": "SHUTDOWN"}
                    )
                    self._process.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired, AssertionError):
                    pass
            self._terminate_worker()
            self._close_mcp()

    def __enter__(self) -> "SandboxRunner":
        """Permettre l'usage en gestionnaire de contexte."""
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        """Garantir l'arret du worker a la sortie du bloc."""
        self.close()
