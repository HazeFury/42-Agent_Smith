# État des lieux — Agent Smith

> **Date :** 2026-12-07 · **Branche :** `dev` (commit `fbc6e95`, après la PR #7 `agentic_loop`)
> **Sources :** sujet v1.1 (`agent-smith_subject.pdf`), toute la doc de `documentation/`, le code de `src/` et les points d'entrée, la moulinette locale.
> **Vérifications faites :** `make test` → **178 tests passent**. `flake8` et `mypy --strict` ne signalent rien sur notre code.

---

## 1. En bref

| Bloc du sujet | Avancement | Commentaire |
| :--- | :---: | :--- |
| Modèles Pydantic (V.1.1, V.3, V.4) | ✅ | Conformes au `models_public.py` de la moulinette |
| Boucle Thought → Code → Observation (V.1) | ✅ | Fonctionne pour MBPP, budget tokens géré |
| Extraction multi-formats (V.1) | ✅ | Markdown, XML, Hermes JSON, ReAct, avec feedback au LLM |
| Client LLM multi-providers (V.6) | 🟡 | Client unique compatible OpenAI. **Ni rotation de clés, ni retries, ni fallback** |
| Agent MBPP, CLI (V.3) | 🟡 | Validé sur la moulinette. Pas de budget temps, pas d'outil MCP `run_tests` |
| Sandbox : moteur d'exécution (V.2) | 🟡 | Worker `spawn`, IPC JSON, timeout, `final_answer`. Bugs connus non corrigés |
| Sandbox : sécurité (V.2.3) | ❌ | Imports, fichiers, réseau, mémoire et builtins **non restreints** |
| Sandbox : CLI REPL `uv run sandbox` (V.2.1) | ❌ | Ni `cli.py`, ni `[project.scripts]` |
| MCP : client, serveurs, bridge, manuel (V.2.4-5) | ❌ | `src/mcp/` vide, pas de `mcp_tools_*.py` |
| Outils obligatoires (V.5) | ❌ | `src/tools/` vide |
| Agent SWE-bench + Docker (V.4) | ❌ | `agent_swebench.py` est un squelette |
| `BENCHMARK_REPORT.md` (V.7) | ❌ | Il y a eu des essais de modèles sur MBPP (notes dans `src/main.py`), mais pas sur SWE-bench |
| README (VII) | 🟡 | En-tête 42 conforme, mais encore celui du template |

**Résumé :** la **chaîne MBPP de base** fonctionne de bout en bout : tâche → LLM → extraction → sandbox → `solution.json` → validation par la moulinette. Ce qui manque est surtout ce qui conditionne la note : la **sécurité de la sandbox** (`exam_sandbox.sh` doit passer à 100 %), **MCP et les outils** (testés indépendamment, y compris avec un serveur inconnu), puis **SWE-bench** et le **rapport de benchmark**.

---

## 2. Ce qui est accompli

### 2.1 Socle du projet
- `uv`, Python 3.10, Makefile complet (`install`, `run ID=…`, `run-agent`, `debug`, `test`, `lint`, `lint-strict`, `fclean`).
- CI GitHub : tests et lint strict sur chaque PR vers `main`.
- Logger centralisé vers **stderr** (`src/core/logger.py`), guide d'usage dans `usage/LOGGER_USAGE.md`.
- Hiérarchie d'exceptions `AgentSmithException` (`src/core/exceptions.py`). `FinalAnswerSignal` hérite de `BaseException`.
- Clés API lues depuis `.env` (`src/llm/api_keys.py`, `.env.example`). Aucune clé dans le code.

### 2.2 Modèles de données
- `models_public.py` reprend le contrat de la moulinette (`StepMetrics`, `SolutionOutput`, `SandboxConfig`, `MBPPTaskInput`, `SWEBenchTaskInput`), avec en plus `SolutionOutput.to_file()` et `SandboxConfig.is_import_authorized()` (gère les jokers `.*`).
- `models_private.py` : `AgentLimits`, `LLMResponse`, `CodeExtractionResult` (et son `feedback()`), `ExecutionResult`.

### 2.3 Client LLM
- `OpenAICompatibleClient` (httpx) : un seul client pour Gemini, Groq, Cohere, OpenRouter, NVIDIA, Mistral et Cloudflare.
- Il envoie les `stop` sequences et `max_tokens`, mesure la latence et compte les tokens (y compris les tokens de raisonnement). Une réponse 429 lève `LLMQuotaExhaustedError`.
- Classement des providers et modèles disponibles gratuitement : `steph_doc/LLM_RANKING_*.md`. Les essais MBPP sont notés dans `src/main.py` : `gemini-3.5-flash-lite` obtient 10/10.

### 2.4 Extraction du code
- `CodeExtractor` essaie les formats dans cet ordre : Markdown, XML `<invoke>`, `<tool_call>` JSON, ReAct.
- Les formats autres que Python deviennent `result = outil(...)` suivi de `print(result)`, comme le demande le sujet.
- Le LLM reçoit un retour explicite quand aucun code n'est trouvé, quand un bloc n'est pas fermé, quand des blocs supplémentaires sont ignorés ou quand le JSON est invalide.

### 2.5 Boucle agentique (`src/core/loop.py`)
- Les dépendances sont injectées (LLM et sandbox sous forme de `Protocol`), donc on peut les remplacer par des faux dans les tests.
- Budget tokens : arrêt quand il reste moins de 100 tokens de sortie, estimation des tokens d'entrée avant chaque appel, historique tronqué au prompt système, à l'énoncé et au dernier échange.
- Une erreur gérée remplit `SolutionOutput.error` au lieu de faire planter le programme. Chaque étape produit un `StepMetrics` complet.

### 2.6 Sandbox (moteur d'exécution, `src/sandbox/core.py`)
- Un worker `spawn` persistant : les variables sont conservées d'une étape à l'autre, l'environnement est vidé et le worker a son propre groupe de processus.
- La communication passe uniquement par du JSON (pas de `pickle`). Le worker démarre avec une poignée de main `READY`.
- Le timeout tue le groupe de processus puis relance le worker. Le temps passé dans les outils (exécutés côté parent) n'est pas compté.
- `final_answer()` est injecté dans le namespace. La sortie est tronquée à 4 000 caractères avec un avertissement.
- Ces choix sont documentés dans `marco_doc/code/SANDBOX.md`, `steph_doc/ALTERNATIVES_FORK.md` (pourquoi `spawn`) et `steph_doc/SANDBOX_REVIEW.md` (revue avec bugs reproduits).

### 2.7 Agent MBPP (`agent_mbpp.py`)
- La CLI suit le sujet : `--task-file`, `--output`, `--model-name`, `--provider-url`.
- Les gestionnaires de signaux sont installés avant toute ressource (`src/core/shutdown.py` : SIGTERM/SIGINT deviennent `SystemExit`, donc les blocs `finally` s'exécutent).
- Les limites MBPP sont respectées : 10 itérations, 6 000 tokens en entrée, 1 500 en sortie.
- `make run ID=…` enchaîne dump, agent et validation.

### 2.8 Documentation de conception
- `PLANNING.md` (répartition sur 5 semaines), `STEPS.md` (les 7 étapes), `steph_doc/ARCHITECTURE_SPEC.md` (classes cibles), `FINAL_STRUCTURE.md` (arborescence cible), `steph_doc/NOTIONS.md` (glossaire), `usage/WRAPPER_SANDBOX_USAGE.md` (fonctionnement prévu du bridge MCP).

---

## 3. Ce qu'il reste à faire (grandes lignes)

L'ordre suit ce qui bloque la validation du projet. Les quatre conditions de réussite (VI.3) sont : MBPP 4/5, SWE-bench 2/3, **tous les outils passent leurs tests indépendants**, **la sandbox passe tous les tests de sécurité**.

### 3.1 Sécurité de la sandbox — bloquant pour `exam_sandbox.sh`
Le sujet impose d'utiliser uniquement la bibliothèque standard. Les modules prévus (`security.py`, `builtins_guard.py`, `fs_guard.py`, `limits.py`) n'existent pas encore.
- **Imports** : `__import__` filtré selon `authorized_imports`, plus une analyse AST.
- **Builtins** : dictionnaire `__builtins__` réduit (`eval`, `exec`, `compile`, `open` brut, `breakpoint`…) et blocage des attributs dunder (`__subclasses__`, `__globals__`, `__closure__`…).
- **Fichiers** : `open` contrôlé avec `realpath`, limité à `allowed_directories`. Cela empêche aussi de lire `.env` et `/proc/<ppid>/environ` (constaté dans la revue).
- **Réseau** : imports réseau refusés et `socket` neutralisé.
- **Mémoire** : `resource.setrlimit(RLIMIT_AS)` dans le worker. Le paramètre `max_memory_mb` est **actuellement ignoré**.
- **Exceptions** : `KeyboardInterrupt` et `SystemExit` levées par le code exécuté doivent remonter jusqu'à la boucle. Aujourd'hui, `SystemExit` est transformé en résultat d'erreur et `KeyboardInterrupt` tue le worker.
- Un **test d'attaque par verrou**.
- Un fichier `sandbox_template.json` avec l'allowlist du sujet (la valeur par défaut de `SandboxConfig` est vide) et le chargement de la config depuis un JSON.

### 3.2 Bugs connus de la sandbox (`SANDBOX_REVIEW.md`, toujours présents)
1. Réponses décalées après une interruption du parent : il faut numéroter les requêtes ou tuer le worker. `reset()` a le même défaut.
2. Un outil qui renvoie une valeur non sérialisable autre que `TypeError` (structure circulaire) désynchronise le canal.
3. La troncature garde seulement le début, donc le message d'erreur final disparaît. Il faut garder le début **et** la fin.
4. Un `print` de plusieurs Mo dépasse `MAX_IPC_BYTES` et tue le worker, qui perd alors ses variables. Il faut tronquer dans le worker.
5. Le code exécuté peut écrire sur le canal IPC via `__closure__` d'un proxy. Il faut valider les messages reçus et bloquer les dunders.

### 3.3 CLI de la sandbox (V.2.1)
- `uv run sandbox [config.json] [--mcp-stdio "cmd" | --mcp-server URL]` : REPL interactif, sortie par `exit` ou Ctrl+D.
- Il faut déclarer `[project.scripts] sandbox = …` dans `pyproject.toml`. Il faudra aussi y corriger le nom (`template-42-project`) et retirer la source `mazegenerator`, restes du template.

### 3.4 MCP — bloquant (testé avec un serveur inconnu)
- **Client** : transports `stdio` **et** streamable HTTP, découverte des tools, resources et prompts. La dépendance `mcp` n'est pas encore dans `pyproject.toml`.
- **Bridge** : chaque outil devient une fonction Python dans la sandbox. Le relais par le pipe existe déjà (`tools_namespace`) et il reste à le brancher sur le client.
- **Manuel dynamique** : généré à partir des schémas des outils et injecté dans le prompt système (`PromptManager.build_system_prompt` renvoie aujourd'hui une constante).
- **Serveurs à la racine** : `mcp_tools_mbpp.py` (`run_tests(code, test_list)` qui renvoie le JSON `{success, output}`) et `mcp_tools_swebench.py`.

### 3.5 Outils obligatoires SWE-bench (V.5), testés indépendamment
- `read_file` (format `n: ligne`), `edit_file`, `list_files`.
- `search_code` (format `/chemin:n contenu`), `search_function_or_class_definition_in_code`, `find_references`.
- `run_tests()`, `get_patch()` (`git -c core.fileMode=false diff`), `run_command(command, workdir)`.
- Ils doivent lire la variable **`TESTBED_PATH`**.
- Une **erreur de syntaxe ou de lint** introduite par une modification doit être signalée dans la sortie de l'outil (exigence V.1).

### 3.6 Client LLM : résilience (V.6, obligatoire)
- **Rotation des clés sur 429** : on charge déjà toutes les clés, mais on n'utilise que la première.
- **Retries** avec backoff, en remplissant `StepMetrics.retries` (toujours à 0) et `total_requests`.
- Fallback vers un autre provider (recommandé).
- Un délai maximal par appel, calculé sur le temps restant (TODO dans `openai_compatible.py`).

### 3.7 Boucle et prompt
- **Budget temps** : transmettre T0 et l'échéance à `AgentLoop.run()` (TODO dans `agent_mbpp.py`). Pour l'instant, le timeout de 120 s n'est surveillé que par la moulinette.
- Prompt système complet (V.1.6) : documentation des outils, exemple Thought/Code/Observation, raisonnement sur plusieurs tours, consigne SWE-bench `final_answer(get_patch())`, imports autorisés.
- Paramétrer la boucle par benchmark : SWE-bench a 30 itérations, 300 000 tokens en entrée et 10 000 en sortie. La gestion de l'historique (aujourd'hui seulement le dernier échange) devra s'adapter.

### 3.8 Agent SWE-bench (V.4)
- CLI complète, chargement de `SWEBenchTaskInput`.
- Docker : démarrer le conteneur, choisir l'architecture (sandbox dans le conteneur, ou sur l'hôte avec les outils MCP qui passent par `docker exec`), **nettoyage garanti** même sur SIGTERM (le mécanisme de `shutdown.py` est prêt).
- Premiers essais sur `sympy__sympy-14711`, `sympy__sympy-13480` et `pydata__xarray-4629`. Objectif : 2/3 en moins de 900 s.

### 3.9 Livrables
- **`BENCHMARK_REPORT.md`** à la racine : 5 modèles ou plus, 2 providers ou plus, les mêmes 3 tâches SWE-bench ou plus. Il doit contenir un tableau des résultats, la fiabilité des providers, au moins 2 métriques intermédiaires, une étude d'ablation et une conclusion. Les `solution.json` correspondants doivent être commités dans `benchmark_artifacts/`.
- **README** en anglais : description, instructions, ressources, **usage de l'IA**, architecture, boucle, sandbox, outils, résultats du benchmark.
- Préparation de la soutenance : exercices de modification en direct (2 à 5 min) sur l'agent MBPP.

### 3.10 Ménage
- `src/main.py` est un script d'essai manuel. Il faudra le supprimer ou le déplacer, en gardant les notes sur les modèles pour le rapport.
- `src/utils/math_helpers.py` est un reste du template.
- `FINAL_STRUCTURE.md` et `ARCHITECTURE_SPEC.md` décrivent la **cible** (`src/agent/`, `key_manager.py`, `config.py`…) et divergent par endroits du code actuel (`models_public`/`models_private`, `api_keys.py`). Il faudra les aligner une fois les choix arrêtés.
- `make lint` analyse aussi le dossier local `moulinette/` (ignoré par git) et échoue en local. Il faut l'ajouter à `--exclude`. Par ailleurs, `MOULINETTE` vaut `../moulinette` par défaut alors que la copie locale est dans `./moulinette`.

---

## 4. Priorités proposées

1. **Sécurité de la sandbox et correction des bugs 1 à 5.** C'est la condition éliminatoire la plus directement testable, et tout le reste s'exécute dans la sandbox.
2. **MCP (client, bridge, manuel) et `mcp_tools_mbpp.py`.** On valide l'architecture complète sur MBPP, qui fonctionne déjà, avant d'ajouter Docker.
3. **Rotation des clés, retries et budget temps.** C'est obligatoire, et les quotas gratuits deviendront limitants pendant le benchmark.
4. **Outils SWE-bench, Docker, puis agent SWE-bench.**
5. **Campagne de benchmark, rapport et README.** Il faut prévoir de la marge, car les quotas gratuits ralentissent les essais.
