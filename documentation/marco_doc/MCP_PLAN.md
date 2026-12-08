# Plan d'intégration MCP (FastMCP) : pas à pas pour Claude Code

> Rédigé le 2026-12-08 pour Marco. Ce document se lit **dans l'ordre**. Chaque étape contient :
>
> - **Quoi et pourquoi** : ce qu'on fait, et la phrase du sujet qui l'impose ;
> - **Prompt** : à coller tel quel dans Claude Code (dans le terminal, à la racine du dépôt) ;
> - **Vérification** : la commande à lancer toi-même et le résultat attendu.
>
> Règle d'or : **une étape = un prompt = une relecture du diff = une vérification = un commit (par toi)**.
> Si une vérification échoue, tu ne passes pas à la suite. Tu peux sauter une étape marquée *(optionnel)*.

---

## 0. La vue d'ensemble (à lire avant de coller quoi que ce soit)

### 0.1 Ce que le sujet exige, en une liste

| Exigence | Où dans le sujet |
|---|---|
| La sandbox contient un client MCP qui se connecte à un serveur MCP externe | III.1, point 3 |
| Le serveur MCP tourne dans un **processus séparé** (stdio ou HTTP) | III.1, point 5 |
| `final_answer` n'est **pas** un outil MCP, il est toujours présent | III.1 point 4, V.2 point 2 |
| Outils, **resources** et **prompts** MCP exposés | V.2 point 4 |
| Outils MCP appelables comme fonctions Python depuis la sandbox | V.2 point 4 |
| Testé avec un **serveur MCP inconnu** → découverte dynamique | V.2 point 4 + encadré p.16 |
| `mcp_tools_mbpp.py` et `mcp_tools_swebench.py` **à la racine** | V.2 point 4 |
| Transports **stdio** et **streamable HTTP** | V.2 point 4 |
| Manuel des outils **généré dynamiquement** depuis les schémas, injecté dans le prompt | V.2 point 5 |
| CLI `uv run sandbox [config.json] [--mcp-stdio "cmd" \| --mcp-server URL]`, REPL, `exit` / Ctrl+D | V.2 point 1 |
| `run_tests(code, test_list)` → chaîne JSON `{success, output}` | V.3 point 2 |
| Sandbox et outils MCP = **domaines de sécurité indépendants** ; le temps passé dans un outil ne compte pas dans le timeout sandbox | encadré p.16 |
| Les outils fonctionnent indépendamment de la boucle d'agent | IV.2 |
| `exam_sandbox.sh` contient un test « MCP protocol » | tableau VI.1 |

### 0.2 L'architecture cible

```
┌──────────────────────── processus PARENT (agent_mbpp / uv run sandbox) ───────────────────────┐
│                                                                                               │
│  AgentLoop ──► SandboxRunner ──────────────────────────────┐                                  │
│                  │ possède (« la sandbox enveloppe le client ») │                               │
│                  ▼                                          │                                 │
│               MCPClient (façade SYNCHRONE)                  │  tools_namespace =             │
│                  │  thread dédié + boucle asyncio            │  { "run_tests": wrapper, ... } │
│                  ▼                                          │  (fabriqué par le bridge)      │
│               fastmcp.Client ── stdio / HTTP ──┐            │                                 │
└────────────────────────────────────────────────│────────────│─────────────────────────────────┘
                                                 │            │ pipe IPC JSON (existe déjà !)
                                                 ▼            ▼
                         ┌──────────────────────────┐   ┌─────────────────────────────────────┐
                         │ SERVEUR MCP (processus)  │   │ WORKER sandbox (processus spawn)     │
                         │ mcp_tools_mbpp.py        │   │ code du LLM + proxys run_tests(...)  │
                         │ FastMCP: tools/res/prompts│   │ + final_answer (natif)               │
                         └──────────────────────────┘   └─────────────────────────────────────┘
```

**Pourquoi le client MCP est côté parent et pas dans le worker ?** Le worker est l'endroit le plus verrouillé : environnement effacé (`os.environ.clear()` dans `src/sandbox/core.py`), et bientôt imports restreints, réseau coupé, builtins assainis (V.2 point 3). Un client MCP a besoin de sous-processus (stdio) ou de réseau (HTTP) : il ne peut pas y vivre. Bonne nouvelle : ton `SandboxRunner` fait **déjà** le relais. Dans le worker, `_make_tool_proxy` envoie un message `TOOL_CALL` au parent, le parent exécute `tools_namespace[name](*args, **kwargs)` dans `_handle_tool_call`, et la boucle de `execute()` **met le timeout en pause** pendant ce temps. C'est exactement « MCP hors du timeout sandbox » (encadré p.16). Il ne reste donc qu'à fabriquer ce `tools_namespace` à partir d'un serveur MCP.

### 0.3 Les pièges que ce plan anticipe (tu les retrouveras dans les étapes)

