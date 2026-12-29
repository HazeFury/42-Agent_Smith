# Audit d'Agent Smith

Audit du 29 décembre 2026, selon les consignes de `.claude/audit.md`.
État des points mis à jour le même jour, sur le commit `920e498` et les
modifications en cours.

**Verdict : le projet est solide et respecte presque tout le sujet.** Les
cinq points importants sont réglés. Il reste surtout du ménage.

| Symbole | Sens |
|---|---|
| ✅ | corrigé |
| 🔧 | corrigé, mais pas encore dans un commit |
| ⬜ | à faire |
| ➖ | laissé tel quel, volontairement |
| 🤝 | partie sandbox, à voir avec le binôme |

**Non testé :** les scripts `exams/` ne sont pas sur la machine.

## Ce qu'il reste à faire

### A. Avant le rendu

1. **Faire les commits en attente** (points 🔧) : `read_file`, code mort,
   `check_keys.py`, `TODO`, README, docstrings et commentaires,
   `pyproject.toml` (avec `uv.lock`) et Makefile.
2. **`.env.example` :** supprimer la ligne `CLOUDFLARE_COUNT_ID`.
3. **`documentation/` :** décider à deux de ce qui reste. Ni le code ni le
   README n'y renvoient, et c'est le seul endroit encore en français.

### B. 🤝 Pour le binôme (`src/sandbox/`)

1. Créer `/tmp/agent` au démarrage (point 11).
2. Supprimer `reset()`, la commande `RESET` et les champs `truncated` et
   `execution_time_ms`.
3. Facultatif : simplifier `SandboxRunner.execute()`.

### C. Facultatif

1. Fusionner `eval_mbpp.sh` et `eval_swebench.sh`.
2. Une seule fonction pour les `main()` des deux serveurs MCP.

### D. À la toute fin

1. `make lint` et `make test`.
2. Relancer les 6 tâches d'examen : la dernière série date d'avant la
   correction de `read_file` et la suppression du code mort.
3. Récupérer `report_charts.py` et `report_tables.py` dans la corbeille, ou
   accepter de les perdre.

---

## 1. Points importants

### ✅ 1. `kill -9` laissait un conteneur orphelin (`57e4a4e`)

- **Problème :** la grille demande de tuer l'agent (« kill -9 or Ctrl+C »),
  puis de vérifier qu'aucun conteneur ne reste. `kill -9` ne peut pas être
  intercepté, donc le nettoyage ne tournait pas.
- **Correction :** le conteneur exécute `cat` et reste relié à l'agent. Si
  l'agent meurt, l'entrée se ferme, `cat` s'arrête et Docker supprime le
  conteneur.

### ✅ 2. Les outils renvoyaient de faux chemins en mode isolé (`ff99e35`)

- **Problème :** avec `TESTBED_PATH=/un/dossier`, `search_code` renvoyait
  `/testbed/pkg/mod.py`, qui n'existe pas sur la machine.
- **Enjeu :** « All mandatory tools pass independent tests » est éliminatoire.
- **Correction :** `to_prompt_path` est supprimé. Les outils renvoient le vrai
  chemin.

### ✅ 3. Certaines erreurs d'un fournisseur arrêtaient la tâche (`bfbf439`)

- **Problème :** avec 402, 408, 413, 422, 529 ou une réponse 200 mal formée,
  l'agent s'arrêtait, même si d'autres clés étaient prêtes.
- **Correction :** ces erreurs font passer au client suivant. Seul le code 400
  arrête encore la tâche : c'est voulu, car une requête mal formée échouerait
  partout.

### ✅ 4. Le conteneur avait accès à Internet (`d0f8868`)

- **Problème :** seul le prompt interdisait de chercher la solution en ligne,
  et la triche vaut 0.
- **Correction :** `--network none`, avec `PIP_NO_BUILD_ISOLATION=0`. Sans
  cette variable, `pip install -e .` échoue sur `pytest-10051`, car `pip` ne
  peut plus télécharger ses outils de construction.
- **Vérifié :** les tests des 7 tâches donnent le même résultat avec et sans
  réseau, avant et après le patch.
- **Limite :** si un outil de construction manque dans l'image, `pip` échouera
  encore. Aucune des 7 tâches n'est dans ce cas.

