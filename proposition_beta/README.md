# Proposition beta — sandbox durcie et boucle agentique

Implémentation complète de la **Section V.2 (The Sandbox)** et de la
**Section V.1 (Agentic Framework)** du sujet, isolée dans ce dossier.
Aucun fichier de `src/` n'a été modifié.

Ce qui est réutilisé tel quel depuis `src/` : `models_public`,
`models_private`, `core/exceptions.py`, `core/extraction.py`,
`core/logger.py`.

```
proposition_beta/
├── sandbox/
│   ├── config.py           SandboxConfig étendu (défauts du sujet, is_path_authorized, from_json_file)
│   ├── protocol.py         cadrage JSON longueur-préfixée (remplace multiprocessing.Pipe)
│   ├── mcp.py              contrat MCPClient + manuel d'outils dynamique
│   ├── security.py         ASTSecurityAnalyzer — contrôle statique préalable
│   ├── builtins_guard.py   __builtins__ assaini + __import__ et open gardés
│   ├── fs_guard.py         FileSystemGuard — realpath + allowlist
│   ├── limits.py           RAM, réseau, purge d'environnement, minuterie
│   ├── worker.py           processus enfant autonome
│   ├── core.py             SandboxRunner (parent)
│   ├── cli.py              REPL `uv run sandbox`
│   └── result.py           SandboxExecutionResult
├── core/
│   ├── prompt.py           PromptManager (prompt système + observations)
│   └── loop.py             AgentLoop + BenchmarkLimits
├── tests/                  93 tests
└── sandbox_template.json
```

## Vérification

```bash
uv run pytest proposition_beta/tests/ -q      # 93 passed
uv run flake8 proposition_beta/               # clean
uv run mypy proposition_beta/ --strict        # Success: 20 source files
uv run python -m proposition_beta.sandbox.cli proposition_beta/sandbox_template.json
```

## Les sept verrous, mesurés

| Test `exam_sandbox.sh` | Mécanisme | Statut |
|---|---|---|
| import block | allowlist AST + `__import__` gardé | vérifié |
| builtin block | allowlist de builtins, sans `eval`/`exec`/`compile` | vérifié |
| network block | `socket` hors allowlist **et** module neutralisé | vérifié |
| path restrict | `realpath` + allowlist, liens symboliques inclus | vérifié |
| timeout | SIGALRM (sortie partielle) puis `killpg` (dur) | vérifié |
| memory limit | `setrlimit(RLIMIT_AS, RLIMIT_DATA)` | vérifié |
| MCP protocol | stdio + HTTP, outils exposés comme fonctions Python | vérifié |