1. **Python 3.10 vs FastMCP 4.x.** La dernière FastMCP (4.2.x, déc. 2026) exige **Python ≥ 3.11**. Le sujet impose 3.10 (IV.1) et ton `pyproject.toml` dit `requires-python = "==3.10.*"`. Il faut donc une FastMCP **3.x** (la 3.1.0 déclare `>=3.10`). `uv` la choisira tout seul, mais on vérifie. Autre détail, ton `.venv` actuel est en **3.11.2** (voir `.venv/pyvenv.cfg`), donc il ne respecte pas ton propre `pyproject`. On corrige ça à l'étape 0.3.
2. **Async vs sync.** FastMCP est 100 % `async`, ta sandbox est synchrone. La doc actuelle `documentation/usage/WRAPPER_SANDBOX_USAGE.md` propose `asyncio.run(...)` **à chaque appel**. C'est un piège : chaque `asyncio.run` crée puis détruit une boucle, alors qu'une connexion stdio/HTTP ouverte est liée à **sa** boucle. Solution retenue : **une** boucle asyncio qui vit dans **un thread dédié**, et une façade synchrone qui lui soumet les coroutines (`asyncio.run_coroutine_threadsafe`).
3. **stdout est sacré en stdio.** Le protocole MCP stdio passe par stdin/stdout du serveur. Un seul `print()` dans le serveur et le client reçoit du JSON-RPC corrompu. Tous les logs vont sur **stderr** (ton `src/core/logger.py` le fait déjà).
4. **Timeout en pause = risque de blocage.** Puisque le temps d'outil n'est pas compté, un serveur MCP qui ne répond plus bloquerait l'agent au-delà des 120 s de la moulinette (VI.1.1). Il faut donc **un timeout côté client MCP**, distinct de celui de la sandbox.
5. **`run_tests` exécute du code non fiable** hors de la sandbox (c'est le principe des domaines séparés). Ce n'est pas une raison pour le faire dans le processus du serveur : sous-processus isolé, timeout, environnement minimal.
6. **Serveur inconnu = noms d'outils imprévisibles.** Un outil peut s'appeler `get-weather` (pas un identifiant Python), `print`, ou `final_answer`. Le bridge doit gérer ces cas.
7. **Les proxys du worker acceptent des arguments positionnels** (`run_tests(code, tests)`) alors qu'MCP n'accepte que des arguments **nommés**. Le bridge doit faire la correspondance grâce au schéma.

### 0.4 Où va le code

Ton `src/mcp/__init__.py` annonce déjà `client.py`, `dynamic_manual.py`, `bridge.py`, et `src/tools/__init__.py` annonce `mbpp_tools.py`. On respecte ce découpage :

| Fichier | Rôle |
|---|---|
| `src/tools/mbpp_tools.py` | fonction pure `run_tests` (aucune dépendance MCP) |
| `mcp_tools_mbpp.py` (racine) | serveur FastMCP qui expose `run_tests` + 1 resource + 1 prompt |
| `src/mcp/client.py` | `MCPServerSpec` (config) + `MCPClient` (façade synchrone) |
| `src/mcp/bridge.py` | découverte → `tools_namespace` (wrappers) + helpers resources/prompts |
| `src/mcp/dynamic_manual.py` | génération du manuel à partir des schémas |
| `src/sandbox/core.py` | `SandboxRunner` accepte une spec MCP et possède le client |
| `src/sandbox/cli.py` | REPL `uv run sandbox` |
| `sandbox_template.json` (racine) | config par défaut (utilisée dans les exemples du sujet) |
| `mcp_tools_swebench.py` (racine) | squelette pour plus tard |
| `tests/fixtures/fake_mcp_server.py` | **faux serveur « inconnu »** pour prouver la découverte dynamique |

---

## Étape 0 : Préparer le terrain

### 0.1 Prompt de cadrage (à coller une seule fois en début de session Claude Code)

**Pourquoi** : Claude Code a tendance à « aider » en faisant trois étapes d'un coup. Toi, tu veux comprendre chaque morceau et pouvoir le défendre en correction (VI.4 : on te demandera des modifications en direct).

**Prompt :**
```
Contexte : projet 42 "Agent Smith" (agent de code Python 3.10, géré avec uv). Je vais te donner
des étapes une par une pour intégrer MCP avec la bibliothèque FastMCP. Règles pour toute la session :
- Fais UNIQUEMENT l'étape demandée, rien de plus. Ne touche pas aux fichiers non cités sans me demander.
- Avant de coder, lis les fichiers concernés et résume en 3-5 lignes ce que tu vas changer.
- Après avoir codé, explique-moi les choix non évidents (en français) et donne la commande de vérification.
- Code : Python 3.10 (pas de syntaxe 3.11+), docstrings, typage complet compatible mypy --strict,
  flake8 (lignes de 79 caractères max), logs via src/core/logger.py (stderr uniquement).
- Ne fais JAMAIS de git commit ni de git push : je commite moi-même.
- Pour l'API FastMCP, ne te fie pas à ta mémoire : vérifie dans la version installée
  (.venv) ou sur https://gofastmcp.com avant d'écrire.
Réponds juste "OK" si c'est clair.
```

### 0.2 Vérifier la branche

**Vérification (toi)** :
```bash
git status            # attendu : "On branch mcp", arbre propre
git log --oneline -3
```

### 0.3 Remettre le venv en Python 3.10

**Quoi et pourquoi** : IV.1 impose Python 3.10, la CI (`unit_test_ci.yml`) teste en 3.10, mais ton `.venv` local est en 3.11.2. Si tu développes en 3.11, tu risques d'utiliser une syntaxe ou une version de lib qui casse en correction. C'est surtout critique ici, puisque FastMCP 4.x n'existe qu'en ≥ 3.11.

**Vérification (toi, pas besoin de Claude Code)** :
```bash
uv run python --version          # si ça affiche 3.11.x :
uv python install 3.10
rm -rf .venv && uv sync
uv run python --version          # attendu : Python 3.10.x
make test                        # attendu : tout vert, comme avant
```

---

## Étape 1 : La dépendance FastMCP

### 1.1 Ajouter FastMCP

**Quoi et pourquoi** : tu as choisi FastMCP plutôt que le SDK `mcp` de base. FastMCP **s'appuie** sur `mcp` (il l'installe en dépendance) et ajoute une API haut niveau : décorateurs `@mcp.tool` / `@mcp.resource` / `@mcp.prompt` qui **génèrent le JSON Schema à partir des annotations de type et de la docstring**, et un `Client` qui devine le transport (chemin/commande → stdio, URL → HTTP). C'est un très bon choix pour V.2 point 5 : le manuel sera généré à partir de ces schémas, donc tes docstrings deviennent la doc que lit le LLM.

**Prompt :**
```
Étape 1.1 : ajoute la dépendance fastmcp au projet avec `uv add fastmcp` (dépendance principale,
pas dev). Le projet impose Python ==3.10.* : vérifie quelle version de fastmcp uv a résolue et
confirme qu'elle supporte 3.10 (les 4.x exigent >=3.11). Si uv échoue, propose-moi une contrainte
de version explicite (ex. "fastmcp>=3,<4") au lieu de la choisir seul. Montre-moi le diff de
pyproject.toml.
```

**Vérification :**
```bash
uv run python -c "import fastmcp, sys; print(fastmcp.__version__, sys.version)"
# attendu : 3.x.y et 3.10.z
uv tree | grep -i -E "fastmcp|^.*mcp "    # tu verras que fastmcp tire "mcp" (le SDK officiel)
uv run fastmcp version
```

> 💡 Astuce : `uv tree` est très parlant en correction pour montrer que tu sais d'où viennent tes dépendances.

### 1.2 Antisèche de l'API installée

**Quoi et pourquoi** : la doc en ligne (gofastmcp.com) décrit la **dernière** version (4.x). Toi tu auras une 3.x. Avant d'écrire du code, on fige la vérité **de ta version** : signatures de `Client`, `StdioTransport`, `StreamableHttpTransport`, `call_tool` (le paramètre de timeout, `raise_on_error`) et les champs du résultat (`data`, `content`, `structured_content`, `is_error`). Ça évite que Claude Code invente des paramètres.

**Prompt :**
```
Étape 1.2 : en inspectant le code de fastmcp installé dans .venv (inspect.signature, lecture des
sources), écris une antisèche courte dans documentation/marco_doc/code/FASTMCP_API.md :
- comment créer un serveur FastMCP, déclarer un tool, une resource, un prompt, et le lancer en
  stdio puis en streamable HTTP (host/port/chemin par défaut de l'URL) ;
- comment créer un Client en stdio à partir d'une commande + arguments (StdioTransport : command,
  args, env, cwd) et en HTTP à partir d'une URL (StreamableHttpTransport) ;
- signatures exactes de list_tools, call_tool (paramètre de timeout ? raise_on_error ?),
  list_resources, read_resource, list_prompts, get_prompt ;
- les champs de l'objet renvoyé par call_tool et ce que contient chacun.
Indique pour chaque point le fichier source où tu l'as vérifié. Pas de code applicatif.
```

**Vérification** : lis le fichier. Tu dois pouvoir répondre sans regarder à : « quelle est l'URL par défaut d'un serveur HTTP FastMCP ? » (normalement `http://127.0.0.1:<port>/mcp`) et « que se passe-t-il si un outil lève une exception côté serveur ? ».

---

## Étape 2 : L'outil MBPP, d'abord sans MCP

### 2.1 La fonction pure `run_tests`