### ✅ 5. `make fclean` effaçait des fichiers uniques

- **Problème :** `report_charts.py` et `report_tables.py`, qui génèrent les
  graphiques et les tableaux du rapport, étaient ignorés par git. Ils
  faisaient aussi échouer `make lint`.
- **État :** ils ne sont plus dans le projet, et `make lint` passe.
- **Attention :** la seule copie trouvée est dans la corbeille. Ne pas la
  vider s'il faut un jour refaire les graphiques.

---

## 2. Importance moyenne

| N° | État | Problème | Solution |
|---|---|---|---|
| 6 | 🔧 | `read_file` après la fin du fichier renvoyait du vide. L'agent répondait alors « rien n'a été affiché », ce qui est faux. Vu dans 2 exécutions sur 218 : `laguna` a répété la même lecture 12 fois, jusqu'à la limite de 30 itérations. | L'outil répond « has no line N: the file is shorter » |
| 7 | ✅ `abfe7c5` | `total_time_seconds` ne comptait pas le démarrage de Docker | L'heure de départ est prise dans `main()` |
| 8 | ➖ | `edit_file` abîme les fichiers non UTF-8 : un `é` latin-1 est remplacé sans avertissement | Rien à faire : aucun fichier Python des 6 tâches d'examen n'est concerné |
| 9 | ⬜ | Le sujet cite « syntax error or lint violation », mais seule la syntaxe est vérifiée | Savoir l'expliquer : la grille ne le demande pas |
| 10 | 🔧 | `check_keys.py` ne vérifiait que les modèles MBPP | Il vérifie maintenant les deux listes |
| 11 | ⬜ 🤝 | `/tmp/agent` est autorisé mais jamais créé : y écrire donne `FileNotFoundError` | Le créer au démarrage de la sandbox |
| 12 | ⬜ 🤝 | `typing.get_type_hints` permet encore d'atteindre `os` | Limite connue : préparer l'explication. L'audit hook bloque ensuite les fichiers, les processus et le réseau |
| 13 | ✅ | Les commits cités dans le rapport n'étaient pas dans l'historique de la branche | Tags `benchmark-models` et `benchmark-final`, présents aussi sur GitHub |

---

## 3. Code mort et fichiers inutiles

### À supprimer

- ✅ `src/utils/` et `tests/test_math_helpers.py` : restes du template
  (`920e498`).
- 🔧 Les trois `TODO`.
- 🔧 `SandboxSecurityError`, `SandboxTimeoutError` et `SandboxMemoryError`
  ([exceptions.py](../../src/core/exceptions.py)) : jamais levées.
- 🔧 `estimate_tokens` ([dynamic_manual.py](../../src/mcp/dynamic_manual.py)) :
  utilisée seulement par les tests (voir la note Q1 à la fin).
- 🔧 Le paramètre `inner_timeout` d'`exec_argv`, dans `DockerManager` et
  `LocalRunner` : aucun outil ne s'en servait. Celui d'`exec_shell` sert, il est
  gardé.
- ⬜ 🤝 `SandboxRunner.reset()` et la commande `RESET`, ainsi que les champs
  `truncated` et `execution_time_ms` : jamais lus par l'agent.

### À corriger

- 🔧 **`pyproject.toml` :** le projet s'appelle maintenant `agent-smith`. La
  configuration `ruff`, inutile avec flake8, et `mazegenerator` sont supprimés.
- 🔧 **Docstrings :** toutes réécrites en anglais simple, au format PEP 257 /
  Google, y compris celle de `src/sandbox/__init__.py`.
- 🔧 **`check_keys.py` :** il ne se dit plus ignoré par git, et `make test`
  lance maintenant son test.
- ⬜ **`.env.example` :** `CLOUDFLARE_COUNT_ID` est une faute de frappe, et
  cette variable n'est lue nulle part.
- 🔧 **Langue :** il n'y a plus de français dans le code, les tests, les
  scripts, le Makefile et `.env.example`.
- 🔧 **Commentaires :** seuls les indispensables sont gardés, en anglais simple.
  Ceux de `src/mcp/` et `src/sandbox/`, déjà en anglais, n'ont pas changé.

### ⬜ Le dossier `documentation/`

