"""Unicite de la regle d'autorisation des imports.

Deux points de controle appliquent l'allowlist dans le worker : l'analyse AST
prealable et le ``__import__`` garde. Une divergence entre eux serait une
faille, pas une simple duplication : ces tests figent leur equivalence.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from proposition_beta.sandbox.builtins_guard import BuiltinsGuard
from proposition_beta.sandbox.fs_guard import FileSystemGuard
from proposition_beta.sandbox.security import ASTSecurityAnalyzer
from src.core.allowlist import is_import_authorized

#: Allowlist de reference, volontairement variee (exact + joker).
PATTERNS = ["math", "json", "collections.*", "typing"]

#: (module, autorise ?) — les cas limites comptent plus que les cas simples.
CASES = [
    ("math", True),
    ("json", True),
    ("typing", True),
    ("collections", True),
    ("collections.abc", True),
    ("collections.abc.Mapping", True),
    ("os", False),
    ("subprocess", False),
    ("cmath", False),
    # Frontiere de point : un prefixe commun n'est pas un sous-module.
    ("collections_extended", False),
    ("collections_utils", False),
    ("mathlib", False),
    # Chaine vide et casse : ni l'une ni l'autre ne doit passer.
    ("", False),
    ("Math", False),
]


@pytest.mark.parametrize("module_name, expected", CASES)
def test_pure_function_is_the_reference(
    module_name: str,
    expected: bool,
) -> None:
    """La fonction pure decide comme attendu."""
    assert is_import_authorized(module_name, PATTERNS) is expected


@pytest.mark.parametrize("module_name, expected", CASES)
def test_both_call_sites_agree(
    module_name: str,
    expected: bool,
    tmp_path: Path,
) -> None:
    """Analyseur AST et garde de builtins rendent le meme verdict."""
    analyzer = ASTSecurityAnalyzer(list(PATTERNS))
    guard = BuiltinsGuard(
        list(PATTERNS),
        FileSystemGuard([str(tmp_path)]),
    )

    verdicts = {
        "ASTSecurityAnalyzer": analyzer.is_import_authorized(module_name),
        "BuiltinsGuard": guard.is_import_authorized(module_name),
    }

    assert set(verdicts.values()) == {expected}, verdicts


def test_empty_allowlist_authorizes_nothing() -> None:
    """Une allowlist vide refuse tout, y compris la stdlib inoffensive."""
    for module_name in ("math", "json", "typing", "os"):
        assert not is_import_authorized(module_name, [])


def test_bare_wildcard_pattern_is_not_a_catch_all() -> None:
    """Le motif ``.*`` seul ne doit pas tout autoriser."""
    assert not is_import_authorized("os", [".*"])
    assert not is_import_authorized("subprocess", [".*"])