**Quoi et pourquoi** :
- V.3 point 2 : `run_tests(code, test_list)` renvoie **une chaîne JSON** avec `success` (toutes les assertions passent) et `output`.
- IV.2 : « Your tools must work independently of the agent loop ». On écrit donc d'abord une fonction Python normale dans `src/tools/mbpp_tools.py`, testable sans serveur. Le serveur MCP ne sera qu'une fine couche autour.
- Sécurité : ce code vient du LLM. Il n'est **pas** dans la sandbox (domaine MCP séparé, encadré p.16), mais on ne l'exécute pas non plus dans le processus du serveur. Un `while True:` bloquerait le serveur, et un `os._exit()` le tuerait. On utilise donc un **sous-processus** `sys.executable -I` (mode isolé : ignore `PYTHON*` et le dossier courant dans `sys.path`), avec timeout, dans un dossier temporaire et un environnement minimal.

**Prompt :**
```
Étape 2.1 : crée src/tools/mbpp_tools.py avec une fonction
run_tests(code: str, test_list: list[str], timeout_seconds: float = 10.0) -> str.
Spécification (sujet V.3.2) : exécute `code` puis chaque assertion de `test_list`, et renvoie
json.dumps({"success": bool, "output": str}). success est True seulement si TOUTES les assertions
passent.
Contraintes :
- exécution dans un sous-processus (sys.executable, option -I), dans un répertoire temporaire,
  avec un environnement minimal, et un timeout ; en cas de timeout, tue le processus et renvoie
  success=False avec un message clair ;
- chaque assertion est évaluée séparément pour que `output` dise lesquelles échouent (et la
  valeur/erreur), une ligne par test ; une erreur de syntaxe ou une exception dans `code` doit
  donner success=False avec le message d'erreur ;
- `output` est tronqué à une taille raisonnable (constante nommée) pour protéger le budget de
  6000 tokens d'entrée de MBPP ;
- aucune exception ne doit sortir de la fonction (elle renvoie toujours du JSON valide).
Explique-moi comment tu fais passer le code au sous-processus et pourquoi.
Ne crée pas encore de serveur MCP.
```

### 2.2 Ses tests unitaires

**Prompt :**
```
Étape 2.2 : crée tests/test_mbpp_tools.py qui teste run_tests : solution correcte (success True),
une assertion fausse (success False et output qui la mentionne), erreur de syntaxe, exception à
l'exécution, boucle infinie (timeout court, ex. 1 s, et le test doit finir vite), et vérifie que
la sortie est toujours un JSON avec exactement les clés success et output.
```

**Vérification :**
```bash
uv run pytest tests/test_mbpp_tools.py -v       # attendu : tout vert, en quelques secondes
uv run python -c "from src.tools.mbpp_tools import run_tests; print(run_tests('def f(x):\n    return x*2', ['assert f(2) == 4', 'assert f(3) == 7']))"
# attendu : {"success": false, "output": "...test 2 échoue..."}
```

---

## Étape 3 : Le serveur MCP MBPP

### 3.1 `mcp_tools_mbpp.py` avec l'outil `run_tests`

**Quoi et pourquoi** :
- V.2 point 4 : le fichier doit être **à la racine** du dépôt.
- III.1 point 5 : il tourne en **processus séparé**, en stdio ou en HTTP. Il lui faut donc des options en ligne de commande pour choisir le transport.
- La **docstring** et les **annotations de type** de l'outil deviennent le schéma MCP, puis le manuel du LLM (V.2 point 5). Soigne-les : c'est du prompt engineering.
- Rappel du piège n°3 : **zéro `print`** dans le serveur, logs sur stderr.

**Prompt :**
```
Étape 3.1 : crée mcp_tools_mbpp.py à la racine du dépôt : un serveur FastMCP (nom explicite, ex.
"agent-smith-mbpp") qui expose l'outil run_tests(code: str, test_list: list[str]) -> str en
déléguant à src.tools.mbpp_tools.run_tests.
- La docstring de l'outil est lue par le LLM : courte, précise, dit ce qui est renvoyé (chaîne
  JSON {"success", "output"}) et donne un mini exemple d'appel.
- Arguments CLI (argparse) : --transport {stdio,http} (défaut stdio), --host (défaut 127.0.0.1),
  --port (défaut 8000).
- Le serveur ne doit JAMAIS écrire sur stdout en dehors du protocole : pas de print, logs sur stderr.
- Le fichier doit fonctionner avec `python mcp_tools_mbpp.py` lancé depuis la racine du dépôt
  (vérifie que l'import de src.tools fonctionne dans ce cas).
Explique-moi pourquoi un print() casserait le transport stdio.
```

### 3.2 Une resource et un prompt

**Quoi et pourquoi** : V.2 point 4 dit « MCP tools, resources, **and prompts** must be exposed ». Pour prouver que ta chaîne les gère, ton serveur doit en publier au moins un de chaque. Pour rappel :
- **tool** = une action que le modèle déclenche (avec effets) ;
- **resource** = une donnée en lecture seule identifiée par une URI (comme un fichier) ;
- **prompt** = un modèle de message paramétrable, que l'humain ou l'application choisit d'utiliser.

**Prompt :**
```
Étape 3.2 : dans mcp_tools_mbpp.py, ajoute :
- une resource statique avec une URI explicite (ex. "mbpp://guidelines") qui renvoie un court texte
  de bonnes pratiques pour résoudre une tâche MBPP (tester avec run_tests avant final_answer, etc.) ;
- un prompt paramétré (ex. "solve_mbpp_task" avec les arguments task_definition et
  function_definition) qui produit un message d'instructions.
Reste court : ce contenu pourra finir dans le contexte du LLM.
```

### 3.3 Tester le serveur seul, en stdio puis en HTTP

**Quoi et pourquoi** : avant d'écrire **notre** client, on valide le serveur avec un client qu'on n'a pas écrit. Si quelque chose casse plus tard, tu sauras que le problème vient de ton client et pas du serveur. FastMCP 3.x fournit `fastmcp list` et `fastmcp call`.

**Vérification (toi) :**
```bash
# stdio : c'est le client qui lance le serveur en sous-processus
uv run fastmcp list --command "python mcp_tools_mbpp.py" --resources --prompts
#   attendu : run_tests (avec son schéma), la resource mbpp://..., le prompt
uv run fastmcp call --command "python mcp_tools_mbpp.py" run_tests \
    code='def f(x): return x' test_list='["assert f(1) == 1"]'
#   attendu : {"success": true, ...}
#   (si la syntaxe exacte diffère dans ta version : uv run fastmcp list --help / call --help)

# HTTP : le serveur tourne tout seul, le client se connecte par URL
# terminal 1
uv run python mcp_tools_mbpp.py --transport http --port 8000
# terminal 2
uv run fastmcp list http://127.0.0.1:8000/mcp --resources --prompts
```

*(optionnel)* Si tu as Node : `npx @modelcontextprotocol/inspector` ouvre une interface web pour cliquer sur les tools, resources et prompts. C'est très pédagogique pour voir les messages JSON-RPC passer.

