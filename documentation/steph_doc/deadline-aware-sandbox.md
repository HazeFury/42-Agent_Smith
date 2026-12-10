# Patch sandbox : rendre la deadline de tâche opposable

`deadline-aware-sandbox.patch` — à appliquer avec :

```sh
git apply documentation/steph_doc/deadline-aware-sandbox.patch
```

Fichiers touchés : `src/sandbox/core.py`, `src/models/models_public.py`
(description d'un `Field` uniquement, pas de changement de schéma),
`tests/test_sandbox_core.py`.

## Le problème

La boucle d'agent dispose de 110 s par tâche MBPP (120 s imposées, moins
10 s de marge). Avant chaque itération elle vérifie qu'il reste de quoi
faire un tour complet, et elle réservait pour ça
`SandboxConfig.max_execution_time_seconds`.

Deux conséquences, les deux mauvaises.

**La réserve était trop grosse.** Avec la valeur prescrite par le sujet
(30 s), le portillon exigeait 35 s restantes, donc 2 à 3 itérations
utiles au lieu des 10 annoncées. Un réglage de *sécurité* se retrouvait à
brider le nombre d'itérations de raisonnement. C'est pour échapper à ça
que `agent_mbpp.py` descendait le plafond à 5 s — un contournement, au
prix de la valeur du sujet.

**Et trop petite à la fois.** Le pire cas réel d'un `execute()` était
`30 s (poll) + 1 s (joins) + 10 s (attente du READY au respawn) = 41 s`
contre 30 s réservées — le respawn étant facturé même quand la tâche
n'avait plus de temps pour en profiter. Un dépassement de la deadline mange la marge qui
sert à écrire le fichier de solution : le grader tue le process avant
l'écriture, et la tâche vaut 0 au lieu d'un échec reporté.

La cause tient en une phrase : **un plafond de sécurité servait
d'enveloppe budgétaire.** Ce sont deux grandeurs de natures différentes.

## Ce que le patch change

**1. `execute()` accepte un budget mural de l'appelant.**

```python
def execute(self, code: str, remaining_task_seconds: float | None = None)
```

Deux horloges bornent désormais l'appel, et la plus serrée gagne à chaque
tour du dialogue RPC :

| Variable | Nature | Rôle |
|---|---|---|
| `execution_time_remaining` | compteur | le plafond config, **en pause** pendant un `TOOL_CALL` |
| `task_deadline` | instant | la deadline de l'appelant, **jamais suspendable** |

La pause est inchangée dans son principe : seul le temps d'attente du
worker est décompté, donc une action d'outil MCP n'est pas facturée au
plafond — conforme au sujet (*« MCP tool actions happen outside the
sandbox and are not subject to the sandbox timeout »*). Mais comme cela
rend `execute()` non borné en temps mural par conception, il fallait une
seconde horloge que rien ne suspend. `task_deadline` est un instant et
non un compteur, précisément pour qu'on ne puisse pas oublier de le
décompter.

`None` conserve le comportement actuel : la sandbox reste utilisable
seule, sans boucle autour, et ne fait aucune hypothèse sur le référentiel
d'horloge de son appelant.

**2. Le message de timeout distingue laquelle des deux a déclenché.**

Les deux cas disent au LLM des choses opposées :

- plafond atteint → le code est trop lent, probablement une boucle
  infinie ; le modèle doit le corriger ;
- mur atteint → le code n'a rien à se reprocher (il a peut-être tourné
  2 s sur 30 autorisées), c'est la tâche qui n'a plus de temps.

Ce texte repart dans la conversation via `step.sandbox_output`. Dire
« ton code a dépassé 30 s » à un modèle dont le code a tourné 2 s
l'envoie réécrire une solution qui était peut-être correcte.

**3. Respawn conditionné par l'horloge qui a fermé.**

Dans le bloc `if not has_data`, `_start_worker()` passe sous la branche
qui distingue déjà les deux horloges — la même condition sert donc à deux
décisions, sans critère supplémentaire à maintenir :

- **plafond sandbox atteint** : la tâche a encore du temps, un autre
  `execute()` est probable, le worker est relancé tout de suite pour lui
  épargner le spawn ;