Environ 9 000 lignes de feuilles de route, de revues et de réponses brutes
d'IA. `FINAL_STRUCTURE.md` décrit une structure qui n'existe pas. Garder les
guides d'usage et retirer le reste : git en conserve l'historique.

---

## 4. Architecture et simplicité

L'architecture est bonne : boucle indépendante du benchmark, outils séparés de
l'agent, fournisseurs interchangeables. Trois simplifications valent le coup :

1. ⬜ **Scripts d'évaluation :** environ 80 % des lignes d'`eval_swebench.sh`
   sont aussi dans `eval_mbpp.sh`. Un seul script avec le benchmark en
   argument suffit.
2. ⬜ **Serveurs MCP :** les deux `main()` sont identiques à un mot près. Une
   fonction commune les remplace.
3. ⬜ 🤝 **`SandboxRunner.execute()` :** 217 lignes, avec le même bloc
   « redémarrer puis renvoyer l'échec » répété. Une petite méthode le
   remplace. `_start_worker()` arrête déjà l'ancien worker, donc les
   `_terminate_worker()` placés juste avant sont inutiles.

`AgentLoop.run()` peut rester tel quel : il est long, mais il se lit de haut en
bas. Les 4 modifications en direct de la grille y sont faciles à placer.

---

## 5. Makefile

Le sujet n'impose aucun Makefile, donc rien n'est non conforme. Nettoyé :

- 🔧 `NAME` et `VERSION` ne servaient pas : supprimés.
- 🔧 `test-file` était identique à `test` : supprimé.
- ➖ `lint` et `lint-strict` font la même chose, car `strict = true` est dans
  `pyproject.toml`. Les deux règles sont gardées : c'est l'usage à 42.
- 🔧 `.pytest_cache` était écrit deux fois dans `clean`.

---

## 6. Face à la grille

| Critère | État |
|---|---|
| CLI, modèles Pydantic, métriques | ✅ |
| Sécurité de la sandbox | ✅ sur les attaques essayées |
| MCP et découverte des outils | ✅ |
| MBPP | ✅ 93/100 le 29 décembre, 1,2 itération en moyenne |
| SWE-bench | ✅ 6/6 le 29 décembre, 3,7 itérations en moyenne |
| Rapport de benchmark | ✅ 10 modèles, 7 tâches, 3 ablations |
| Nettoyage Docker | ✅ y compris avec `kill -9` |
| Anti-triche | ✅ conteneur sans réseau |

Ces deux séries utilisent `gemini-3.1-flash-lite`, sans passer par un modèle de
secours. Celle de SWE-bench (11 h 52) a tourné avec le conteneur sans réseau,
mais avant la correction de `read_file` et la suppression du code mort.

**À savoir pour l'oral**

- L'examen tire 3 tâches parmi 6 fixées d'avance, et il faut en réussir 2.
- `pytest-10051` n'en fait pas partie. Elle est dans le rapport pour montrer
  comment l'agent se comporte ailleurs : 2 réussites sur 24 essais menés
  jusqu'au bout.
- L'`eval_script` est fourni dans `task.json`. Il ne faut pas le confondre avec
  `scripts/eval_swebench.sh`, qui est à nous.

---

## Note Q1 : pourquoi deux valeurs de caractères par token ?

*Réglé : `estimate_tokens()` et sa constante sont supprimées, il ne reste que
2,25 dans `loop.py`.*

Q1 : oui, c'est un peu bizarre, et le 3 ne sert presque à rien.

2,25 dans loop.py compte vraiment. Avant chaque appel au LLM, la boucle estime les tokens à envoyer et s'arrête si le total dépasserait la limite. D'après le commentaire du code, les vrais runs MBPP descendent jusqu'à 2,57 caractères par token : avec 3, on sous-estimait.
3 dans dynamic_manual.py n'a aucun effet sur l'agent. Il sert seulement à estimate_tokens(), qui n'est appelée que par les tests, pour vérifier que les règles de la sandbox restent courtes.
Avoir deux valeurs n'est donc pas un bug, mais ça embrouille pour rien. Le plus clair serait de supprimer estimate_tokens() et sa constante, et de tester directement la longueur du texte (len(rules) < 300, équivalent à la limite actuelle de 100 tokens). Il ne resterait que 2,25, dans la boucle.
