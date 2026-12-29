# L'odyssée d'un `run_tests()`

> Récit pas-à-pas du trajet d'un appel de fonction, depuis la ligne écrite par
> le LLM jusqu'à l'observation qui lui revient.
> Schéma de référence : [`process_and_thread.svg`](../marco_doc/process_and_thread.svg)

## Le décor : 4 processus, 2 threads

Avant de suivre l'appel, il faut bien voir **qui existe déjà** au moment où le
LLM écrit sa ligne. Tout a été monté au démarrage, dans
[`agent_mbpp.py:160-168`](../../agent_mbpp.py#L160-L168) :

| | Qui | Créé par | Rôle |
|---|---|---|---|
| **P1** | L'agent (programme principal) | `uv run python -m agent_mbpp` | la boucle Thought → Code → Observation |
| **P2** | Worker sandbox « agent » | `SandboxRunner._start_worker()` → `multiprocessing` **spawn** | exécute le code que le LLM écrit |
| **P3** | Serveur MCP | `StdioTransport` → sous-processus `python mcp_tools_mbpp.py` | détient la **vraie** fonction `run_tests` |
| **P4** | Worker sandbox « tests » | créé **à la demande**, dans P3, par `mbpp_tools.run_tests()` | exécute le code candidat et les `assert` |

Et dans P1 il y a **deux threads** :

- le **thread principal**, 100 % synchrone : `AgentLoop`, `SandboxRunner`,
  `_handle_tool_call` ;
- le thread **`mcp-client`**, qui fait tourner une boucle `asyncio`
  ([`src/mcp/client.py:136`](../../src/mcp/client.py#L136)). Il existe parce que
  `fastmcp.Client` est entièrement asynchrone alors que tout le reste est
  synchrone. Un seul thread, une seule *event loop*, pour toute la session — la
  docstring du module explique pourquoi : `asyncio.run()` ferme sa boucle à
  chaque appel, et une connexion stdio ouverte appartient à la boucle qui l'a
  ouverte. Rouvrir à chaque appel voudrait dire relancer le serveur MCP à chaque
  appel.

Point clé de vocabulaire : **processus = RAM isolée** (il faut sérialiser pour se
parler), **thread = RAM partagée** (il suffit de se passer un objet, mais il faut
un mécanisme de synchronisation).

---

## Acte 0 — Le LLM apprend que `run_tests` existe

Le LLM ne voit jamais MCP. Il ne voit qu'un **manuel en texte**. Au démarrage,
`SandboxRunner._connect_mcp` demande au serveur la liste de ses outils
(`list_tools`), et `build_manual`
([`src/mcp/dynamic_manual.py:94`](../../src/mcp/dynamic_manual.py#L94)) la
transforme en une ligne par fonction :

```text
Functions available in the sandbox:
- final_answer(answer): provided by the sandbox, call it once with your final answer.
- run_tests(code: str, test_list: list[str]) -> str: Run Python code, then each assertion of test_list against it.
- MCP helpers: mcp_list_resources(), ...
Tools return a value and print nothing: use print() to see a result.
```

Ce manuel est collé au prompt système par `PromptManager.build_system_prompt()`
([`src/core/prompt.py:118`](../../src/core/prompt.py#L118)). **Pour le LLM,
`run_tests` est juste une fonction Python disponible dans son interpréteur.**
Toute l'architecture qui suit lui est invisible — c'est exactement le but.

---

## Acte I — L'aller (étapes 1 → 5 du schéma)

### Étape 0 bis : le LLM écrit la ligne

Il répond :

````text
Thought: Add the two numbers.
```python
solution = r'''
def add(a, b):
    return a + b
'''
result = run_tests(solution, ["assert add(2, 3) == 5"])
print(result)
```<end_code>
````

À ce stade c'est **du texte**, rien de plus. `AgentLoop.run` le reçoit en retour
de `self.llm.generate(...)`
([`src/core/loop.py:158`](../../src/core/loop.py#L158)), puis passe la main à
`_run_step` ([`loop.py:178`](../../src/core/loop.py#L178)).

`CodeExtractor.extract`
([`src/core/extraction.py:290`](../../src/core/extraction.py#L290)) découpe le
bloc ` ```python … ``` ` et en sort une chaîne de code pur. (S'il n'y a rien à
extraire, le tour est quand même consommé et le LLM reçoit une observation qui
lui dit comment corriger son format.)

Puis : `self.sandbox.execute(code, remaining_task_seconds=...)`
([`loop.py:250`](../../src/core/loop.py#L250)).

### ① Le code part en P2

`SandboxRunner.execute`
([`src/sandbox/core.py:552`](../../src/sandbox/core.py#L552)) envoie dans le
*Pipe* :

```json
{"cmd": "EXECUTE", "code": "solution = r'''…'''\nresult = run_tests(...)\nprint(result)"}
```

Sérialisé en **UTF-8 JSON, jamais en pickle** — un worker qui exécute du code
produit par un LLM ne doit pas pouvoir renvoyer un pickle au parent.

Puis le thread principal **se met en attente** sur `self._parent_conn.poll(...)`
([`core.py:656`](../../src/sandbox/core.py#L656)). Il est bloqué, et c'est voulu :
tout est synchrone de ce côté.

### Le worker exécute — et tombe sur un faux `run_tests`

Dans P2, `_worker_entrypoint`
([`core.py:188`](../../src/sandbox/core.py#L188)) reçoit le message, et appelle
`_execute_code_in_worker` qui fait un `exec(compiled_code, worker_globals)`.

Or `worker_globals` a été construit par `_build_worker_globals`
([`core.py:104`](../../src/sandbox/core.py#L104)) à partir d'une **simple liste de
noms** (`tool_names`) — pas des fonctions elles-mêmes, qui ne seraient de toute
façon pas transportables entre processus. Pour chaque nom, il installe un
**proxy** fabriqué par `_make_tool_proxy`
([`core.py:69`](../../src/sandbox/core.py#L69)).

C'est le « faux relais » du schéma. Son corps tient en quelques lignes :

```python
conn.send_bytes(json.dumps({"cmd": "TOOL_CALL", "name": "run_tests",
                            "args": [...], "kwargs": {...}}).encode())
response = _recv_json(conn, max_bytes=None)
```

**Le worker ne contient pas l'outil.** Il emballe les arguments, les jette dans
le tuyau, et se bloque sur `recv_bytes()`. Le `exec()` est gelé au milieu d'une
ligne, pile à l'endroit où le LLM a écrit `run_tests(...)`.

> Détail qui compte : si un argument n'est pas sérialisable en JSON, le proxy
> lève un `TypeError` explicite **avant** d'envoyer quoi que ce soit.

### ② Retour du TOOL_CALL vers P1

Le thread principal, réveillé par `poll()`, lit le message. Il voit
`cmd == "TOOL_CALL"` ([`core.py:680`](../../src/sandbox/core.py#L680)) et appelle
`_handle_tool_call` ([`core.py:495`](../../src/sandbox/core.py#L495)), qui vérifie
que le nom est connu et que `args`/`kwargs` sont bien typés, puis exécute :

```python
result_val = self.tools_namespace[tool_name](*args, **kwargs)
```

**C'est le moment pivot de toute l'histoire.** Ici `tools_namespace["run_tests"]`
n'est pas non plus la vraie fonction : c'est `tool_function`, la fermeture créée
par `_make_tool_function`
([`src/mcp/bridge.py:125`](../../src/mcp/bridge.py#L125)). Elle fait deux choses :

1. elle recolle les arguments positionnels sur les noms du schéma MCP
   (`args[0] → code`, `args[1] → test_list`) — le LLM écrit du Python
   positionnel, MCP veut un dictionnaire nommé ;
2. elle appelle `client.call_tool("run_tests", arguments)`.

#### Le détail horaire à ne pas rater

Regarde [`core.py:660-664`](../../src/sandbox/core.py#L660-L664) : seule
l'**attente sur le worker** est débitée de `execution_time_remaining`. Le temps
passé dans `_handle_tool_call` n'est pas compté contre le timeout de la sandbox.
C'est logique : l'action d'un outil se passe **hors** de la sandbox, elle ne doit
pas être facturée au code du LLM. En revanche la `task_deadline` (un instant
absolu, pas un compteur) continue de courir, et c'est elle qui garantit que rien
ne dépasse jamais les 120 s du benchmark.

### ③ Le pont thread-safe : du synchrone vers l'asynchrone

`MCPClient.call_tool` descend dans `_call`
([`src/mcp/client.py:160`](../../src/mcp/client.py#L160)) :

```python
future = asyncio.run_coroutine_threadsafe(request(self._client), self._loop)
return future.result(timeout=self.timeout_seconds)
```

Deux lignes, deux mondes :

- `run_coroutine_threadsafe` **dépose** la coroutine dans l'event loop du thread
  `mcp-client` — c'est la seule façon correcte de pousser du travail dans une
  boucle asyncio depuis un autre thread ;
- `future.result(timeout=…)` **bloque le thread principal** jusqu'à la réponse.
  Pas d'attente infinie : `MCP_REQUEST_TIMEOUT_SECONDS = 20.0`
  ([`agent_mbpp.py:50`](../../agent_mbpp.py#L50)), choisi parce qu'un `run_tests`
  fait au pire un run de code et un test de 10 s chacun.

Les deux threads partagent la RAM, donc le `Future` suffit — pas besoin de
sérialiser. C'est le « Pont Future » du schéma.

### ④ ⑤ JSON-RPC sur stdin

Le thread `mcp-client`, réveillé, laisse `fastmcp.Client` écrire une requête
JSON-RPC sur le **stdin** du processus P3 :

```json
{"jsonrpc":"2.0","id":7,"method":"tools/call",
 "params":{"name":"run_tests","arguments":{"code":"…","test_list":["assert add(2, 3) == 5"]}}}
```

Le transport est un `StdioTransport` avec `keep_alive=False`
([`client.py:88-94`](../../src/mcp/client.py#L88-L94)) : le sous-processus serveur
meurt avec la connexion, pas de zombie.

---

## Acte II — Le cœur : la vraie fonction (P3 → P4)

Dans P3, `FastMCP` route la requête vers la fonction décorée `@mcp.tool`
([`mcp_tools_mbpp.py:25`](../../mcp_tools_mbpp.py#L25)), qui délègue à
`src.tools.mbpp_tools.run_tests`
([`src/tools/mbpp_tools.py:67`](../../src/tools/mbpp_tools.py#L67)).

**On est arrivés. C'est l'étoile ★ du schéma.** Et ici se produit la chose la
plus élégante du design : le serveur MCP **réutilise exactement la même classe
`SandboxRunner`** pour isoler ce qu'il doit exécuter.

```python
with SandboxRunner(config) as sandbox:
    res = sandbox.execute(code)          # le code candidat
    ...
    for test in test_list:
        res = sandbox.execute(test)      # chaque assert, un par un
```

C'est le `SandboxRunner #2` du schéma, et il **spawn le processus P4**. Trois
nuances importantes :

- **Même worker pour tout.** Le worker est persistant : son namespace survit d'un
  `execute()` au suivant, donc les `assert` voient bien la fonction `add` définie
  par le code candidat. Si un `execute()` tombe en timeout, le worker est tué et
  respawné — et il *oublie* `add` ; d'où le `break` sur `TIMEOUT`
  ([`mbpp_tools.py:105`](../../src/tools/mbpp_tools.py#L105)) : continuer n'aurait
  plus de sens.
- **Pas de proxy ici.** Ce `SandboxRunner` est construit sans `tools_namespace`
  ni `mcp_spec` : `tool_names` est vide, donc le worker P4 n'a que `final_answer`
  dans ses globals. Il ne peut rien rappeler. Branche terminale de l'arbre.
- **Un échec est raconté, pas seulement constaté.** Sur un `AssertionError`,
  `_failure_detail` ([`mbpp_tools.py:58`](../../src/tools/mbpp_tools.py#L58))
  ré-analyse l'assertion avec `ast`, en extrait le membre gauche (`add(2, 3)`),
  et relance `print(repr(add(2, 3)))` dans le même worker pour dire au LLM **la
  valeur réellement obtenue**. « FAIL: assert add(2,3)==5 -> got 6 » est
  actionnable ; « AssertionError » ne l'est pas.

Le résultat est une chaîne JSON, plafonnée à 2000 caractères pour protéger le
budget de 6000 tokens du benchmark :

```json
{"success": true, "output": "1/1 tests passed.\nPASS: assert add(2, 3) == 5"}
```

Et `run_tests` **ne lève jamais** : tout est attrapé et converti en
`{"success": false, …}`.

---

## Acte III — Le retour (étapes 6 → 10)

Le chemin se rembobine, et chaque étage **ajoute une couche de sécurité ou de
traduction** :

**⑥ P4 → P3.** Le worker renvoie
`{"cmd": "EXECUTION_RESULT", "status": "OK", "data": {…}}`.
`SandboxRunner.execute` ([`core.py:694`](../../src/sandbox/core.py#L694)) le
reconstruit en `ExecutionResult` typé, en tronquant la sortie au-delà de 4000
caractères.

**⑦ P3 → thread `mcp-client`.** Réponse JSON-RPC sur **stdout**. (D'où
l'avertissement en tête de `mcp_tools_mbpp.py` : en mode stdio, stdout *est* le
protocole. Jamais de `print()` — les logs vont sur stderr.)

**⑧ Le pont, à l'envers.** La coroutine se termine, l'event loop **résout le
`Future`**, et `future.result()` rend la main au thread principal.
`_to_json_value` ([`bridge.py:110`](../../src/mcp/bridge.py#L110)) convertit le
`CallToolResult` : si `is_error` est vrai, il lève un `RuntimeError` portant le
message du serveur — l'erreur distante redevient une exception Python locale.

**⑨ P1 → P2.** `_handle_tool_call` emballe `{"status": "OK", "result": "…"}` et
le renvoie dans le pipe. Si la valeur n'est pas sérialisable, il renvoie quand
même un `{"status": "ERROR", …}` lisible plutôt que de casser le tuyau.

**⑩ Le réveil.** Dans P2, le `recv_bytes()` du proxy rend enfin la main. Il voit
`status == "OK"` et fait `return response["result"]`.

**Et là, le `exec()` reprend exactement où il s'était arrêté.** La variable
`result` reçoit sa valeur, la ligne suivante — `print(result)` — s'exécute, la
sortie part dans le `StringIO` capturé par `contextlib.redirect_stdout`. Le
worker renvoie son `EXECUTION_RESULT` final, et cette fois le thread principal
sort de sa boucle `while True`.

---

## Épilogue — L'observation

`_run_step` reçoit l'`ExecutionResult` et appelle
`PromptManager.format_observation`
([`src/core/prompt.py:128`](../../src/core/prompt.py#L128)), qui fait deux
nettoyages :

- `keep_sandbox_frames` supprime les frames de traceback appartenant au worker —
  le LLM ne les a jamais vues et ne peut rien en faire, mais elles coûteraient
  des tokens **à chaque tour** ;
- `shorten_long_observation` garde la tête et la queue d'un texte trop long.

Puis la boucle ([`loop.py:188-191`](../../src/core/loop.py#L188-L191)) :

```python
messages = messages[:2] + messages[2:][-2:]      # fenêtre glissante
messages.append({"role": "assistant", "content": response.text})
messages.append({"role": "user", "content": step.sandbox_output})
```

On garde le système + la tâche, puis seulement les deux derniers messages : c'est
ce qui tient dans les 6000 tokens d'entrée. Et le LLM lit :

```text
Observation:
{"success": true, "output": "1/1 tests passed.\nPASS: assert add(2, 3) == 5"}
```

La boucle recommence. Au tour suivant, voyant `"success": true`, il appellera
`final_answer(solution)` — qui lève un `FinalAnswerSignal` attrapé par
`_execute_code_in_worker` ([`core.py:145`](../../src/sandbox/core.py#L145)),
remonte comme `is_final_answer=True`, et termine la boucle.

---

## Ce qu'il faut retenir

Trois idées structurent tout le trajet :

1. **Chaque frontière de processus impose une sérialisation JSON.** Deux fois
   ici : pipe P1↔P2, et JSON-RPC P1↔P3. Jamais de pickle, parce que du code écrit
   par un LLM circule à travers ces tuyaux.

2. **Le proxy est le mécanisme central.** Le worker reçoit des *noms*, pas des
   fonctions. Chaque nom devient un stub qui envoie et attend. C'est ce qui
   permet au LLM d'écrire `run_tests(...)` comme si c'était local, alors que
   l'appel traverse deux processus et deux threads — tout en gardant l'exécution
   de l'outil **hors** du processus où tourne son code.

3. **Récursion, pas duplication.** `SandboxRunner` apparaît deux fois dans le
   trajet, pour deux besoins différents (isoler le code du LLM ; isoler le code
   testé). Même classe, même protocole, même garanties de timeout et de teardown.
   Le serveur MCP n'a pas eu besoin de réinventer son isolation : il a instancié
   celle qui existait.
