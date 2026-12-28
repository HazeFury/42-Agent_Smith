"""Package de l'environnement d'exécution sécurisé et isolé.

Ce dossier implémente les mécanismes d'isolation et de sécurité imposés par le
sujet (Section V.2 et script exam_sandbox.sh) sans aucune bibliothèque
externe :
- core.py         : SandboxRunner, exécution de code dans un sous-processus
                    isolé et injection de la primitive native final_answer().
- static_check.py : analyse statique du code (AST) avant son exécution, dans
                    le processus parent.
- guards.py       : protections installées dans le worker (builtins, imports,
                    fichiers, réseau, mémoire).
- cli.py          : Mode REPL interactif en ligne de commande pour la
                    commande 'uv run sandbox'.
"""

from src.sandbox.core import SandboxRunner

__all__ = ["SandboxRunner"]
