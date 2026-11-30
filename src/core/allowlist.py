"""
TODO: À DÉPLACER : ce module appartient logiquement à ``src/sandbox/``, à
côté des autres verrous. Il est provisoirement ici parce que
``src/core/__init__.py`` ne contient qu'une docstring, alors que
``src/sandbox/__init__.py`` importe
``core.py`` : y poser ce fichier chargerait ``multiprocessing`` et Pydantic
dans le worker isolé, soit ~90 ms et ~180 modules inutiles par démarrage,
dont celui que l'on a justement écarté pour des raisons de sécurité. Le
déplacement se fera quand l'implémentation du bac à sable sera arrêtée
(``src/sandbox/`` conservé ou remplacé par ``proposition_beta/``), en vidant
au passage le ``__init__.py`` du paquet de son import.

Règle unique d'autorisation des imports du bac à sable.

Cette fonction est la source de vérité partagée par les deux points de
contrôle qui appliquent l'allowlist :

- ``ASTSecurityAnalyzer`` : analyse statique, avant exécution ;
- ``BuiltinsGuard`` : ``__import__`` gardé, pendant l'exécution.

Les deux doivent rendre exactement le même verdict. Une divergence ne serait
pas une simple incohérence mais une faille : un import refusé par l'AST mais
accepté par ``__import__`` (ou l'inverse) ouvrirait un contournement. D'où
l'unification en un seul endroit.

Elle est volontairement *pure* et sans aucune dépendance, y compris Pydantic.
Le worker tourne dans un processus isolé (``python -I``) qui ne reçoit que la
liste brute ``authorized_imports`` désérialisée depuis JSON, jamais un objet
``SandboxConfig`` : ce dernier reste un contrat de données, conformément au
sujet, et ne porte pas la politique de sécurité.

"""

from __future__ import annotations

from typing import Iterable

#: Suffixe du motif joker reconnu dans l'allowlist (``collections.*``).
WILDCARD_SUFFIX = ".*"


def is_import_authorized(
    module_name: str,
    authorized_imports: Iterable[str],
) -> bool:
    """Dire si un import est permis par l'allowlist.

    Deux formes de motif sont reconnues :

    - correspondance exacte (``math`` autorise ``math`` seul) ;
    - joker de sous-modules (``collections.*`` autorise ``collections``
      lui-même ainsi que tout ``collections.<quelque chose>``).

    Le préfixe est comparé sur une frontière de point, afin que
    ``collections.*`` n'autorise pas ``collections_extended``.

    Args:
        module_name: Nom pointé du module demandé.
        authorized_imports: Motifs de l'allowlist.

    Returns:
        ``True`` si l'import est autorisé, ``False`` sinon.
    """
    for pattern in authorized_imports:
        if pattern == module_name:
            return True
        if pattern.endswith(WILDCARD_SUFFIX):
            base_module = pattern[: -len(WILDCARD_SUFFIX)]
            if module_name == base_module or module_name.startswith(
                f"{base_module}."
            ):
                return True
    return False
