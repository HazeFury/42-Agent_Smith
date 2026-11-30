"""Restriction des acces au systeme de fichiers (bibliotheque standard).

Le garde enveloppe ``open`` : tout chemin est resolu canoniquement puis
compare a l'allowlist. Un lien symbolique pointant hors des repertoires
autorises est donc refuse, de meme qu'un ``../`` remontant trop haut.
"""

from __future__ import annotations

import os
from typing import Any, Callable, IO, List


class SandboxPathError(PermissionError):
    """Acces a un chemin hors de ``allowed_directories``."""


class FileSystemGuard:
    """Verifie les chemins et fabrique un ``open`` restreint.

    N'utilise que ``os.path`` : le worker doit rester autonome.
    """

    def __init__(self, allowed_directories: List[str]) -> None:
        """Memoriser les racines autorisees sous forme canonique."""
        self._roots = [
            os.path.realpath(directory) for directory in allowed_directories
        ]

    @property
    def roots(self) -> List[str]:
        """Racines canoniques autorisees."""
        return list(self._roots)

    def is_path_authorized(self, path: str | os.PathLike[str]) -> bool:
        """Dire si un chemin est contenu dans une racine autorisee."""
        if not self._roots:
            return False

        target = os.path.realpath(os.fspath(path))
        if not os.path.exists(target):
            target = os.path.realpath(os.path.dirname(target) or ".")

        return any(
            target == root or target.startswith(root + os.sep)
            for root in self._roots
        )

    def check(self, path: str | os.PathLike[str]) -> None:
        """Lever ``SandboxPathError`` si le chemin est interdit."""
        if not self.is_path_authorized(path):
            allowed = ", ".join(self._roots) or "(none)"
            raise SandboxPathError(
                f"Filesystem access denied: {os.fspath(path)!r} is outside "
                f"the allowed directories [{allowed}]."
            )

    def make_open(
        self,
        real_open: Callable[..., IO[Any]],
    ) -> Callable[..., IO[Any]]:
        """Retourner un ``open`` qui valide son chemin avant d'ouvrir."""

        def guarded_open(
            file: Any,
            mode: str = "r",
            *args: Any,
            **kwargs: Any,
        ) -> IO[Any]:
            """``open`` restreint aux repertoires autorises."""
            if isinstance(file, int):
                raise SandboxPathError(
                    "Opening a raw file descriptor is not allowed in the "
                    "sandbox."
                )
            self.check(file)
            return real_open(file, mode, *args, **kwargs)

        return guarded_open