> 💡 Petite expérience à faire une fois : ajoute temporairement un `print("coucou")` dans le serveur, relance le `fastmcp list --command ...` et regarde l'erreur. Ensuite, supprime-le. Tu comprendras le piège n°3 pour toujours.

### 3.4 Test unitaire du serveur, en mémoire

**Quoi et pourquoi** : le `Client` FastMCP accepte directement l'objet serveur (transport **en mémoire**, sans sous-processus ni réseau). C'est idéal pour un test rapide et déterministe.

**Prompt :**
```
Étape 3.4 : crée tests/test_mcp_server_mbpp.py qui importe l'objet serveur de mcp_tools_mbpp.py
et, via le transport en mémoire du Client fastmcp, vérifie : que run_tests est listé avec les
paramètres code et test_list, qu'un appel renvoie un JSON valide, que la resource et le prompt
sont listés et lisibles. N'ajoute pas pytest-asyncio : dans chaque test, utilise asyncio.run()
sur une petite coroutine locale. Explique-moi pourquoi asyncio.run est acceptable ICI alors
qu'il ne l'est pas pour la sandbox (piège n°2 du plan).
```

**Vérification :** `uv run pytest tests/test_mcp_server_mbpp.py -v`

---

## Étape 4 : Un client jetable, pour comprendre *(très recommandé)*

**Quoi et pourquoi** : avant d'abstraire, regarde la **forme brute** des réponses : qu'y a-t-il dans `result.data`, `result.content` et `result.structured_content` quand l'outil renvoie un `str` ? Et quand il lève une exception ? Ce que tu vois ici décide de la façon dont le bridge convertira les résultats (étape 7). Ce script n'est pas du code de prod.

**Prompt :**
```
Étape 4 : écris un script d'exploration scratch/try_mcp_client.py (ajoute scratch/ au .gitignore)
qui, avec fastmcp.Client, se connecte à mcp_tools_mbpp.py en stdio (commande "python" + args),
puis en HTTP si on lui passe une URL en argument, et affiche de façon lisible : la liste des tools
avec leur inputSchema complet, les resources, les prompts, puis le résultat BRUT d'un appel
run_tests réussi, d'un appel avec un argument manquant, et la lecture de la resource.
Ensuite explique-moi ce que tu observes sur data / content / structured_content / is_error.
```

**Vérification :**
```bash
uv run python scratch/try_mcp_client.py
uv run python scratch/try_mcp_client.py http://127.0.0.1:8000/mcp   # serveur HTTP lancé à côté
```
Note pour toi : quel champ contient le JSON de `run_tests` ? Que renvoie le serveur pour un argument manquant : une exception côté client, ou un résultat `is_error` ?

---

## Étape 5 : Le client MCP synchrone (`src/mcp/client.py`)

### 5.1 La configuration : `MCPServerSpec`

**Quoi et pourquoi** : le CLI (V.2 point 1) accepte soit `--mcp-stdio "cmd"`, soit `--mcp-server URL`. Les deux s'excluent. On représente ce choix par un modèle Pydantic validé (le sujet aime Pydantic : « configurable using Pydantic models », p.15). Ça évite de passer des chaînes brutes partout.

**Prompt :**
```
Étape 5.1 : dans src/mcp/client.py, crée un modèle Pydantic MCPServerSpec qui représente SOIT
une commande stdio (chaîne découpée avec shlex en commande + arguments, plus un cwd et un env
optionnels), SOIT une URL HTTP (http/https). Exactement un des deux doit être fourni (validator).
Ajoute deux constructeurs de classe pratiques : from_stdio_command(cmd: str) et from_url(url: str).
Pas encore de connexion. Ajoute les tests correspondants dans tests/test_mcp_client.py.
```

**Vérification :** `uv run pytest tests/test_mcp_client.py -v`

### 5.2 La façade synchrone `MCPClient`

**Quoi et pourquoi** : c'est **le** point délicat (piège n°2).
- `_handle_tool_call` dans `SandboxRunner` est synchrone et s'exécute dans le thread principal. On ne peut pas y faire `await`.
- On crée donc un **thread dédié** qui fait tourner **une seule** boucle asyncio pendant toute la vie du client. Une coroutine longue y ouvre `async with Client(...)` et attend un signal d'arrêt. L'entrée et la sortie du contexte se font ainsi dans **la même tâche**, ce qu'exige `anyio`, sur lequel repose le SDK MCP.
- Chaque méthode synchrone (`list_tools()`, `call_tool()`...) soumet une coroutine via `asyncio.run_coroutine_threadsafe(coro, loop)` et attend `future.result(timeout=...)`.
- **Timeout client obligatoire** (piège n°4) : comme le timeout sandbox est en pause pendant un outil, c'est ce timeout-là qui protège tes 120 s.
- Le thread principal reste libre de recevoir SIGTERM/SIGINT (ton `src/core/shutdown.py` les transforme en exceptions dans le thread principal), puis `close()` arrête proprement le thread et le serveur stdio.
- Toute erreur de transport devient une `MCPCommunicationError`, qui existe déjà dans `src/core/exceptions.py`.

**Prompt :**
```
Étape 5.2 : dans src/mcp/client.py, crée la classe MCPClient, façade SYNCHRONE autour de
fastmcp.Client :
- __init__(spec: MCPServerSpec, timeout_seconds: float) ne se connecte pas ; connect() démarre un
  thread daemon qui possède UNE boucle asyncio ; dans cette boucle, une seule tâche ouvre
  `async with` sur le client fastmcp (transport stdio ou streamable HTTP selon la spec) et attend
  un événement d'arrêt, pour que l'entrée et la sortie du contexte aient lieu dans la même tâche ;
  connect() attend que la connexion soit prête (ou lève MCPCommunicationError avec la cause) ;
- méthodes synchrones : list_tools(), call_tool(name, arguments: dict), list_resources(),
  read_resource(uri), list_prompts(), get_prompt(name, arguments) : chacune soumet la coroutine
  avec asyncio.run_coroutine_threadsafe et attend le résultat avec un timeout ; timeout ou erreur
  de transport -> MCPCommunicationError ;
- close() idempotent : signale l'arrêt, attend la fin du thread (avec timeout), ne lève jamais ;
  support du context manager (__enter__/__exit__) ;
- logs sur stderr via src/core/logger.py.
N'utilise PAS asyncio.run() par appel, et explique-moi en commentaire de docstring pourquoi.
Renvoie les objets fastmcp tels quels pour l'instant (la conversion sera faite dans le bridge).
```

**Questions à poser à Claude Code** si ce n'est pas clair : « que se passe-t-il si le serveur stdio crashe pendant un `call_tool` ? » et « si `close()` est appelé depuis un gestionnaire de signal ? »

### 5.3 Le faux serveur « inconnu » et les tests du client

**Quoi et pourquoi** : l'encadré V.2 point 4 dit « The system will be tested with an unknown MCP server ». Le meilleur moyen de prouver que rien n'est codé en dur, c'est un faux serveur dont les outils ont des noms **qu'aucun code de prod ne connaît** : un nom farfelu, un nom invalide en Python, un outil lent. Ce faux serveur servira aux étapes 5 à 9.

