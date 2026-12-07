# Revue de la nouvelle sandbox (`src/sandbox/core.py`)

> **Date :** 2026-12-02. **Version relue :** copie de travail non commitée sur la branche `agentic_loop`, comparée au dernier commit.
> **Vérifications :** 166 tests passent ; `flake8` et `mypy` sont propres sur `core.py`. Les bugs ci-dessous ont été reproduits avec des scripts temporaires.

## En résumé

Net progrès comme **moteur d'exécution**, mais ce n'est **pas encore un bac à sable sécurisé**. Priorité proposée : les bugs 1 à 4 (ils peuvent fausser ou interrompre une évaluation), puis les verrous de sécurité du sujet.

## Ce qui est réussi

- `spawn` au lieu de `fork` : le worker n'hérite plus de la mémoire ni des connexions du parent.
- IPC en JSON au lieu de `pickle` : le parent ne désérialise plus d'objets arbitraires.
- Les outils s'exécutent dans le parent et leur durée n'est pas comptée dans le timeout (vérifié avec un outil de 2 s et un timeout de 1 s).
- Attente du message `READY` au démarrage, arrêt de tout le groupe de processus.
- Le timeout sur une boucle infinie fonctionne et le runner repart ensuite.

## Bugs à corriger

### 1. Résultats décalés après une interruption du parent

Si une exception sort de `execute()` pendant l'attente (signal, interruption), le worker reste vivant et son résultat reste dans le canal. L'appel suivant le lit à la place du sien.

```python
class Boom(Exception): pass
def alarm(*_): raise Boom()

signal.signal(signal.SIGALRM, alarm)
signal.setitimer(signal.ITIMER_REAL, 0.2)
try:
    runner.execute("import time; time.sleep(0.6); print('FIRST')")
except Boom:
    pass
time.sleep(0.8)
runner.execute("print('SECOND')").output   # obtenu : 'FIRST\n'
```

**Piste :** tuer le worker si une exception quitte la boucle d'attente, et/ou numéroter les requêtes et rejeter les réponses d'un autre numéro.

`reset()` a le même défaut : il accepte n'importe quel message contenant `status: OK`, y compris un résultat resté d'une exécution précédente.

### 2. Un outil qui renvoie une structure circulaire fait planter l'appel

```python
def circular():
    a = []
    a.append(a)
    return a

runner = SandboxRunner(config, {"circular": circular})
runner.execute("circular()")        # ValueError levée dans le parent
runner.execute("print('NEXT')")     # reçoit l'échec de l'appel précédent ; NEXT n'est jamais exécuté
```

**Cause :** dans `_handle_tool_call`, seul `TypeError` est attrapé autour de `_send_json`.
**Piste :** attraper aussi `ValueError` et `RecursionError`.

### 3. La troncature supprime le message d'erreur

```python
runner.execute("print('A'*5000); 1/0")   # ZeroDivisionError absente de output
```

Le LLM voit un échec sans en connaître la cause.
**Piste :** garder le début **et** la fin de la sortie, ou placer l'erreur en premier.

### 4. Un gros `print` tue le worker

```python
runner.execute("keep = 1")
runner.execute("print('x'*3_000_000)")   # Sandbox IPC error: bad message length
runner.execute("print(keep)")            # NameError : les variables sont perdues
```

La réponse contient la sortie deux fois (`stdout` et `output`), ce qui dépasse `MAX_IPC_BYTES` (5 Mo).
**Piste :** tronquer `stdout`, `stderr` et `output` dans le worker, avant l'envoi.

### 5. Le code exécuté peut écrire directement sur le canal IPC

La connexion est accessible via la fermeture d'un proxy d'outil. Avec un outil nommé `slow` :

```python
import json
c = slow.__closure__[0].cell_contents
c.send_bytes(json.dumps({"cmd": "EXECUTION_RESULT", "status": "OK",
                         "data": {"execution_time_ms": "abc"}}).encode())
```

Ici le parent lève `ValueError`. Par construction, on peut aussi fabriquer un faux résultat (non testé).
**Piste :** valider `data` dans un `try` (par exemple avec Pydantic) et redémarrer le worker si c'est invalide. Bloquer `__closure__` dans l'analyse AST réduira l'exposition.

## Exigences du sujet (section V.2) pas encore remplies

| Exigence | Test effectué | Résultat |
| :--- | :--- | :--- |
| Imports en liste blanche | `import socket`, `import os` | ❌ autorisés |
| Fichiers limités à `allowed_directories` | lecture d'un fichier hors liste | ❌ autorisée |
| Pas de réseau | création d'une socket | ❌ autorisée |
| Limite mémoire | 300 Mo alloués avec `max_memory_mb=64` | ❌ paramètre ignoré |
| Builtins restreints | lecture du code | ❌ non implémenté |
| Propagation de `KeyboardInterrupt` et `SystemExit` | levées dans le code exécuté | ❌ converties en résultat d'erreur (`KeyboardInterrupt` tue aussi le worker) |
| Timeout d'exécution | boucle infinie | ✅ |

Une partie de ces verrous est prévue dans des modules séparés (`security.py`, `builtins_guard.py`, `fs_guard.py`, `limits.py`) qui n'existent pas encore.

### Attention : les secrets restent accessibles

`os.environ.clear()` ne suffit pas. Le code exécuté a retrouvé une variable témoin dans `/proc/<ppid>/environ`. Et tant que l'accès aux fichiers est libre, `.env` est lisible.

## Tests à ajouter dans `tests/test_sandbox_core.py`

- environnement du worker vide ;
- pause du timeout pendant un appel d'outil ;
- les cas 1 à 5 ci-dessus ;
- un test par verrou de sécurité au fur et à mesure de leur ajout.

## Ménage avant commit

- `src/sandbox/core_origin.py` est identique à la version du dernier commit, et `src/sandbox_first/` semble être une autre copie : Git garde déjà l'historique, mieux vaut ne pas les committer.
- Dans `src/main.py`, le commentaire qui parle d'un worker créé par `fork` est périmé.
