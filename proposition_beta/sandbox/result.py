"""Resultat d'execution enrichi rendu par ``SandboxRunner``.

Etend ``src.models.models_private.ExecutionResult`` avec ce dont la boucle a
besoin pour construire une observation explicite, comme l'exige le sujet :
timeout avec sortie partielle, troncature, perte du namespace, violation de
securite, erreur de syntaxe.
"""

from __future__ import annotations

from typing import Optional

from pydantic import Field

from src.models.models_private import ExecutionResult


class SandboxExecutionResult(ExecutionResult):
    """Resultat d'une execution sandboxee."""

    timed_out: bool = Field(
        default=False,
        description="L'execution a ete coupee par la minuterie",
    )
    partial_output: bool = Field(
        default=False,
        description="La sortie rendue est incomplete (coupure en cours)",
    )
    namespace_reset: bool = Field(
        default=False,
        description=(
            "Le worker a ete relance : variables, fonctions et imports "
            "des etapes precedentes ont disparu"
        ),
    )
    security_violation: bool = Field(
        default=False,
        description="Le code a ete refuse par un verrou de securite",
    )
    syntax_error: bool = Field(
        default=False,
        description="Le code n'a pas compile, rien n'a ete execute",
    )
    tool_calls: int = Field(
        default=0,
        description="Nombre d'appels d'outils MCP effectues pendant l'etape",
    )
    worker_restarts: int = Field(
        default=0,
        description="Nombre de relances du worker causees par cette etape",
    )
    truncated_chars: Optional[int] = Field(
        default=None,
        description="Taille d'origine de la sortie avant troncature",
    )