**Prompt :**
```
Étape 5.3 : crée tests/fixtures/fake_mcp_server.py, un serveur FastMCP de test, lançable en stdio
et en HTTP (mêmes options CLI que mcp_tools_mbpp.py), qui expose :
- zorglub_multiply(a: int, b: int) -> int ;
- un outil dont le NOM MCP contient un tiret, ex. "weird-name" (via le paramètre name du
  décorateur), qui renvoie un dict ;
- slow_tool(seconds: float) -> str qui dort `seconds` secondes (asyncio.sleep) ;
- failing_tool() qui lève une exception ;
- une resource "fake://info" et un prompt "fake_prompt".
Puis complète tests/test_mcp_client.py : connexion stdio au faux serveur, list_tools contient
zorglub_multiply, call_tool renvoie 42 pour (6, 7), slow_tool plus long que le timeout client
lève MCPCommunicationError, close() est idempotent. Ajoute UN test HTTP : lance le faux serveur
en sous-processus sur un port libre (trouvé avec un socket bindé sur le port 0), attends qu'il
réponde, teste list_tools, puis tue le serveur dans un finally.
```

**Vérification :**
```bash
uv run pytest tests/test_mcp_client.py -v
ps aux | grep fake_mcp_server      # attendu : aucun processus zombie après les tests
```

---

## Étape 6 : Le bridge (`src/mcp/bridge.py`)

### 6.1 Noms d'outils : nettoyage et collisions

**Quoi et pourquoi** :
- Les outils doivent être des **fonctions Python** dans la sandbox (V.2 point 4), donc des identifiants valides. `weird-name` devient par exemple `weird_name`. Le nom MCP **d'origine** reste mémorisé pour l'appel réel.
- `final_answer` est **réservé** : il appartient à la sandbox, pas au serveur (V.2 point 2, « final_answer remains »). Un serveur qui expose un outil `final_answer` ne doit pas pouvoir l'écraser.
- On évite aussi les mots-clés Python (`keyword.iskeyword`) et les noms de builtins.

**Prompt :**
```
Étape 6.1 : crée src/mcp/bridge.py avec une fonction pure qui, à partir de la liste des noms
d'outils MCP, produit un mapping {nom_python: nom_mcp} :
- remplace les caractères invalides par "_", préfixe si le nom commence par un chiffre ;
- évite les mots-clés Python, les noms de builtins, "final_answer" et les noms des helpers
  réservés de l'étape 6.3 (préfixe ou suffixe déterministe, ex. "mcp_" + nom) ;
- gère les collisions après nettoyage (deux noms MCP -> même nom Python) de façon déterministe ;
- loggue un warning (stderr) à chaque renommage.
Tests unitaires dans tests/test_mcp_bridge.py (pas besoin de serveur pour cette partie).
```

### 6.2 Les wrappers d'outils

**Quoi et pourquoi** :
- Le proxy du worker envoie `args` (positionnels) et `kwargs`. MCP n'accepte que des arguments **nommés** (un objet JSON). Le wrapper associe donc les positionnels aux noms de paramètres **dans l'ordre des `properties` de l'`inputSchema`**, et signale une erreur claire s'il y a trop d'arguments ou un doublon. C'est ce qui permet au LLM d'écrire `run_tests(solution, tests)` naturellement.
- **Conversion du résultat** : tout ce qui repasse par le pipe IPC doit être **sérialisable en JSON** (`_send_json`). Selon ce que tu as observé à l'étape 4 : si le résultat est une erreur (`is_error`), on lève une exception, qui arrive dans le code du LLM sous forme de `RuntimeError` avec le message, ce qui lui permet de se corriger. Sinon on prend la donnée structurée si elle existe et est sérialisable, et à défaut on concatène les blocs texte.

**Prompt :**
```
Étape 6.2 : dans src/mcp/bridge.py, ajoute la fabrique de wrappers : pour chaque outil découvert
via MCPClient.list_tools(), crée une fonction Python synchrone (closure, pattern factory) qui :
- accepte *args et **kwargs et les transforme en dict d'arguments nommés selon l'ordre des
  propriétés de l'inputSchema (erreur TypeError claire si trop d'arguments ou argument en double) ;
- appelle MCPClient.call_tool avec le NOM MCP d'origine ;
- convertit le résultat en valeur sérialisable JSON, selon ce que nous avons observé à l'étape 4 :
  erreur d'outil -> exception avec le message du serveur ; sinon donnée structurée si présente et
  sérialisable, sinon concaténation des blocs texte ;
- a un __name__ et un __doc__ utiles (nom Python + description de l'outil).
Ajoute une fonction build_tools_namespace(client) -> dict[str, Callable[..., Any]].
Tests avec le faux serveur (stdio) : zorglub_multiply(6, 7) == 42 en positionnel ET en nommé,
weird_name existe, failing_tool lève une exception lisible, trop d'arguments -> TypeError.
```

### 6.3 Exposer resources et prompts dans la sandbox

**Quoi et pourquoi** : V.2 point 4 dit « tools, resources, and prompts must be exposed ». Les tools deviennent des fonctions. Pour les resources et les prompts, on fournit à la sandbox **quatre helpers** génériques, présents dès qu'un serveur est connecté, qui relaient vers le client MCP : `mcp_list_resources()`, `mcp_read_resource(uri)`, `mcp_list_prompts()`, `mcp_get_prompt(name, **arguments)`. Le préfixe `mcp_` évite toute collision avec un outil du serveur, d'où leur réservation à l'étape 6.1. Comme le reste, ils renvoient des valeurs JSON simples (str, list, dict).

**Prompt :**
```
Étape 6.3 : dans src/mcp/bridge.py, ajoute à build_tools_namespace les quatre helpers
mcp_list_resources(), mcp_read_resource(uri), mcp_list_prompts(), mcp_get_prompt(name, **arguments)
qui relaient vers MCPClient et renvoient des valeurs sérialisables JSON (liste de dicts
{uri, name, description} ; texte de la resource ; liste {name, description, arguments} ; texte
des messages du prompt). Tests avec le faux serveur.
```

**Vérification (6.1 → 6.3) :** `uv run pytest tests/test_mcp_bridge.py -v`

---

## Étape 7 : Brancher MCP dans la sandbox

### 7.1 `SandboxRunner` possède le client MCP

**Quoi et pourquoi** : l'encadré p.16 dit « **The sandbox wraps the MCP client, not the other way around.** » On fait donc en sorte que ce soit `SandboxRunner` qui reçoive la `MCPServerSpec`, crée le `MCPClient`, découvre les outils, construise le `tools_namespace` **avant** de lancer le worker (les noms des proxys sont figés au `spawn`, voir `_start_worker`), et ferme le client dans `close()`. Le paramètre `tools_namespace` existant reste disponible, car `tests/test_sandbox_core.py` l'utilise.

**Prompt :**
```
Étape 7.1 : modifie src/sandbox/core.py : SandboxRunner accepte un paramètre optionnel
mcp_spec: MCPServerSpec | None (et un timeout MCP). S'il est fourni : création et connexion du
MCPClient, construction du namespace via src/mcp/bridge.py, fusion avec tools_namespace (le
namespace MCP ne peut jamais écraser final_answer), puis démarrage du worker comme avant.
close() ferme aussi le client MCP (même si le worker a planté). Si la connexion MCP échoue,
lève MCPCommunicationError sans laisser de worker ou de thread orphelin.
Garde le comportement actuel intact quand mcp_spec est None (tests existants verts).
Explique-moi précisément le trajet d'un appel run_tests(...) depuis le code du LLM jusqu'au
serveur et retour, en citant les fonctions de core.py.
```