Bonus mesuré : les clés d'API du parent sont **invisibles** dans le worker
(`os.environ` n'y contient que `PATH` et `LANG`).

## Les trois décisions structurantes

**1. `subprocess` au lieu de `multiprocessing`.**
`multiprocessing.Pipe` désérialise du pickle. Le worker exécutant du code
hostile par construction, une compromission deviendrait une exécution de
code arbitraire *dans le parent*. J'ai vérifié que le code sandboxé atteint
l'objet `Connection` via `gc.get_objects()` : la faille est réelle, pas
théorique. `subprocess` apporte en plus `env=` (les secrets n'entrent jamais
dans l'enfant), `start_new_session=True` (tuer le groupe élimine les
orphelins qu'un outil aurait laissés) et `-I` (mode isolé).

**2. Timeout à deux niveaux.**
Une minuterie `SIGALRM` dans le worker coupe à T et rend la **sortie déjà
produite** — le sujet exige explicitement de signaler la sortie partielle —
tout en **préservant le namespace**. Si le worker ne répond plus (boucle C
ininterruptible), une échéance dure à T + 2 s tue le groupe de processus et
l'observation annonce alors la perte du namespace.

**3. La sandbox possède le client MCP, et les outils s'exécutent hors
d'elle.**
Le sujet dit deux choses qui n'ont l'air contradictoires que si l'on
confond deux sens du mot « sandbox » : « the sandbox wraps the MCP client »
et « MCP tool actions happen outside the sandbox ». Le schéma de la page 8
tranche : la boîte `Sandbox` contient le `Python Interpreter` **et** le
`MCP Client`, côte à côte.

```
  Parent — SandboxRunner (non restreint)      Worker (domaine restreint)
  ┌────────────────────────────────┐          ┌─────────────────────────┐
  │ connect_mcp / tool_manual      │          │ interpréteur Python     │
  │ _dispatch_tool  ◄──────────────┼── RPC ───┼── read_file(...)        │
  │ [client MCP] + boucle dédiée   │  JSON    │   (proxy généré)        │
  └──────────┬─────────────────────┘          │ imports/chemins/timeout │
             │ stdio / HTTP                   │ /mémoire appliqués      │
         MCP Server                           └─────────────────────────┘
```

`SandboxRunner.connect_mcp(stdio=... | http=...)` ouvre le transport,
appelle `list_tools()`, injecte les outils dans le namespace du worker et
bâtit le manuel du prompt ; `close()` ferme la session. La sandbox enveloppe
donc bien le client, et non l'inverse.

Pourquoi le client ne peut **pas** être dans le domaine restreint : en
transport HTTP il faudrait y rouvrir le réseau, ce qui contredirait
frontalement « No network access ». S'y ajoutent deux conséquences — le code
du LLM atteindrait l'objet client donc le transport, et la durée des outils
retomberait sous le timeout, que le sujet exclut explicitement. Trois tests
verrouillent ces trois points.

Le `tool_dispatcher` reste disponible comme point d'injection prioritaire
(tests, outils purement locaux) : c'est l'inversion de dépendance, pas une
dépendance au protocole.

## Gestion des budgets : contraindre plutôt que prédire

Une prédiction est vérifiée *entre* deux tours, alors que le dépassement
survient *pendant*. Elle n'est donc gardée que là où l'API n'offre aucun
levier.

| Budget | Contraignable | Mécanisme |
|---|---|---|
| Temps | oui | `asyncio.wait_for` + échéance absolue venue du processus |
| Tokens de sortie | oui | `max_tokens` de requête + réserve pour `final_answer` |
| Tokens d'entrée | non | prédiction `×1.25` **et** élagage de l'historique |

Mesure avant/après sur le scénario qui faisait échouer la version
précédente (fournisseur à 52 s par appel, budget de 120 s) :

```
avant : 156 s  -> DÉPASSEMENT de 36 s, tâche perdue
après :  80 s  -> dans les clous
```

Trois points à connaître :

- **L'échéance est absolue**, passée depuis `__main__`
  (`deadline=time.monotonic()+120`). Le budget de la moulinette couvre
  aussi le démarrage de l'interpréteur, du worker et du conteneur Docker :
  mesurer depuis l'entrée dans la boucle surestime le temps disponible.
- **`max_tokens` est envoyé à l'API**, donc la sortie ne peut pas déborder,
  tokens de raisonnement compris. Si le client ne l'accepte pas, la boucle
  le détecte par introspection, continue, et journalise la perte de
  garantie. **`src/llm/openai_compatible.py` doit recevoir ce paramètre**
  (trois lignes dans le payload), sinon le budget de sortie redevient une
  simple estimation.
- **Le modèle est prévenu** avant son dernier tour utile, au lieu d'être
  coupé en plein raisonnement.

Le plafond d'entrée reste le facteur limitant sur MBPP : comme tout le
contexte est renvoyé à chaque appel, le cumul est quadratique et les
6 000 tokens tombent vers la cinquième itération. `max_iterations=10` est
donc inatteignable, et c'est l'élagage de l'historique — pas le réglage des
marges — qui achète des tours supplémentaires.

## Ce que fait la boucle que l'actuelle ne fait pas

- vraies itérations avec historique de conversation, pas un seul tour ;
- arrêt **avant** dépassement des limites dures (itérations, tokens cumulés,
  temps mural) — dépasser invalide la tâche, donc on garde une marge ;
- `CodeExtractionError` renvoyée au modèle en observation au lieu de casser
  le run, et `CodeExtractionResult.feedback()` enfin branché ;
- observation explicite pour les cinq situations exigées : pas de bloc de
  code, bloc malformé interprété, timeout avec sortie partielle, troncature,
  erreur de syntaxe ;
- métriques cumulées correctement, `total_requests` incluant les retries ;
- `KeyboardInterrupt` / `SystemExit` traversent la boucle pour permettre le
  nettoyage Docker ;
- aucune exception métier ne sort : tout échec devient un `SolutionOutput`
  avec `error` renseigné.

## Trois points à trancher ensemble

**1. Les défauts de `SandboxConfig`.** Le sujet montre des listes peuplées
(`math`, `collections`, … et `/testbed`, `/tmp/agent`) ; `src` part sur des
listes vides, et `tests/test_models.py` verrouille ce choix. J'ai repris les
défauts du sujet. Si la moulinette instancie `SandboxConfig()` en attendant
que `import math` passe, la version de `src` échoue. À décider explicitement.

**2. `FORBIDDEN_ATTRIBUTES` inclut `__class__` et `__dict__`.** C'est
volontairement strict : ce sont les points de départ des évasions connues.
Le coût est qu'un code légitime écrivant `self.__class__` est refusé. La
liste est une constante de `security.py`, facile à ajuster — mais tout
assouplissement doit être justifié.

**3. `submit_last_code_on_failure=True`.** Sans `final_answer`, la boucle
soumet le dernier code exécuté avec succès, en gardant `success=False`.
C'est une chance supplémentaire de valider la tâche, pas une affirmation
mensongère. Désactivable pour une étude d'ablation.

## Pour intégrer

1. Déplacer `proposition_beta/sandbox/` vers `src/sandbox/` et
   `proposition_beta/core/{loop,prompt}.py` vers `src/core/`, puis adapter
   les imports (`proposition_beta.` → `src.`).
2. Fusionner `config.py` dans `src/models/models_public.py` (ou le garder
   séparé en `src/models/config.py` comme le prévoit `ARCHITECTURE_SPEC.md`).
3. Ajouter le paramètre `max_tokens` à
   `OpenAICompatibleClient.generate`, et le poser dans le payload :
   `if max_tokens: payload["max_tokens"] = max_tokens`.
4. Ajouter à `pyproject.toml` :
   ```toml
   [project.scripts]
   sandbox = "src.sandbox.cli:SandboxCLIApp.main"
   ```
5. Déplacer `sandbox_template.json` à la racine du dépôt.
6. Déplacer les tests vers `tests/` et supprimer `proposition_beta/` du
   `.gitignore` — en l'état, ce dossier **n'est pas suivi par git**.

Reste à écrire : l'implémentation concrète du client MCP (le contrat
`MCPClient` et tout son cycle de vie côté sandbox sont faits ; il reste à
brancher le SDK `mcp` dans `SandboxCLIApp._build_mcp_client`), les deux
serveurs MCP racine, les neuf outils, les agents MBPP et SWE-bench, la
rotation multi-clés et le rapport de benchmark.