- **deadline de tâche atteinte** : plus rien ne tournera, et attendre
  `READY` ici déborderait précisément la deadline que l'appelant
  s'apprête à vérifier. On ne relance pas ; le garde `if not alive` en
  tête d'`execute()` reconstruira le worker si un appel vient quand même.

C'est ce qui rend la borne honnête — passer un budget mural ne sert à
rien si `execute()` peut encore facturer son redémarrage après avoir
rendu son résultat. Deux détails complètent le bloc : `elapsed_ms` est
mesuré **avant** tout respawn, pour que le coût du spawn n'entre pas dans
la durée rapportée du code ; et l'appel est enveloppé dans un
`try/except Exception: pass`, pour qu'un démarrage défaillant ne remplace
pas le `ExecutionResult` qui porte la cause du timeout — le garde en tête
d'`execute()` réessaiera sans filet et signalera l'erreur là où elle
bloque vraiment.

**4. `WORKER_STARTUP_TIMEOUT_SECONDS` : 10 s → 5 s.**

Un spawn sain répond `READY` en bien moins d'une seconde. Ce plafond ne
mord que sur un démarrage pathologique, et il est payé sur le budget de
la tâche — il n'y a rien à gagner à le laisser large. À noter qu'il
frappe aussi à la **construction** de `SandboxRunner`, qui a lieu après
T0 et que rien ne réserve.

**5. `max_execution_time_seconds` : description seulement.**

Le nom du champ est imposé par le sujet et ne peut pas porter l'exclusion
des appels MCP. Sa `description` le fait donc à sa place — c'est la
définition de référence, et elle se retrouve dans le schéma JSON. Aucun
changement de type, de défaut ni de nom : rien ne casse côté
sérialisation.

## Ordre de merge — important

Le patch est **couplé** au changement côté boucle (`src/core/loop.py`,
`src/models/models_private.py`, `agent_mbpp.py`), déjà fait dans la
branche `agentic_loop` :

- la boucle appelle `execute(code, remaining_task_seconds=...)`, donc
  **sans ce patch** elle lève un `TypeError` à la première exécution
  (mypy le signale sur `agent_mbpp.py`) ;
- la boucle a abaissé son portillon à 8 s, ce qui n'est sûr **que si**
  `execute()` honore la deadline. Appliquer le changement de boucle sans
  ce patch serait donc pire que l'état actuel.

Les deux doivent partir ensemble, dans le même merge.

Côté boucle, pour information : `AgentLimits.sandbox_timeout_seconds`
disparaît (c'était le champ miroir de `max_execution_time_seconds`, tenu
par une docstring et rien d'autre), et `agent_mbpp.py` n'écrase plus le
plafond, qui reprend donc sa valeur prescrite de 30 s.

## Vérifié

Dans un worktree isolé, avec le patch et le changement de boucle
appliqués ensemble : **262 tests passent**, `flake8` propre sur
`src tests agent_mbpp.py`, `mypy` sans régression. Trois tests ajoutés à
`tests/test_sandbox_core.py` couvrent les cas qui comptent :

- une deadline plus serrée que le plafond coupe l'exécution, et le
  message ne blâme pas le code ;
- une deadline généreuse laisse le plafond décider ;
- un budget déjà épuisé (`0.0`) renvoie un résultat d'échec, sans jamais
  passer de valeur négative à `poll()`.

## Deux points laissés de côté

Repérés au passage, hors du périmètre de ce patch :

1. **`authorized_imports` n'est pas implémenté.** `src/sandbox/core.py` ne
   lit jamais ce champ, et `SandboxConfig.is_import_authorized()` n'a
   aucun appelant. Par ailleurs les `default_factory=list` de
   `authorized_imports` et `allowed_directories` donnent des listes vides,
   là où le sujet prescrit des allowlists peuplées par défaut.
2. **Pas de fichier de configuration JSON.** Le sujet demande une config
   « using Pydantic models *and JSON configuration files* » ; les modèles
   existent, mais la configuration est câblée en dur dans `agent_mbpp.py`.
   C'est ce câblage qui avait produit le plafond à 5 s.
