"""REPL interactif du bac a sable (``uv run sandbox``, Section V.2.1).

Usages prevus par le sujet :

    uv run sandbox
    uv run sandbox sandbox_template.json
    uv run sandbox --mcp-stdio "python mcp_tools_mbpp.py" \\
        sandbox_template.json
    uv run sandbox --mcp-server <URL>

Le REPL lit du code au clavier, l'execute dans le namespace du bac a sable
avec les memes restrictions que la boucle agentique, affiche le resultat ou
l'erreur, puis rend la main. Il se termine sur ``exit`` ou sur EOF
(Ctrl+D).

La CLI ne fait que choisir le transport : c'est la sandbox qui detient la
session MCP, s'y connecte, decouvre les outils et les ferme. Il suffit donc
de lui confier un client (``_build_mcp_client``) pour que
``uv run sandbox --mcp-stdio ...`` expose les outils dans le REPL.
"""

from __future__ import annotations

import argparse
import codeop
import sys
from typing import List, Optional

from proposition_beta.sandbox.config import SandboxConfig
from proposition_beta.sandbox.core import SandboxRunner
from proposition_beta.sandbox.mcp import MCPClient
from src.core.exceptions import AgentSmithException
from src.core.logger import get_logger, setup_agent_logging

logger = get_logger(__name__)

_BANNER = """\
Agent Smith sandbox -- Python {version}
Restricted namespace: authorized imports only, filesystem limited to
{directories}, no network, {timeout}s per entry, {memory} MB of memory.
`final_answer(value)` is available. Type `exit` or press Ctrl+D to quit.
"""


class SandboxCLIApp:
    """Application en ligne de commande du bac a sable."""

    def __init__(self, argv: Optional[List[str]] = None) -> None:
        """Analyser les arguments de la ligne de commande."""
        self.args = self._parse_args(argv)
        self.config = self._load_config(self.args.config)
        self._runner: Optional[SandboxRunner] = None

    @staticmethod
    def _parse_args(argv: Optional[List[str]]) -> argparse.Namespace:
        """Declarer et lire les options de la CLI."""
        parser = argparse.ArgumentParser(
            prog="sandbox",
            description="Interactive Agent Smith sandbox (REPL).",
        )
        parser.add_argument(
            "config",
            nargs="?",
            default=None,
            help="JSON sandbox configuration file (optional).",
        )
        parser.add_argument(
            "--mcp-stdio",
            default=None,
            metavar="COMMAND",
            help='MCP server to launch over stdio, e.g. "python '
                 'mcp_tools_mbpp.py".',
        )
        parser.add_argument(
            "--mcp-server",
            default=None,
            metavar="URL",
            help="URL of an MCP server reachable over streamable HTTP.",
        )
        parser.add_argument(
            "--log-level",
            default="WARNING",
            help="Logging level sent to stderr (default: WARNING).",
        )
        return parser.parse_args(argv)

    @staticmethod
    def _load_config(path: Optional[str]) -> SandboxConfig:
        """Charger la configuration, ou prendre les defauts du sujet."""
        if path is None:
            return SandboxConfig()
        return SandboxConfig.from_json_file(path)

    @staticmethod
    def _build_mcp_client() -> Optional[MCPClient]:
        """Instancier le client MCP du projet, s'il existe deja.

        Seul point restant a cabler : remplacer ce corps par
        ``return MCPClientImpl()`` une fois ``src/mcp/client.py`` ecrit.
        Le reste du cycle de vie (connexion, decouverte, exposition dans le
        namespace, manuel, fermeture) est deja pris en charge par
        ``SandboxRunner``.
        """
        return None

    def setup_session(self) -> None:
        """Preparer le bac a sable et, le cas echeant, la session MCP."""
        target = self.args.mcp_stdio or self.args.mcp_server
        client = self._build_mcp_client() if target else None

        self._runner = SandboxRunner(config=self.config, mcp_client=client)

        if target is None:
            return
        if client is None:
            print(
                f"[sandbox] MCP requested ({target}) but no client "
                "implementation is available yet: starting without tools.",
                file=sys.stderr,
            )
            return

        tools = self._runner.connect_mcp(
            stdio=self.args.mcp_stdio,
            http=self.args.mcp_server,
        )
        names = ", ".join(tool.name for tool in tools) or "none"
        print(f"[sandbox] MCP tools available: {names}", file=sys.stderr)

    def _print_banner(self) -> None:
        """Afficher l'entete rappelant les restrictions en vigueur."""
        directories = ", ".join(self.config.allowed_directories) or "none"
        print(
            _BANNER.format(
                version=sys.version.split()[0],
                directories=directories,
                timeout=self.config.max_execution_time_seconds,
                memory=self.config.max_memory_mb,
            )
        )

    @staticmethod
    def _read_entry() -> Optional[str]:
        """Lire une entree, eventuellement sur plusieurs lignes.

        ``codeop.compile_command`` indique quand une saisie est syntaxique-
        ment complete, ce qui permet de taper une fonction entiere comme
        dans l'interpreteur standard.

        Returns:
            Le code saisi, ou ``None`` sur EOF ou commande de sortie.
        """
        lines: List[str] = []
        prompt = ">>> "
        while True:
            try:
                line = input(prompt)
            except EOFError:
                print()
                return None

            if not lines and line.strip() in {"exit", "exit()", "quit"}:
                return None

            lines.append(line)
            source = "\n".join(lines)
            if not source.strip():
                return ""
            try:
                compiled = codeop.compile_command(source, "<repl>", "exec")
                if compiled is not None:
                    return source
            except SyntaxError:
                # On laisse le bac a sable produire le message d'erreur.
                return source
            prompt = "... "

    def start_repl(self) -> int:
        """Boucler sur les saisies jusqu'a la sortie.

        Returns:
            Le code de sortie du processus.
        """
        assert self._runner is not None
        self._print_banner()

        while True:
            try:
                entry = self._read_entry()
            except KeyboardInterrupt:
                print("\nKeyboardInterrupt")
                continue

            if entry is None:
                return 0
            if not entry.strip():
                continue

            try:
                result = self._runner.execute(entry)
            except KeyboardInterrupt:
                print("KeyboardInterrupt raised inside the sandbox.")
                continue
            except SystemExit as err:
                print(f"SystemExit raised inside the sandbox: {err}")
                continue

            if result.is_final_answer:
                print(f"final_answer() captured:\n{result.final_answer_value}")
                continue
            if result.output:
                print(result.output)

    def run(self) -> int:
        """Executer l'application de bout en bout."""
        setup_agent_logging(self.args.log_level)
        try:
            self.setup_session()
        except AgentSmithException as err:
            print(f"sandbox: {err}", file=sys.stderr)
            return 1

        try:
            return self.start_repl()
        finally:
            if self._runner is not None:
                self._runner.close()

    @classmethod
    def main(cls, argv: Optional[List[str]] = None) -> int:
        """Point d'entree declare dans ``[project.scripts]``."""
        return cls(argv).run()


if __name__ == "__main__":
    sys.exit(SandboxCLIApp.main())
