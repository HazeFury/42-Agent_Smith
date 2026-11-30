"""Configuration du bac a sable (Section V.2 du sujet).

Etend ``src.models.models_public.SandboxConfig`` sans le modifier :

- les valeurs par defaut sont celles ecrites dans le sujet (le modele de
  ``src`` part aujourd'hui sur des listes vides, voir README) ;
- ``is_path_authorized`` resout les liens symboliques avant de comparer ;
- ``from_json_file`` charge un fichier de configuration JSON, comme
  ``uv run sandbox sandbox_template.json``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, List

from pydantic import Field, ValidationError

from src.core.exceptions import TaskValidationError
from src.models.models_public import SandboxConfig as BaseSandboxConfig

#: Imports autorises par defaut, repris mot pour mot du sujet.
DEFAULT_AUTHORIZED_IMPORTS: List[str] = [
    "math", "math.*",
    "collections", "collections.*",
    "itertools", "re", "json",
    "typing", "typing.*",
    "functools", "operator",
    "heapq", "bisect", "copy",
    "string", "random",
    "datetime", "datetime.*",
    "array", "cmath",
]

#: Repertoires accessibles par defaut, repris du sujet.
DEFAULT_ALLOWED_DIRECTORIES: List[str] = ["/testbed", "/tmp/agent"]


class SandboxConfig(BaseSandboxConfig):
    """Limites et permissions du bac a sable, serialisables en JSON."""

    authorized_imports: List[str] = Field(
        default_factory=lambda: list(DEFAULT_AUTHORIZED_IMPORTS),
        description="Modules importables par le code sandboxe",
    )
    allowed_directories: List[str] = Field(
        default_factory=lambda: list(DEFAULT_ALLOWED_DIRECTORIES),
        description="Repertoires accessibles par le code sandboxe",
    )
    max_output_chars: int = Field(
        default=4000,
        description="Taille maximale d'une observation avant troncature",
    )
    kill_grace_seconds: float = Field(
        default=2.0,
        description=(
            "Delai laisse au worker pour rendre une sortie partielle apres "
            "le timeout logiciel, avant l'arret force du groupe de processus"
        ),
    )

    def is_path_authorized(self, path: str | os.PathLike[str]) -> bool:
        """Dire si un chemin tombe dans ``allowed_directories``.

        La comparaison se fait sur les chemins canoniques
        (``os.path.realpath``) pour qu'un lien symbolique ne permette pas de
        sortir de l'allowlist. Pour un fichier qui n'existe pas encore, c'est
        le repertoire parent reel qui est verifie.

        Args:
            path: Chemin a verifier, relatif ou absolu.

        Returns:
            ``True`` si le chemin est autorise, ``False`` sinon. Une
            allowlist vide refuse tout.
        """
        if not self.allowed_directories:
            return False

        target = os.path.realpath(os.fspath(path))
        if not os.path.exists(target):
            target = os.path.realpath(os.path.dirname(target) or ".")

        for raw_directory in self.allowed_directories:
            root = os.path.realpath(raw_directory)
            if target == root or target.startswith(root + os.sep):
                return True
        return False

    @classmethod
    def from_json_file(cls, file_path: str | Path) -> "SandboxConfig":
        """Charger et valider une configuration depuis un fichier JSON.

        Raises:
            TaskValidationError: Fichier absent, JSON invalide ou champs non
                conformes au schema.
        """
        path = Path(file_path)
        try:
            raw: Any = json.loads(path.read_text(encoding="utf-8"))
        except OSError as err:
            raise TaskValidationError(
                f"Unreadable sandbox configuration {path}: {err}"
            ) from err
        except json.JSONDecodeError as err:
            raise TaskValidationError(
                f"Invalid JSON in sandbox configuration {path}: {err}"
            ) from err

        if not isinstance(raw, dict):
            raise TaskValidationError(
                f"Sandbox configuration {path} must be a JSON object."
            )

        try:
            return cls.model_validate(raw)
        except ValidationError as err:
            raise TaskValidationError(
                f"Invalid sandbox configuration {path}: {err}"
            ) from err

    def to_worker_payload(self) -> dict[str, Any]:
        """Projeter la configuration en JSON simple pour le worker.

        Le worker demarre en mode isole et ne depend pas de Pydantic : il ne
        recoit que des types primitifs.
        """
        return {
            "authorized_imports": list(self.authorized_imports),
            "allowed_directories": list(self.allowed_directories),
            "max_execution_time_seconds": self.max_execution_time_seconds,
            "max_memory_mb": self.max_memory_mb,
            "max_output_chars": self.max_output_chars,
        }
