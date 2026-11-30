"""Analyse statique AST prealable a l'execution.

Cette couche est une defense en profondeur, pas le verrou principal : les
gardes d'execution (builtins assainis, ``__import__`` filtre, ``open``
restreint) restent la reference. L'AST sert a deux choses :

1. refuser tot, avec un message clair destine au LLM, un import interdit ;
2. bloquer les chemins d'evasion classiques par traversee d'attributs
   (``__subclasses__``, ``__globals__``, ...).
"""

from __future__ import annotations

import ast
from typing import List

from src.core.allowlist import is_import_authorized
from src.core.exceptions import SandboxSecurityError

#: Attributs dont la lecture ouvre une evasion du bac a sable.
FORBIDDEN_ATTRIBUTES: frozenset[str] = frozenset({
    "__subclasses__", "__globals__", "__code__", "__closure__",
    "__bases__", "__mro__", "__builtins__", "__dict__", "__class__",
    "__getattribute__", "__reduce__", "__reduce_ex__", "__init_subclass__",
    "__base__", "__loader__", "__self__", "__func__", "__wrapped__",
    "gi_frame", "cr_frame", "f_globals", "f_builtins", "f_back",
})

#: Identifiants dont l'usage direct est refuse (doublon volontaire du
#: builtins_guard : il vaut mieux un message explicite qu'un NameError).
#: ``open`` n'y figure pas : il reste disponible, garde par FileSystemGuard.
FORBIDDEN_NAMES: frozenset[str] = frozenset({
    "eval", "exec", "compile", "__import__", "globals", "locals", "vars",
    "breakpoint", "input",
})


class ASTSecurityAnalyzer:
    """Controle syntaxique du code avant toute execution."""

    def __init__(
        self,
        authorized_imports: List[str],
    ) -> None:
        """Memoriser l'allowlist d'imports."""
        self._authorized_imports = list(authorized_imports)

    def is_import_authorized(self, module_name: str) -> bool:
        """Appliquer l'allowlist, motif ``paquet.*`` compris.

        Delegue a :func:`src.core.allowlist.is_import_authorized` : la regle
        doit etre rigoureusement la meme que celle de ``BuiltinsGuard`` et du
        contrat ``SandboxConfig``.
        """
        return is_import_authorized(module_name, self._authorized_imports)

    def analyze(self, code: str) -> None:
        """Verifier le code.

        Args:
            code: Source Python a executer.

        Raises:
            SyntaxError: Le code ne compile pas. L'appelant le transforme en
                observation dediee (le sujet exige que le LLM sache qu'une
                erreur de syntaxe a empeche l'execution).
            SandboxSecurityError: Import interdit ou traversee d'attribut
                sensible.
        """
        tree = ast.parse(code)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self._check_module(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    raise SandboxSecurityError(
                        "Relative imports are not allowed in the sandbox."
                    )
                module = node.module or ""
                self._check_module(module)
                for alias in node.names:
                    if alias.name != "*":
                        self._check_submodule(f"{module}.{alias.name}")
            elif isinstance(node, ast.Attribute):
                self._check_attribute(node.attr)
            elif isinstance(node, ast.Name):
                self._check_name(node.id)
            elif isinstance(node, ast.Constant):
                self._check_literal(node)

    def _check_module(self, module_name: str) -> None:
        """Refuser un import hors allowlist."""
        if not self.is_import_authorized(module_name):
            allowed = ", ".join(sorted(self._authorized_imports)) or "(none)"
            raise SandboxSecurityError(
                f"Import of {module_name!r} is blocked by the sandbox. "
                f"Nothing was executed. Authorized imports: {allowed}."
            )

    def _check_submodule(self, dotted_name: str) -> None:
        """Refuser ``from a import b`` quand ``a.b`` est un module interdit.

        On ne bloque que si ``a.b`` ressemble a un module ET n'est pas
        autorise ; ``from math import sqrt`` passe donc sans entrave.
        """
        import importlib.util

        if self.is_import_authorized(dotted_name):
            return
        try:
            exists = importlib.util.find_spec(dotted_name) is not None
        except (ImportError, AttributeError, ValueError):
            exists = False
        if exists:
            raise SandboxSecurityError(
                f"Import of submodule {dotted_name!r} is blocked by the "
                "sandbox. Nothing was executed."
            )

    @staticmethod
    def _check_attribute(attribute_name: str) -> None:
        """Refuser la lecture d'un attribut d'evasion."""
        if attribute_name in FORBIDDEN_ATTRIBUTES:
            raise SandboxSecurityError(
                f"Access to attribute {attribute_name!r} is blocked by the "
                "sandbox. Nothing was executed."
            )

    @staticmethod
    def _check_name(identifier: str) -> None:
        """Refuser l'usage direct d'une primitive interdite."""
        if identifier in FORBIDDEN_NAMES:
            raise SandboxSecurityError(
                f"Use of {identifier!r} is blocked by the sandbox. "
                "Nothing was executed."
            )

    @staticmethod
    def _check_literal(node: ast.Constant) -> None:
        """Refuser un nom d'attribut sensible passe en chaine.

        Contre ``getattr(obj, "__globals__")`` et ses variantes.
        """
        value = node.value
        if isinstance(value, str) and value in FORBIDDEN_ATTRIBUTES:
            raise SandboxSecurityError(
                f"The string {value!r} refers to a blocked attribute. "
                "Nothing was executed."
            )
