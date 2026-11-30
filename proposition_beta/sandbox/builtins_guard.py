"""Assainissement du dictionnaire ``__builtins__`` du bac a sable.

Approche par allowlist : seules les primitives listees ici sont visibles.
``eval``, ``exec``, ``compile``, ``breakpoint``, ``input``, ``globals``,
``vars``, ``locals``, ``help``, ``exit`` et ``__import__`` natif sont absents.
``__import__`` et ``open`` sont remplaces par des versions gardees.
"""

from __future__ import annotations

import builtins
from typing import Any, Callable, Dict, IO, List

from proposition_beta.sandbox.fs_guard import FileSystemGuard
from src.core.allowlist import is_import_authorized

#: Primitives jugees sures, conservees telles quelles.
SAFE_BUILTIN_NAMES: tuple[str, ...] = (
    "abs", "aiter", "all", "anext", "any", "ascii", "bin", "bool",
    "bytearray", "bytes", "callable", "chr", "classmethod", "complex",
    "dict", "dir", "divmod", "enumerate", "filter", "float", "format",
    "frozenset", "getattr", "hasattr", "hash", "hex", "id", "int",
    "isinstance", "issubclass", "iter", "len", "list", "map", "max",
    "min", "next", "object", "oct", "ord", "pow", "print", "property",
    "range", "repr", "reversed", "round", "set", "setattr", "slice",
    "sorted", "staticmethod", "str", "sum", "super", "tuple", "type",
    "zip",
    # Constantes et machinerie indispensable a la definition de classes.
    "True", "False", "None", "NotImplemented", "Ellipsis",
    "__build_class__", "__name__", "__spec__",
)

#: Primitives explicitement retirees (documentees pour la soutenance).
REMOVED_BUILTIN_NAMES: tuple[str, ...] = (
    "eval", "exec", "compile", "__import__", "open", "input", "breakpoint",
    "globals", "locals", "vars", "memoryview", "delattr", "help", "exit",
    "quit", "license", "copyright", "credits", "reload",
)


class SandboxImportError(ImportError):
    """Import refuse par l'allowlist."""


class BuiltinsGuard:
    """Construit le dictionnaire de builtins injecte dans le namespace."""

    def __init__(
        self,
        authorized_imports: List[str],
        fs_guard: FileSystemGuard,
    ) -> None:
        """Memoriser l'allowlist d'imports et le garde systeme de fichiers."""
        self._authorized_imports = list(authorized_imports)
        self._fs_guard = fs_guard

    def is_import_authorized(self, module_name: str) -> bool:
        """Appliquer l'allowlist, motif ``paquet.*`` compris.

        ``collections.*`` autorise ``collections`` et ``collections.abc``.
        Delegue a :func:`src.core.allowlist.is_import_authorized`, partagee
        avec ``ASTSecurityAnalyzer`` et le contrat ``SandboxConfig``.
        """
        return is_import_authorized(module_name, self._authorized_imports)

    def make_import(self) -> Callable[..., Any]:
        """Retourner un ``__import__`` filtre par l'allowlist."""
        real_import = builtins.__import__
        authorized = self._authorized_imports

        def guarded_import(
            name: str,
            globals_dict: Dict[str, Any] | None = None,
            locals_dict: Dict[str, Any] | None = None,
            fromlist: tuple[str, ...] = (),
            level: int = 0,
        ) -> Any:
            """``__import__`` restreint aux modules autorises."""
            if level != 0:
                raise SandboxImportError(
                    "Relative imports are not allowed in the sandbox."
                )
            if not self.is_import_authorized(name):
                allowed = ", ".join(sorted(authorized)) or "(none)"
                raise SandboxImportError(
                    f"Import of {name!r} is blocked by the sandbox. "
                    f"Authorized imports: {allowed}."
                )
            # Un sous-module demande via fromlist doit l'etre aussi.
            for attribute in fromlist or ():
                candidate = f"{name}.{attribute}"
                if attribute != "*" and self._looks_like_submodule(candidate):
                    if not self.is_import_authorized(candidate):
                        raise SandboxImportError(
                            f"Import of submodule {candidate!r} is blocked "
                            "by the sandbox."
                        )
            return real_import(name, globals_dict, locals_dict, fromlist,
                               level)

        return guarded_import

    @staticmethod
    def _looks_like_submodule(dotted_name: str) -> bool:
        """Dire si un nom pointe vers un module deja connu de l'interpreteur.

        Heuristique volontairement prudente : en cas de doute on ne bloque
        pas, car ``from math import sqrt`` ne doit pas echouer.
        """
        import importlib.util

        try:
            return importlib.util.find_spec(dotted_name) is not None
        except (ImportError, AttributeError, ValueError):
            return False

    def build(self) -> Dict[str, Any]:
        """Construire le dictionnaire de builtins du bac a sable."""
        safe: Dict[str, Any] = {}

        for name in SAFE_BUILTIN_NAMES:
            if hasattr(builtins, name):
                safe[name] = getattr(builtins, name)

        # Toutes les exceptions standard restent disponibles : sans elles le
        # code genere ne peut meme pas ecrire un try/except correct.
        for name in dir(builtins):
            attribute = getattr(builtins, name)
            if isinstance(attribute, type) and issubclass(
                attribute, BaseException
            ):
                safe[name] = attribute

        safe["__import__"] = self.make_import()
        real_open: Callable[..., IO[Any]] = builtins.open
        safe["open"] = self._fs_guard.make_open(real_open)

        for name in REMOVED_BUILTIN_NAMES:
            if name in ("open", "__import__"):
                continue
            safe.pop(name, None)

        return safe
