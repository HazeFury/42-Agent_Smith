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

## Phase 3 — Les chemins détournés

**Quoi ?** En Python, on peut partir de n'importe quel objet et remonter
jusqu'aux entrailles du langage : `f.__globals__` donne par exemple toutes
les variables d'un module. Un attaquant s'en sert pour retrouver ce qu'on a
retiré. On ferme ces chemins à trois endroits :

- **le parent lit le code avant de le lancer** et refuse ces attributs. Le
  code refusé n'a rien exécuté du tout ;
- **`getattr` est surveillé**, car il permet de cacher le nom interdit
  (`"__glo" + "bals__"`) ;
- **un « gardien » est installé dans Python** (le hook d'audit). Python le
  prévient avant chaque action sensible, et il peut dire non. On ne peut
  plus l'enlever. Il interdit ici de lancer des programmes.

Le parent vérifie aussi la forme des réponses du worker : un faux message
ne peut plus le faire planter.

**Pourquoi trois fois ?** Chaque protection rattrape ce que la précédente
ne voit pas.

**Limites connues :**

- `str.format()` peut encore *lire le texte* d'un attribut interdit, mais ne
  donne jamais l'objet lui-même ;
- Python peut exécuter les annotations écrites sous forme de texte
  (`x: "du code"`), par exemple avec `typing.get_type_hints()`. La sandbox
  refuse donc de les évaluer. On peut toujours en écrire, et les
  annotations normales (`x: int`) marchent comme d'habitude ;
- dans un `match`, `case Point(a, b)` est refusé : c'est la classe qui
  choisit les attributs lus (`__match_args__`), et elle pourrait en choisir
  un interdit. Il faut les nommer : `case Point(x=a, y=b)`.

**Fichiers modifiés :** `src/sandbox/static_check.py`,
`src/sandbox/guards.py`, `src/sandbox/core.py`,
`tests/test_static_check.py`, `tests/test_sandbox_security.py`,
`tests/test_sandbox_core.py`

## Phase 4 — Les fichiers

**Quoi ?** Le LLM ne peut ouvrir que les fichiers des dossiers autorisés
par la config (`/testbed` et `/tmp/agent` par défaut). On vérifie le **vrai
chemin** du fichier : `..` et les liens symboliques sont suivis avant de
décider. Il y a deux contrôles :

- la fonction `open()` donnée au LLM est **notre** version, qui vérifie le
  chemin ;
- le **gardien** de la phase 3 vérifie aussi les autres façons de toucher
  un fichier (`os.listdir`, `pathlib`, renommer, supprimer…).

**Pourquoi ?** Sans cela, le LLM pourrait lire le fichier `.env` ou les
variables d'environnement de l'agent, où se trouvent les **clés d'API**.

**Une exception :** les dossiers où Python est installé restent lisibles
(mais pas modifiables), sinon plus aucun `import` ne marcherait.

**Limite connue :** si `os` est autorisé par la config, le LLM peut savoir
qu'un fichier **existe**, mais pas le lire.

**Fichiers modifiés :** `src/models/models_public.py`,
`src/sandbox/guards.py`, `tests/test_models.py`,
`tests/test_sandbox_security.py`

## Phase 5 — Le réseau

**Quoi ?** Une ligne de plus pour le **gardien** : il refuse tout ce qui
touche au réseau (se connecter, écouter, chercher l'adresse d'un site).

**Pourquoi ?** `import socket` est déjà bloqué par la phase 1, mais
seulement parce qu'il n'est pas dans la liste de la config. Avec le
gardien, le réseau reste coupé **quelle que soit la config**.

**Et nos outils MCP en HTTP ?** Ils marchent toujours : c'est le parent qui
parle au serveur MCP, et le gardien n'existe que dans le worker.

**Fichiers modifiés :** `src/sandbox/guards.py`,
`tests/test_sandbox_security.py`

## Phase 6 — La mémoire

**Quoi ?** On demande à **Linux** de refuser toute mémoire au-delà de
`max_memory_mb` (512 Mo par défaut). Quand le code dépasse :

1. il est arrêté ;
2. le worker redémarre, tout propre ;
3. le LLM lit « Execution exceeded the memory limit of 512 MB. The sandbox
   was restarted: its variables are lost ».

`run_tests` (MBPP) s'arrête aussi à ce moment-là, comme pour un timeout. Et
une config avec une limite à 0 ou négative est refusée dès le départ.

**Pourquoi redémarrer ?** Après un manque de mémoire, on ne sait plus dans
quel état est le worker. Repartir de zéro est plus sûr.

**À savoir :** Python occupe déjà environ 45 Mo à lui seul. Une limite de
64 Mo ne laisse donc presque rien au code.

**Fichiers modifiés :** `src/sandbox/guards.py`, `src/sandbox/core.py`,
`src/models/models_public.py`, `src/tools/mbpp_tools.py`,
`tests/test_sandbox_security.py`, `tests/test_mbpp_tools.py`,
`tests/test_models.py`, `tests/test_sandbox_core.py`

## Phase 7 — Le timeout et les processus

**Quoi ?** Deux choses :

- **Un timeout en deux temps.** À la fin du temps autorisé, un minuteur
  arrête le code *de l'intérieur* : le LLM récupère ce qui a déjà été
  affiché, et garde ses variables. Si le code résiste, le parent tue le
  worker une seconde plus tard.
- **Plus de worker oublié.** Si l'agent est tué brutalement, Linux tue
  aussi le worker.

Le temps passé dans un outil MCP ne compte pas : le minuteur est mis en
pause pendant l'appel.

**Pourquoi ?** Avant, un timeout effaçait tout, et le LLM ne savait pas où
son code bloquait. Et un agent tué laissait derrière lui un worker qui
tournait à 100 % du processeur, ce qui ralentissait les tâches suivantes.

**À savoir :** la protection contre les workers oubliés utilise une
fonction propre à Linux. La sandbox ne démarre donc que sous Linux.

**Fichiers modifiés :** `src/sandbox/guards.py`, `src/sandbox/core.py`,
`src/core/exceptions.py`, `src/tools/mbpp_tools.py`,
`tests/test_sandbox_security.py`

## Phase 8 — `SystemExit` et `KeyboardInterrupt`

**Quoi ?** Ces deux exceptions veulent dire « on arrête tout ». Le sujet
interdit de les avaler en silence. Quand le code du LLM en lève une, le
worker prévient le parent, et `execute()` lève **la même** :

- **dans un agent**, la boucle s'arrête proprement et `solution.json` est
  quand même écrit, avec l'erreur et les métriques ;
- **dans le REPL**, `SystemExit` ferme la session avec son code de sortie,
  et `KeyboardInterrupt` revient au prompt ;
- **dans `run_tests`**, c'est simplement un test raté.

**Pourquoi ?** Avant, `SystemExit` devenait une erreur banale, et
`KeyboardInterrupt` tuait le worker sans explication.

**Limite connue :** ce que le code a affiché juste avant l'exception n'est
pas rendu.

**🤝 À voir avec Steph :** une petite modification dans `AgentLoop`
(`src/core/loop.py`), donc dans les deux agents.

**Fichiers modifiés :** `src/sandbox/core.py`, `src/sandbox/cli.py`,
`src/core/loop.py`, `src/tools/mbpp_tools.py`,
`tests/test_sandbox_security.py`, `tests/test_sandbox_cli.py`,
`tests/test_loop.py`, `tests/test_mbpp_tools.py`

## Phase 9 — Les échanges entre le parent et le worker

**Quoi ?** Quatre bugs corrigés dans leur façon de se parler :

- **un très gros `print`** faisait redémarrer le worker, et le LLM perdait
  ses variables. Le worker coupe maintenant le texte **avant** de
  l'envoyer ;
- **l'erreur disparaissait** quand elle arrivait après un long affichage.
  On coupe maintenant l'affichage et l'erreur **séparément**, donc l'erreur
  reste visible ;
- **une réponse en retard** (après un Ctrl+C) pouvait être prise pour la
  réponse suivante. On redémarre maintenant le worker dans ce cas ;
- **un outil qui renvoie une valeur impossible à transmettre** bloquait
  tout. C'est maintenant une erreur normale.

**Pourquoi ?** Ce ne sont pas des trous de sécurité, mais une sandbox qui
perd ses variables ou mélange ses réponses trompe le LLM.

**🤝 À voir avec Steph :** la limite de 200 000 caractères pour SWE-bench
n'a pas changé, mais elle s'applique maintenant à l'affichage et à l'erreur
**séparément**.

**Fichiers modifiés :** `src/sandbox/core.py`, `tests/test_sandbox_core.py`

## Phase 10 — Le LLM connaît les règles

**Quoi ?** Deux choses :

- une ligne « Sandbox rules » est ajoutée au manuel que lit le LLM :
  imports autorisés, dossiers, pas de réseau, temps et mémoire. Elle est
  **générée depuis la config**, donc toujours juste ;
- chaque message de refus dit que c'est la sandbox qui bloque, **et quoi
  faire à la place**. Un test le vérifie pour chaque type de refus.

**Pourquoi ?** Un LLM qui ne connaît pas les règles les découvre en se
cognant dedans, et chaque essai raté lui coûte une itération.

**🤝 À voir avec Steph :** cette ligne s'ajoute au prompt des deux agents,
pour environ 90 tokens par tour. Son TODO sur ce sujet a été retiré de
`src/core/prompt.py`.

**Fichiers modifiés :** `src/mcp/dynamic_manual.py`,
`src/sandbox/core.py`, `src/sandbox/guards.py`, `src/core/prompt.py`,
`tests/test_mcp_manual.py`, `tests/test_sandbox_security.py`

## Phase 11 — Vérification finale (11.1 seulement)

**Quoi ?** On relance une attaque de chaque catégorie de l'examen (import,
fonction interdite, évasion, fichier, réseau, mémoire, timeout), mais cette
fois avec la vraie commande de la sandbox, comme si on la tapait au
clavier. Chaque attaque est refusée, et la session continue ensuite.

**Pourquoi ?** L'examen utilise sûrement cette commande. Les autres tests
passent directement par le code Python, donc ils ne prouvaient pas que le
vrai chemin était protégé.

**Reste à faire :** l'étape 11.2 (lancer les deux agents sur de vraies
tâches, avec Steph) et l'étape 11.3 (documenter la conception).

**Fichiers modifiés :** `tests/test_sandbox_cli.py`
