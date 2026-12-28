# PR #14 : fiche de préparation à la review

Branche `swe` vers `dev`. Comparaison faite entre `d1a7f0f` (dev) et `8a35a4b` (swe).

**Sommaire** : [En bref](#1-en-bref) · [Parcours d'une tâche](#2-parcours-dune-tâche-swe-bench) · [Fichiers racine](#3-fichiers-à-la-racine) · [src/core](#4-srccore) · [src/llm](#5-srcllm) · [src/mcp](#6-srcmcp) · [src/models](#7-srcmodels) · [src/sandbox](#8-srcsandbox) · [src/tools](#9-srctools) · [Résultats](#10-résultats-mesurés) · [Points faibles](#11-points-faibles-à-connaître) · [Questions probables](#12-questions-probables)

---

## 1. En bref

Avant la PR, `agent_swebench.py` était un squelette : il affichait « launched! » et s'arrêtait. Après, il corrige de vrais bugs dans de vrais dépôts (Django, SymPy, etc.) et rend un patch.

La PR fait quatre choses :

1. **Elle crée l'agent SWE-bench** : conteneur Docker, 9 outils, serveur MCP, consignes, cascade de modèles.
2. **Elle adapte la boucle commune** aux tâches longues : historique, rappels, taille des observations. Les réglages par défaut gardent le comportement de MBPP.
3. **Elle clarifie les limites de temps** : une durée par opération, une échéance pour la tâche entière.
4. **Elle ajoute les mesures** : un script d'évaluation et les résultats de runs.

La PR affiche environ 353 000 lignes ajoutées, dont 343 000 sont des logs et résultats dans `benchmark_artifacts/`. Le code à relire (racine, `src`, `scripts`, tests) est bien plus petit.

### Vocabulaire

| Terme | Sens |
|---|---|
| **Sandbox** | Processus Python séparé qui exécute le code écrit par le LLM |
| **Conteneur** | Environnement Docker qui contient le dépôt à corriger, dans `/testbed` |
| **MCP** | Protocole par lequel la sandbox appelle les outils, fournis par un autre processus |
| **Observation** | Ce que le code a affiché, renvoyé au LLM au tour suivant |
| **Patch** | Le `git diff` final, c'est lui qui est noté |
| **Moulinette** | Le programme de correction |
| **Cascade** | Liste ordonnée de modèles : si le premier est indisponible, on passe au suivant |

---

## 2. Parcours d'une tâche SWE-bench

```text
agent_swebench.py
  1. lit task.json, démarre le conteneur Docker
  2. démarre la sandbox, qui lance mcp_tools_swebench.py
  3. boucle (30 tours maximum) :
        LLM écrit du code
          -> la sandbox l'exécute
             -> le code appelle un outil (ex. read_file)
                -> le serveur MCP lance la commande dans le conteneur
          <- l'observation + un rappel reviennent au LLM
  4. le LLM appelle final_answer(get_patch())
  5. écrit solution.json, puis supprime le conteneur
```

**À retenir** : le code du LLM ne tourne pas dans le conteneur. Il tourne dans la sandbox, sur la machine hôte, et n'agit sur le dépôt que par les outils.

---

## 3. Fichiers à la racine

### [agent_swebench.py](../../agent_swebench.py) : le point d'entrée SWE-bench

**Rôle.** Il assemble toutes les pièces et fixe les limites.

| Fonction | Ce qu'elle fait |
|---|---|
| `build_task_prompt` | Consignes + énoncé du bug + indices éventuels |
| `server_environment` | Prépare les variables d'environnement du serveur MCP, sans les clés API |
| `solve` | Crée les clients LLM, la sandbox et la boucle, puis lance le run |
| `with_container_patch` | Récupère le diff du conteneur si le LLM n'a pas soumis de patch |
| `main` | Lit les arguments, démarre le conteneur, écrit la solution, gère les erreurs |

**Limites choisies.**

| Constante | Valeur | Raison |
|---|---|---|
| `TIME_LIMIT_SECONDS` | 900 s | Limite de la tâche |
| `SAFETY_MARGIN_SECONDS` | 60 s | La boucle s'arrête à 840 s pour laisser le temps d'écrire la solution |
| `MAX_ITERATIONS` | 30 | Nombre de tours |
| `MAX_INPUT_TOKENS` / `MAX_OUTPUT_TOKENS` | 300 000 / 10 000 | Budget de tokens |
| `FULL_EXCHANGES` | 3 | Seuls les 3 derniers échanges sont renvoyés en entier |
| `MAX_OBSERVATION_CHARS` | 8 000 | Contre 1 000 par défaut : il faut pouvoir lire du code |
| `EDIT_REMINDER_STEP` | 6 | Sans modification au tour 6, on pousse le LLM à essayer |

**Enjeux.**

- **Ne jamais laisser de conteneur derrière soi.** Il appartient au démon Docker et survit à notre processus. D'où le `with DockerManager(...)` et les signaux transformés en exceptions.
- **Ne pas perdre un travail utile.** Un run arrêté à 30 tours a peut-être déjà la bonne correction : `with_container_patch` la récupère. Dans ce cas `success` reste à `False`, mais le patch est livré et peut être validé.
- **Respecter le choix du LLM.** Depuis le dernier commit, un patch soumis par l'agent n'est plus remplacé par le diff du conteneur.

### [mcp_tools_swebench.py](../../mcp_tools_swebench.py) : le serveur d'outils (nouveau)

**Rôle.** Il expose les 9 outils au LLM. Chaque fonction est une façade courte qui appelle `src/tools/swebench_tools/`.

| Famille | Outils |
|---|---|
| Fichiers | `read_file`, `edit_file`, `list_files` |
| Recherche | `search_code`, `search_function_or_class_definition_in_code`, `find_references` |
| Exécution | `run_tests`, `get_patch`, `run_command` |

**Deux modes**, choisis au démarrage :

- `AGENT_SMITH_CONTAINER` est défini : les commandes vont dans le conteneur (`DockerManager`) ;
- sinon : elles s'exécutent sur la machine, dans `TESTBED_PATH` (`LocalRunner`). Cela permet de tester les outils sans Docker.

**Enjeux.**

- **Les docstrings font partie du prompt** : le manuel donné au LLM est généré à partir d'elles. Les modifier change le comportement de l'agent.
- **Pas de `print()`** : en mode stdio, la sortie standard transporte le protocole MCP.

### [agent_mbpp.py](../../agent_mbpp.py) : simplifié

**Modifications.**

- `load_task`, `check_output_path` et `parse_args` sont partis dans `src/core/agent_cli.py`, pour être partagés avec SWE-bench (environ 100 lignes en moins).
- `MCP_TIMEOUT_SECONDS` devient `MCP_REQUEST_TIMEOUT_SECONDS`, calculé : durée maximale de `run_tests` (15 s) + 5 s. Le résultat reste 20 s, mais le lien entre les deux est maintenant écrit.

**Enjeu.** L'outil doit s'arrêter **avant** que son appelant n'abandonne. Sinon le serveur continue à travailler pour personne. Le reste du comportement de MBPP ne change pas ici.

### [Makefile](../../Makefile)

Une cible ajoutée, `eval-swe`, qui lance [scripts/eval_swebench.sh](../../scripts/eval_swebench.sh) :

```sh
make eval-swe                              # les 6 tâches
make eval-swe IDS="django__django-11066"   # une seule
make eval-swe ARGS="-m NOM -u URL"         # un modèle précis
```

Pour chaque tâche, le script génère l'énoncé, lance l'agent avec la limite de temps, valide avec la moulinette et remplit `summary.csv`.

---

## 4. `src/core`

Le cœur commun aux deux agents.

| Fichier | Modification | Pourquoi |
|---|---|---|
| [agent_cli.py](../../src/core/agent_cli.py) (nouveau) | Arguments, lecture de la tâche, contrôle du chemin de sortie | Éviter le code en double entre les deux agents |
| [loop.py](../../src/core/loop.py) | `trim_history` et rappels optionnels | Tenir 30 tours sans exploser les tokens |
| [reminders.py](../../src/core/reminders.py) (nouveau) | Une note à la fin de chaque observation | Empêcher l'agent de tourner en rond |
| [prompt.py](../../src/core/prompt.py) | Taille des observations et message « rien affiché » réglables | Les besoins de SWE-bench diffèrent de ceux de MBPP |
| [exceptions.py](../../src/core/exceptions.py) | `DockerError` et `ToolError` | Distinguer une panne Docker d'un appel d'outil refusé |
| [logger.py](../../src/core/logger.py) | Niveau lu dans `AGENT_SMITH_LOG_LEVEL` | Passer en DEBUG sans toucher au code |

### `trim_history` : l'historique

Tout l'historique est renvoyé à chaque tour, donc une longue sortie est payée plusieurs fois.

- **MBPP** (par défaut) : on garde les 2 derniers échanges, les autres sont supprimés.
- **SWE-bench** : on garde les 3 derniers en entier. Pour les plus anciens, on garde ce que le LLM a écrit et on remplace l'observation par `[old output removed, N line(s)...]`.

L'agent se souvient ainsi de ce qu'il a fait, sans repayer les sorties. Contrepartie : il peut vouloir relire un fichier déjà lu, d'où les rappels.

### `SWEBenchReminders` : les rappels

Deux comportements ont été observés : relire sans fin les mêmes lignes sans rien modifier, et revérifier sans fin une correction déjà bonne. La note ajoutée dit :

1. combien de tours sont utilisés ;
2. si ce code a déjà été exécuté, ou ces lignes déjà lues ;
3. ce qui manque : une modification, les tests, ou la soumission.

Pour repérer les lectures, `find_reads` analyse le code du LLM avec `ast`, sans l'exécuter. La boucle ne connaît qu'une interface (`Reminders`) : MBPP n'en passe pas, donc rien ne change pour lui.

---

## 5. `src/llm`

Un seul fichier modifié : [providers.py](../../src/llm/providers.py).

**Modifications.**

- `PROVIDERS_AND_MODELS_SWEBENCH`, vide auparavant, est remplie. Ordre : `gemini-3.5-flash-lite`, `laguna-xs-2.1`, `nemotron-3-ultra`, `gemini-3.1-flash-lite`.
- `chosen_providers` renvoie `known[:1]` au lieu de `known`. Un fournisseur peut maintenant apparaître deux fois avec deux modèles ; sans cela, un modèle imposé en ligne de commande recevrait chaque clé en double.

**Enjeux.**

- L'ordre repose sur des mesures (voir [section 10](#10-résultats-mesurés)).
- La cascade est séparée de celle de MBPP, car le volume de tokens exclut certains fournisseurs. Groq, par exemple, plafonne à 8 000 tokens par minute.

---

## 6. `src/mcp`

Un seul fichier modifié : [client.py](../../src/mcp/client.py), qui relie la sandbox au serveur d'outils.

**Modifications.**

- `timeout_seconds` devient `request_timeout_seconds` : la durée maximale d'**une** opération.
- `task_deadline` est ajouté : l'**instant** où toute la tâche doit être finie.
- Chaque requête attend le plus court des deux.

**Exemple.** `run_tests` a droit à 330 s. S'il reste 100 s avant la fin de la tâche, la requête est coupée à 100 s.

**Enjeu.** Sans cela, un outil lent lancé vers la fin dépasserait les 900 s et la solution ne serait jamais écrite.

---

## 7. `src/models`

Un seul fichier modifié : [models_private.py](../../src/models/models_private.py). `models_public.py`, le format échangé avec la moulinette, n'est pas touché.

- **`AgentLimits`** gagne `full_exchanges` (2 par défaut) et `keep_old_exchanges` (`False` par défaut). Ces valeurs reproduisent l'ancien comportement.
- **`CommandResult`** (nouveau) : `stdout`, `stderr`, `exit_code`, `timed_out`, et la propriété `success`.

**Enjeu.** Toutes les commandes externes renvoient le même objet, en local comme dans Docker. `timed_out` distingue « trop long » de « a échoué ».

---

## 8. `src/sandbox`

La sandbox est la partie de ton coéquipier·ère : ces changements sont à valider ensemble.

**[core.py](../../src/sandbox/core.py)**

- `mcp_timeout_seconds` devient `mcp_request_timeout_seconds`.
- `max_output_chars` est réglable (4 000 par défaut, 200 000 pour SWE-bench). La sandbox coupe la **fin** d'une sortie, là où se trouvent les erreurs de tests. On la laisse donc tout passer, et `PromptManager` coupe le **milieu**.
- L'échéance de la tâche est transmise au client MCP à chaque exécution.

**[cli.py](../../src/sandbox/cli.py)**

- `forwarded_environment` transmet trois variables au serveur MCP : `TESTBED_PATH`, `AGENT_SMITH_CONTAINER`, `AGENT_SMITH_EVAL_SCRIPT`. Seulement celles-là, pour ne pas donner les clés API à un serveur qui n'en a pas besoin.

**Bon à savoir.** Le code du LLM est limité à 30 s, mais le temps passé dans un outil n'est pas compté. C'est ce qui permet à `run_tests` de durer 300 s.

---

## 9. `src/tools`

Le plus gros ajout de la PR.

```text
outils (swebench_tools/)
   -> DockerManager  (dans le conteneur)  \
   -> LocalRunner    (sur la machine)     / -> run_subprocess (process.py) -> CommandResult
```

### Les fondations

| Fichier | Rôle |
|---|---|
| [process.py](../../src/tools/process.py) | Seul endroit qui lance une commande. Un échec ou un dépassement de temps est renvoyé, pas levé en exception (code 124 pour un dépassement) |
| [docker_manager.py](../../src/tools/docker_manager.py) | Vie du conteneur : télécharger l'image, démarrer, exécuter, copier un fichier, supprimer |
| [local_runner.py](../../src/tools/local_runner.py) | Mêmes méthodes, sans Docker |
| [mbpp_tools.py](../../src/tools/mbpp_tools.py) | `run_tests` de MBPP : s'ajoute à la limite de 10 s par étape une limite **totale** de 15 s |

**Points clés de `DockerManager`.**

- **`exec_argv`** passe une liste d'arguments, sans shell : un texte comme `a; rm -rf /` venant du LLM reste du texte. C'est la méthode par défaut des outils.
- **`exec_shell`** passe par bash, quand il faut `&&`, un pipe ou conda.
- **Le délai est appliqué dans le conteneur** par la commande `timeout`. Tuer seulement le client Docker laisserait le vrai programme tourner. L'hôte attend un peu plus longtemps, en dernier recours.
- **`use_existing_container`** : le serveur MCP utilise le conteneur sans en être propriétaire, donc il ne le supprime jamais.
- **`copy_in`** passe par `cat` et non `docker cp`, qui échoue avec Docker rootless.

### Les 9 outils (`swebench_tools/`)

| Fichier | À retenir |
|---|---|
| [common.py](../../src/tools/swebench_tools/common.py) | `truncate` coupe les longues sorties **et le dit** au LLM |
| [paths.py](../../src/tools/swebench_tools/paths.py) | Traduit `/testbed` vers le vrai chemin et refuse les `../` qui sortent du dépôt |
| [file_tools.py](../../src/tools/swebench_tools/file_tools.py) | `edit_file` exige que l'ancien texte apparaisse **exactement une fois**, puis vérifie la syntaxe Python |
| [search_tools.py](../../src/tools/swebench_tools/search_tools.py) | Trois recherches basées sur `grep`. « Rien trouvé » est une réponse, pas une erreur |
| [execution_tools.py](../../src/tools/swebench_tools/execution_tools.py) | Tests, patch et commandes libres |

**Détails d'`execution_tools.py`.**

- `run_tests` lance le script d'évaluation de la tâche, mais ne montre que la partie entre les marqueurs de début et de fin des tests. Le reste serait du bruit payé en tokens.
- `get_patch` fait `git add -A` avant le diff, sinon les fichiers créés seraient oubliés.
- `run_command` refuse les commandes destructrices courantes (`rm -r`, `git reset --hard`, `git stash`, etc.). C'est un garde-fou contre les maladresses, **pas une protection de sécurité**.

**Enjeu commun.** Un message d'erreur est lu par le LLM. Il doit donc dire quoi faire ensuite, pas seulement que cela a échoué.

---

## 10. Résultats mesurés

Six tâches, deux runs par modèle (`benchmark_artifacts/benchmark_*`) :

| Modèle | Réussite | Tours en moyenne |
|---|---|---|
| gemini-3.5-flash-lite | 12/12 | 6,6 |
| laguna-xs-2.1 | 11/12 | 7,4 |
| nemotron-3-ultra | 12/12 | 12,3 |

**Effet des rappels** (gemini, un seul run par version sauf la dernière) :

| Version | Réussite | Tours sur `sympy-14711` |
|---|---|---|
| Sans rappels | 5/6 | 30, échec |
| Rappel au tour 10 | 6/6 | 17 |
| Version des benchmarks | 12/12 (2 runs) | 8 et 10 |

**Sans les indices** (`hints_text`) : 3 tâches, 2 runs, 6/6 réussies.

**À dire honnêtement.** Six tâches, c'est peu, et l'agent a été réglé sur ces mêmes tâches. Les résultats sont encourageants, mais ne prouvent pas qu'il réussira aussi bien sur d'autres.

---

## 11. Points faibles à connaître

Mieux vaut les annoncer que les découvrir en review. Au moment de cette fiche, les 739 tests passent, ainsi que flake8 et mypy.

### Vérifiés en exécutant le code

1. **`edit_file` abîme un fichier qui n'est pas en UTF-8.** Sur un fichier latin-1, modifier une ligne remplace aussi les `é` des autres lignes par `�`, sans avertissement. Rare, mais le patch serait pollué.
2. **`edit_file` ne peut pas créer de fichier.** Il faut passer par `run_command`.
3. **`paths.py` ne suit pas les liens symboliques.** Un lien du dépôt vers `/etc` permet de lire en dehors. Dans le conteneur l'impact est faible ; en mode local, c'est la vraie machine.
4. **La liste noire de `run_command` se contourne**, par exemple avec `find . -delete`.
5. **`search_code` peut renvoyer un texte vide** si le texte n'est trouvé que dans un fichier binaire. `read_file` fait de même au-delà de la fin du fichier.

### Vus à la lecture

6. **Les rappels ne voient que `edit_file`.** Si le LLM modifie un fichier avec `run_command` (un `sed`, par exemple), la note continue de dire « Nothing is edited yet ».
7. **La marge de fin n'est pas garantie.** Lire le patch à la fin peut attendre jusqu'à 120 s, alors que la marge est de 60 s. Cela suppose un Docker bloqué.
8. **Le code 137 est toujours lu comme un dépassement de temps**, alors qu'il peut aussi signaler un manque de mémoire.
9. **Les limites sont écrites deux fois** : « 30 replies and 10000 output tokens » est en dur dans le prompt, en plus des constantes.
10. **Un commentaire est mal placé** dans `docker_manager.py` : l'explication du code 124 se trouve au-dessus de `DEFAULT_HOST_TIMEOUT_SECONDS`.

### Sur la PR elle-même

11. **`benchmark_artifacts/` pèse 17 Mo** et noie le diff. Garder les `summary.csv` et `run_info.txt` pourrait suffire.
12. **Les runs portent la mention `-dirty`** : ils ont mesuré du code pas encore commité. De plus, `with_container_patch` et `reminders.py` ont été modifiés dans le commit qui a suivi. On ne peut donc pas rattacher ces résultats à une version exacte.
13. **La sandbox n'applique pas encore ses limites** d'imports, de dossiers et de mémoire (`SandboxConfig`). Le code du LLM tourne donc sur l'hôte sans ces protections. Ce n'est pas introduit par cette PR, mais la question peut venir.

---

## 12. Questions probables

**Pourquoi un serveur MCP plutôt que des appels directs ?**
Les outils sont dans un processus séparé et testables seuls. La sandbox les découvre automatiquement et le manuel du LLM est généré à partir d'eux.

**Pourquoi `DockerManager` et `LocalRunner` ?**
Ils ont les mêmes méthodes. Les outils ne savent pas lequel ils utilisent, ce qui permet de les tester sans Docker.

**Pourquoi exiger un texte unique dans `edit_file` ?**
S'il apparaît deux fois, choisir au hasard pourrait modifier du code que le LLM n'a jamais lu. On refuse et on demande plus de contexte.

**Que se passe-t-il si l'agent n'a pas fini à temps ?**
La boucle s'arrête à 840 s, le diff du conteneur est récupéré, la solution est écrite, puis le conteneur est supprimé.

**MBPP peut-il avoir régressé ?**
Les nouveaux réglages de la boucle ont des valeurs par défaut identiques à l'ancien comportement, et les tests passent. Le changement réel est la limite totale de 15 s dans `run_tests`. Aucune évaluation MBPP n'a été relancée pour cette fiche : `make eval-regression` permet de le vérifier.

**Pourquoi `success=False` alors que la tâche est validée ?**
`success` dit si l'agent a soumis lui-même sa réponse. La moulinette, elle, teste le patch. Un run arrêté à 30 tours peut donc être validé : c'est arrivé avec nemotron sur `sympy-14711`.