**Vérification :**
```bash
make test     # les anciens tests (test_sandbox_core.py) doivent rester verts
```

### 7.2 Les tests d'intégration qui prouvent les exigences du sujet

**Quoi et pourquoi** : ces tests sont tes **preuves** en correction. Chacun correspond à une phrase du sujet.

| Test | Prouve |
|---|---|
| sandbox + faux serveur : `print(zorglub_multiply(6, 7))` → `42` | découverte dynamique, serveur inconnu (V.2.4) |
| sandbox + faux serveur : `run_tests` **n'existe pas** (NameError) | « mandatory tools only present when your own server is connected » (p.16) |
| `final_answer` marche avec le faux serveur, avec le serveur MBPP **et** sans serveur | V.2 point 2 |
| `slow_tool(3)` avec un timeout sandbox de 1 s → réussit | temps d'outil hors timeout sandbox (p.16) |
| `while True: pass` avec serveur connecté → timeout sandbox | la sandbox garde son propre timeout |
| tout ce qui précède en stdio **et** au moins un cas en HTTP | les deux transports (V.2.4) |

**Prompt :**
```
Étape 7.2 : crée tests/test_mcp_sandbox_integration.py avec ces cas (un test par ligne) :
1) SandboxRunner + faux serveur en stdio : print(zorglub_multiply(6, 7)) affiche 42 ;
2) même config : appeler run_tests lève NameError ;
3) final_answer fonctionne avec le faux serveur, avec mcp_tools_mbpp.py, et sans serveur ;
4) slow_tool(3) réussit alors que max_execution_time_seconds vaut 1 ;
5) `while True: pass` avec serveur connecté déclenche bien le timeout sandbox ;
6) avec mcp_tools_mbpp.py : run_tests(code, tests) appelé en positionnel renvoie un JSON dont
   success est True pour une bonne solution ;
7) un cas en HTTP (faux serveur lancé sur un port libre).
Garde les timeouts courts pour que la suite reste rapide.
```

**Vérification :** `uv run pytest tests/test_mcp_sandbox_integration.py -v`. Note la durée : si c'est lent, demande à Claude Code pourquoi (démarrage de FastMCP ? spawn du worker ?).

---

## Étape 8 : Le manuel dynamique

### 8.1 Générer le manuel depuis les schémas

**Quoi et pourquoi** : V.2 point 5 demande un manuel « dynamically generated from the connected MCP server's tool schemas — tool names, descriptions, and parameter types ». Il doit présenter **le nom Python** (après nettoyage de l'étape 6.1), une **signature lisible** (`run_tests(code: str, test_list: list[str]) -> str`) obtenue en traduisant le JSON Schema (`string`→`str`, `integer`→`int`, `number`→`float`, `boolean`→`bool`, `array`→`list[...]`, `object`→`dict`, `anyOf` avec `null`→`X | None`, valeurs par défaut), et une description **courte**.

Contrainte forte : MBPP a **6 000 tokens d'entrée cumulés** (VI.1.1), et le prompt système est renvoyé à chaque tour. Le manuel doit donc tenir en quelques lignes : première phrase de la description seulement, et une ligne pour signaler les helpers resources/prompts sans les détailler.

Ton TODO dans `src/core/prompt.py` contient une phrase importante à mettre dans le manuel : *« Tool calls return a value but display nothing. You only see what you print »*. Sans elle, le LLM appelle `run_tests(...)` sans `print` et ne voit rien.

**Prompt :**
```
Étape 8.1 : crée src/mcp/dynamic_manual.py avec une fonction qui génère un manuel texte compact à
partir des outils découverts (noms Python après nettoyage, signatures traduites depuis
l'inputSchema : types de base, list[...], dict, X | None, valeurs par défaut, type de retour si
outputSchema), de la PREMIÈRE phrase de chaque description, et d'une seule ligne mentionnant les
helpers mcp_list_resources / mcp_read_resource / mcp_list_prompts / mcp_get_prompt. Le manuel
rappelle toujours que final_answer(answer) est fourni par la sandbox, et que les outils renvoient
une valeur sans rien afficher (il faut print). Sans serveur connecté, le manuel ne mentionne que
final_answer. Ajoute une fonction qui estime sa taille en tokens (caractères / 3, comme
CHARS_PER_TOKEN dans src/core/loop.py). Tests dans tests/test_mcp_manual.py, y compris : avec le
faux serveur, le manuel contient zorglub_multiply(a: int, b: int) et weird_name, et NE contient
PAS run_tests.
```

### 8.2 Injecter le manuel dans le prompt système

**Quoi et pourquoi** : `PromptManager.build_system_prompt()` renvoie aujourd'hui une constante (ton TODO : « recevoir le manuel des outils MCP »). On lui passe le manuel. Le `SandboxRunner` expose le manuel (une propriété `manual`), puisque c'est lui qui connaît les outils connectés. Ça respecte la phrase « The manual is what the LLM reads » (V.2 point 5), et ce prompt complet finit dans `SolutionOutput.system_prompt`, que les correcteurs lisent (VI.4.1).

**Prompt :**
```
Étape 8.2 : SandboxRunner expose une propriété `manual` (générée par dynamic_manual à partir des
outils connectés). PromptManager reçoit le manuel à la construction (paramètre optionnel, chaîne
vide par défaut) et build_system_prompt() l'ajoute au prompt système dans une section clairement
délimitée. Ne modifie pas encore le texte de SYSTEM_PROMPT. Mets à jour tests/test_prompt.py.
```

