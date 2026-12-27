# Sécurisation de la sandbox : ce qui a été fait, phase par phase

> Résumé simple, pour comprendre et expliquer les grandes lignes.
> Le détail des choix est dans `FEUILLE_DE_ROUTE_SANDBOX.md`.

**L'idée générale.** Le code écrit par le LLM tourne dans un processus à
part, le **worker**. L'agent, lui, est le **parent**. On protège à trois
moments :

1. **avant** l'exécution, le parent lit le code et refuse ce qui est
   interdit ;
2. **pendant** l'exécution, le code n'a accès qu'à des versions sûres des
   fonctions de Python ;
3. **en dernier recours**, Python et Linux bloquent eux-mêmes les fichiers,
   le réseau et la mémoire.

---

## Phase 0 — Préparer le terrain

**Quoi ?** On a d'abord écrit une liste d'attaques, sous forme de tests.
Les attaques pas encore bloquées sont marquées « échec attendu », et on
retire la marque quand la protection arrive. On a aussi mis dans
`SandboxConfig` les valeurs par défaut du sujet, et créé deux fichiers
vides : un pour le parent, un pour le worker.

**Pourquoi ?** Pour savoir à tout moment ce qui est protégé et ce qui ne
l'est pas encore.

**Fichiers modifiés :** `tests/test_sandbox_security.py`,
`tests/test_models.py`, `tests/test_sandbox_core.py`,
`src/models/models_public.py`, `src/sandbox/static_check.py`,
`src/sandbox/guards.py`, `src/sandbox/core.py`, `src/sandbox/__init__.py`

## Phase 1 — Les imports

**Quoi ?** Quand Python rencontre `import x`, il appelle en réalité une
fonction, `__import__`. On donne au code du LLM **notre** version, qui
vérifie d'abord que `x` est dans la liste autorisée. Sinon, le LLM reçoit
un message qui lui dit ce qui est refusé et ce qu'il peut utiliser.

**Le piège.** Un module autorisé peut en cacher un interdit : `typing`
contient `sys`, et `random` contient `os`. On ne donne donc pas le vrai
module au LLM, mais une **copie sans les modules interdits**.

**Pourquoi ?** `import os` suffit à lancer des commandes ou à lire
n'importe quel fichier.

**Fichiers modifiés :** `src/sandbox/guards.py`,
`src/sandbox/static_check.py`, `src/sandbox/core.py`,
`tests/test_sandbox_security.py`, `tests/test_models.py`,
`tests/test_mbpp_tools.py`

## Phase 2 — Les fonctions de base de Python

**Quoi ?** Python offre des fonctions disponibles sans import (`print`,
`len`…), appelées **builtins**. Certaines sont dangereuses, comme `eval`
qui exécute n'importe quel texte. On ne donne au LLM qu'une **liste de
fonctions sûres**. S'il essaie `eval`, il lit « eval() is disabled in the
sandbox ».

**Pourquoi une liste de ce qui est permis, plutôt que de ce qui est
interdit ?** Si on oublie une fonction, elle est bloquée au lieu d'être
ouverte. L'oubli ne crée pas de trou.

**Fichiers modifiés :** `src/sandbox/guards.py`,
`tests/test_sandbox_security.py`, `tests/test_mbpp_tools.py`
