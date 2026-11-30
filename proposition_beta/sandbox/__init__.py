"""Environnement d'execution sandboxe (Section V.2 du sujet).

Organisation (un verrou par module, testable isolement) :

- ``config.py``        : ``SandboxConfig`` etendu (defauts du sujet,
                         ``is_path_authorized``, ``from_json_file``).
- ``protocol.py``      : cadrage JSON longueur-prefixee parent <-> worker.
- ``mcp.py``           : contrat du client MCP et manuel d'outils genere
                         dynamiquement depuis les schemas du serveur.
- ``security.py``      : ``ASTSecurityAnalyzer``, controle statique prealable.
- ``builtins_guard.py``: ``__builtins__`` assaini (ni eval, ni exec, ni
                         compile), ``__import__`` et ``open`` gardes.
- ``fs_guard.py``      : ``FileSystemGuard``, resolution canonique des chemins
                         et restriction a ``allowed_directories``.
- ``limits.py``        : RAM (``resource.setrlimit``), coupure reseau, purge de
                         l'environnement, minuterie d'execution.
- ``worker.py``        : processus enfant autonome qui execute le code non sur.
- ``core.py``          : ``SandboxRunner``, cote parent (cycle de vie, timeout
                         dur, RPC d'outils, troncature).
- ``cli.py``           : REPL interactif ``uv run sandbox``.
"""

from proposition_beta.sandbox.config import SandboxConfig
from proposition_beta.sandbox.core import SandboxRunner
from proposition_beta.sandbox.mcp import (
    MCPClient,
    MCPToolDefinition,
    build_tool_manual,
)
from proposition_beta.sandbox.result import SandboxExecutionResult

__all__ = [
    "SandboxConfig",
    "SandboxRunner",
    "SandboxExecutionResult",
    "MCPClient",
    "MCPToolDefinition",
    "build_tool_manual",
]