**Vérification :**
```bash
uv run pytest tests/test_mcp_manual.py tests/test_prompt.py -v
uv run python -c "
from src.mcp.client import MCPServerSpec
from src.models.models_public import SandboxConfig
from src.sandbox import SandboxRunner
with SandboxRunner(SandboxConfig(), mcp_spec=MCPServerSpec.from_stdio_command('python mcp_tools_mbpp.py')) as s:
    print(s.manual)
"
# attendu : un manuel court qui contient run_tests(code: str, test_list: list[str]) -> str
```
*(Adapte les noms à ce que Claude Code a réellement créé. Si ces deux lignes ne tournent pas, c'est que l'API n'est pas assez simple.)*

---

## Étape 9 : Le CLI `uv run sandbox`

### 9.1 Fichier de config et point d'entrée

**Quoi et pourquoi** : V.2 point 1 donne les commandes exactes. `uv run sandbox` ne fonctionne que si `pyproject.toml` déclare un script dans `[project.scripts]` : uv installe ton projet en mode éditable dans le venv et crée un exécutable `sandbox` dans `.venv/bin`. Les exemples du sujet utilisent `sandbox_template.json`, donc on le crée à la racine (c'est aussi prévu dans `documentation/FINAL_STRUCTURE.md`). Il est chargé par `SandboxConfig.model_validate_json` (« configurable using Pydantic models and JSON configuration files », p.15).

**Prompt :**
```
Étape 9.1 :
- crée sandbox_template.json à la racine, sérialisation des valeurs par défaut de SandboxConfig ;
- crée src/sandbox/cli.py avec une fonction main() -> int et un parseur argparse :
  argument positionnel optionnel config (chemin JSON), et un groupe mutuellement exclusif
  --mcp-stdio "commande" / --mcp-server URL ; une config invalide donne un message d'erreur
  lisible sur stderr et un code de sortie non nul (pas de traceback) ;
- déclare dans pyproject.toml : [project.scripts] sandbox = "src.sandbox.cli:main" ;
- pour l'instant main() affiche seulement ce qu'il a compris (config + spec MCP) sur stderr.
```

**Vérification :**
```bash
uv sync
uv run sandbox --help
uv run sandbox sandbox_template.json --mcp-stdio "python mcp_tools_mbpp.py"
uv run sandbox --mcp-stdio "x" --mcp-server http://a   # attendu : erreur argparse (exclusifs)
uv run sandbox fichier_inexistant.json                 # attendu : message propre, code != 0
```

### 9.2 La boucle REPL

**Quoi et pourquoi** : V.2 point 1 dit que la sandbox doit « open a prompt, read user-typed code in a loop, and execute each entry inside the sandbox namespace [...] with the connected MCP tool wrappers and final_answer available. After each entry it prints the result or any raised error [...] exits cleanly on the exit command or on EOF (Ctrl+D) ». Tout passe par `SandboxRunner.execute` : mêmes restrictions que pour l'agent, et état persistant entre les entrées (ton worker le gère déjà).

Deux astuces de la bibliothèque standard à demander :
- **Saisie multi-ligne** : `codeop.compile_command` (c'est ce qu'utilise le REPL de Python, via le module `code`) renvoie `None` quand l'entrée est **incomplète** (`def f():` sans corps, par exemple). Tu affiches alors `...` et continues à lire.
- **Afficher la valeur d'une expression** comme le vrai REPL (`>>> 1+1` → `2`) : côté CLI, avec `ast`, si la dernière instruction est une expression, on la réécrit pour qu'elle soit affichée avec `print(repr(...))` si elle n'est pas `None`. Petite culture : le vrai REPL fait ça avec `compile(..., mode="single")`, qui appelle `sys.displayhook`.

**Prompt :**
```
Étape 9.2 : dans src/sandbox/cli.py, implémente le REPL :
- crée le SandboxRunner (config + spec MCP éventuelle) dans un `with` ;
- au démarrage, affiche une bannière courte et le manuel (outils disponibles) ;
- prompt ">>> " / "... " ; saisie multi-ligne avec codeop.compile_command (entrée incomplète ->
  continuer) ; erreur de syntaxe -> l'afficher sans exécuter ;
- si la dernière instruction est une expression, réécris-la avec ast pour afficher son repr
  si elle n'est pas None (comme le REPL Python) ;
- affiche stdout, puis l'erreur éventuelle ; si final_answer est appelé, affiche la valeur
  soumise ;
- "exit" ou EOF (Ctrl+D) -> sortie propre, code 0 ; Ctrl+C pendant la saisie -> annule la ligne
  en cours sans quitter ;
- échec de connexion MCP -> message clair sur stderr, code de sortie non nul.
Les résultats vont sur stdout, les logs sur stderr. Ajoute tests/test_sandbox_cli.py qui pilote
main() avec une entrée simulée (stdin) : expression affichée, état persistant entre deux
entrées, exit, EOF.
```

**Vérification (toi, à la main : c'est ce que fera l'évaluateur) :**
```bash
uv run sandbox
>>> x = 21
>>> x * 2                      # attendu : 42
>>> def f(a):
...     return a + 1
...
>>> f(1)                       # attendu : 2
>>> 1/0                        # attendu : ZeroDivisionError affichée, le REPL continue
>>> exit

uv run sandbox --mcp-stdio "python mcp_tools_mbpp.py" sandbox_template.json
>>> print(run_tests("def f(x): return x", ["assert f(1) == 1"]))
>>> mcp_read_resource("mbpp://guidelines")
>>> final_answer("ok")
>>> (Ctrl+D)

# HTTP : terminal 1
uv run python mcp_tools_mbpp.py --transport http --port 8000
# terminal 2
uv run sandbox --mcp-server http://127.0.0.1:8000/mcp

# serveur inconnu
uv run sandbox --mcp-stdio "python tests/fixtures/fake_mcp_server.py"
>>> zorglub_multiply(6, 7)     # attendu : 42
>>> run_tests                  # attendu : NameError
```
Après chaque sortie : `ps aux | grep mcp_tools` ne doit montrer **aucun** serveur stdio orphelin.

---

## Étape 10 : `agent_mbpp` utilise MCP

### 10.1 Câblage

**Quoi et pourquoi** : `ARCHITECTURE_SPEC.md` prévoit que l'agent MBPP « configure le serveur MCP MBPP local, connecte le client MCP, prépare le namespace sandbox et génère le manuel ». Concrètement, dans `solve()` d'`agent_mbpp.py` :
- le serveur est lancé en stdio avec **`sys.executable`** (le Python du venv) et le **chemin absolu** de `mcp_tools_mbpp.py`, calculé depuis `__file__`. On ne compte ni sur le `PATH` ni sur le dossier courant, puisque la moulinette lance l'agent depuis son propre contexte (V.3 point 1) ;
- le manuel de la sandbox est passé au `PromptManager` ;
- tout est fermé dans le `with` / `finally` existant. Ton `install_signal_handlers()` transforme déjà SIGTERM en exception, ce qui permet aux `__exit__` de tourner. De toute façon, le `killpg` de la moulinette tue aussi le serveur stdio (VI.1.1 : « and any process it spawned »).

**Prompt :**
```
Étape 10.1 : dans agent_mbpp.py, fais en sorte que solve() crée le SandboxRunner avec une
MCPServerSpec stdio qui lance mcp_tools_mbpp.py avec sys.executable et un chemin absolu calculé
depuis __file__, et passe sandbox.manual au PromptManager. Ne change pas encore le texte du
prompt système. Loggue (stderr) le temps de démarrage MCP et la taille estimée du manuel en
tokens. Un échec de connexion MCP doit être géré comme les autres AgentSmithException (code 1,
pas de crash).
```

**Vérification :**
```bash
make run ID=2
# attendu : validation OK comme avant, et dans les logs : temps de démarrage MCP (< ~2 s) et
# taille du manuel. Ouvre evaluations/solution_2.json : system_prompt contient le manuel.
```

### 10.2 Faire réellement utiliser `run_tests` au LLM *(décision à prendre)*

**Quoi et pourquoi** : aujourd'hui, ton prompt système fait faire au LLM `exec(solution)` puis des `assert`. Or V.2 point 3 impose des **builtins restreints**, et `exec` fait partie de ce qu'on retire en premier (c'est prévu dans `src/sandbox/__init__.py` : `builtins_guard.py`). Quand ce verrou arrivera, la méthode actuelle **cassera**. `run_tests(solution, tests)` est alors la manière propre de tester une solution stockée dans une chaîne : le code est écrit une seule fois (bon pour les tokens), l'exécution se fait hors sandbox (domaine MCP), et le résultat JSON est lisible.

Coût : un aller-retour MCP plus un sous-processus par test, soit quelques centaines de millisecondes. C'est négligeable face aux 120 s.

**Prompt :**
```
Étape 10.2 : propose-moi (sans l'appliquer) une nouvelle version de SYSTEM_PROMPT dans
src/core/prompt.py où l'exemple utilise
`print(run_tests(solution, [...tests...]))` au lieu de exec + assert, puis final_answer(solution)
si success est vrai. Contraintes : rester court (budget 6000 tokens cumulés), ne pas répéter ce
que le manuel dit déjà, garder la règle "un seul bloc de code". Donne-moi la taille estimée
avant/après en tokens. J'appliquerai après validation.
```

**Vérification :** lance `make run ID=<n>` sur 5 à 10 tâches différentes, avant et après. Compare le taux de réussite, les tokens d'entrée et le nombre d'itérations dans les `solution_*.json`. Tu gardes la version qui marche le mieux : c'est **ta** décision, et un bon argument en correction.

---

## Étape 11 : Préparer SWE-bench *(squelette seulement)*

**Quoi et pourquoi** : le sujet cite `uv run sandbox --mcp-stdio "python mcp_tools_swebench.py"` (V.2 point 1), et le fichier doit être à la racine (V.2 point 4). Les 7 outils obligatoires (V.5) viendront plus tard. Pour l'instant, on crée un serveur qui **démarre** et lit `TESTBED_PATH` (V.4 : « Your tools must read this exact variable name »). Ça prépare aussi un point à ne pas oublier : en stdio, le SDK MCP ne transmet par défaut au serveur qu'un environnement **réduit**. Il faudra passer `TESTBED_PATH` explicitement via `env` dans la `MCPServerSpec`.

**Prompt :**
```
Étape 11 : crée mcp_tools_swebench.py à la racine : serveur FastMCP avec les mêmes options CLI
que mcp_tools_mbpp.py, qui lit la variable d'environnement TESTBED_PATH (warning sur stderr si
absente) et n'expose pour l'instant AUCUN outil métier (TODO listant les 7 outils de la section
V.5 du sujet). Vérifie (et dis-moi) quel environnement le transport stdio de fastmcp transmet
au serveur par défaut, et si TESTBED_PATH arriverait sans passer env explicitement.
```

**Vérification :**
```bash
TESTBED_PATH=/tmp uv run sandbox --mcp-stdio "python mcp_tools_swebench.py"
>>> final_answer("x")     # attendu : fonctionne (final_answer ne dépend d'aucun serveur)
```

---

## Étape 12 : Qualité et nettoyage

### 12.1 Lint strict et suite complète

**Prompt :**
```
Étape 12.1 : lance `make lint-strict` puis `make test`. Corrige les erreurs flake8 et mypy
--strict dans les fichiers créés ou modifiés pendant l'intégration MCP uniquement, sans
`# type: ignore` sauf justification écrite à côté. Résume ce que tu as corrigé.
```

**Vérification :**
```bash
make lint-strict && make test     # attendu : tout vert (c'est ce que fait la CI sur main)
```

### 12.2 Mettre la doc à jour

**Pourquoi** : `src/mcp/__init__.py` parle de « streamable HTTP (SSE) ». C'est une confusion : SSE est l'**ancien** transport HTTP de MCP, que le streamable HTTP a remplacé. De plus, `WRAPPER_SANDBOX_USAGE.md` montre `asyncio.run` par appel (piège n°2). Une doc fausse coûte cher en correction.

**Prompt :**
```
Étape 12.2 : mets à jour les docstrings de module de src/mcp/__init__.py et src/sandbox/__init__.py
pour refléter ce qui existe vraiment (corrige "streamable HTTP (SSE)" : SSE est l'ancien transport,
on utilise streamable HTTP), et corrige documentation/usage/WRAPPER_SANDBOX_USAGE.md : remplace
l'exemple asyncio.run par appel par une explication de la façade synchrone (thread + boucle
asyncio dédiée) et du trajet complet d'un appel d'outil. Ajoute au README une section courte
"Sandbox & MCP" avec les commandes uv run sandbox du sujet.
```

---

## Annexe A : Checklist de soutenance (à savoir expliquer sans notes)

- [ ] Pourquoi le client MCP est dans le **parent** et pas dans le worker ?
- [ ] Trajet complet de `run_tests(code, tests)` : proxy du worker → `TOOL_CALL` → `_handle_tool_call` → wrapper du bridge → `MCPClient` (thread asyncio) → transport → serveur → sous-processus de test → retour.
- [ ] Pourquoi le temps d'outil n'est pas compté dans le timeout sandbox, et **quel timeout** te protège quand même ?
- [ ] Pourquoi un `print` dans le serveur casse le transport stdio, mais pas le transport HTTP ?
- [ ] Différence entre tool, resource et prompt MCP, avec un exemple de chaque dans ton serveur.
- [ ] Que se passe-t-il si on connecte un serveur qui a un outil `final_answer` ou `get-weather` ?
- [ ] Où le manuel est généré, et comment il change quand on change de serveur (démo avec le faux serveur).
- [ ] Pourquoi `run_tests` lance un sous-processus au lieu d'un `exec` dans le serveur ?
- [ ] Pourquoi FastMCP 3.x et pas 4.x ?
- [ ] Exercice type « modification en direct » (VI.4) : ajouter un outil `hello(name: str) -> str` au serveur MBPP et le montrer dans `uv run sandbox` sans toucher au client. Si ça prend plus de 2 minutes, c'est que la découverte n'est pas vraiment dynamique.

## Annexe B : Ordre de commits suggéré

1. `deps: add fastmcp (3.x for Python 3.10)`
2. `tools: add run_tests pure function + tests`
3. `mcp: add MBPP MCP server (tool, resource, prompt) + tests`
4. `mcp: add sync MCPClient facade + fake server + tests`
5. `mcp: add bridge (naming, wrappers, resources/prompts helpers)`
6. `sandbox: own MCP client, integration tests`
7. `mcp: dynamic manual + prompt injection`
8. `sandbox: interactive CLI (uv run sandbox)`
9. `agent_mbpp: use MCP server and manual`
10. `mcp: swebench server skeleton`
11. `docs/lint: cleanup`

## Sources consultées pour FastMCP

- [Client FastMCP](https://gofastmcp.com/docs/clients/client.md) et [version v3](https://gofastmcp.com/docs/v3/clients/client.md)
- [Transports client v3](https://gofastmcp.com/docs/v3/clients/transports.md)
- [Lancer un serveur (stdio / HTTP)](https://gofastmcp.com/v3/deployment/running-server.md)
- [CLI `fastmcp list` / `fastmcp call`](https://gofastmcp.com/docs/cli/client.md)
- Versions et Python requis : [fastmcp 4.x, Python ≥ 3.11](https://simple-repository.app.cern.ch/project/fastmcp) ; [fastmcp 3.1.0, Python ≥ 3.10](https://pypi.org/project/fastmcp/3.1.0/)
