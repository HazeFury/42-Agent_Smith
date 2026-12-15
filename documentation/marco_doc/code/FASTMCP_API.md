# Antisèche FastMCP (version installée : 4.1.8)

Vérifiée sur `fastmcp==4.1.8` / `mcp==2.3.0` (`Requires-Python: >=3.10`), par
`inspect.signature` et lecture des sources de `.venv`, puis testée avec un petit
serveur/client stdio et HTTP jetable.

Tous les chemins sont relatifs à `.venv/lib/python3.10/site-packages/`.

> ⚠️ SDK `mcp` v2 : les champs des types MCP sont en **snake_case**
> (`input_schema`, `is_error`, `structured_content`, `mime_type`), pas en
> camelCase comme dans la spec JSON.

---

## 1. Serveur

### Créer le serveur
```python
from fastmcp import FastMCP

mcp = FastMCP("agent-smith", instructions="...")  # name, instructions positionnels
```
`FastMCP.__init__(self, name: str | None = None, instructions: str | None = None, *, version=..., tools=..., lifespan=..., mask_error_details=..., ...)`
— source : `fastmcp/server/server.py:324`

### Déclarer un tool
```python
@mcp.tool                    # sans parenthèses OK
def add(a: int, b: int) -> int:
    """Add two ints."""      # docstring -> description du tool
    return a + b

@mcp.tool(name="x", description="...", timeout=10.0)  # avec options
```
- Le `input_schema` JSON est généré à partir des annotations de type.
  Exemple obtenu : `{'type': 'object', 'additionalProperties': False,
  'properties': {'a': {'type': 'integer'}, 'b': {'type': 'integer'}},
  'required': ['a', 'b']}`.
- Options utiles : `name`, `description`, `tags`, `timeout: float | None`
  (timeout **côté serveur**), `run_in_thread: bool = True` (les fonctions
  sync sont exécutées dans un thread).
- Une exception levée dans le tool **ne fait pas planter le serveur** : elle
  revient au client sous la forme `is_error=True`, avec le texte
  `"Error calling tool 'boom': kaboom"`.

— source : `fastmcp/server/server.py:1891` (`FastMCP.tool`)

### Déclarer une resource
```python
@mcp.resource("data://config")              # resource statique
def config() -> str:
    return "cfg"

@mcp.resource("data://item/{item_id}")      # template : {param} -> argument
def item(item_id: str) -> str:
    return f"item {item_id}"
```
`FastMCP.resource(self, uri: str, *, name=None, description=None, mime_type=None, tags=None, ...)`
— l'URI est **obligatoire**, donc on écrit toujours `@mcp.resource("...")`
avec parenthèses. Une fonction qui renvoie `str` donne `mime_type='text/plain'`.
— source : `fastmcp/server/server.py:2012`

### Déclarer un prompt
```python
@mcp.prompt
def review(code: str) -> str:
    return f"Review: {code}"   # -> un PromptMessage(role='user', TextContent)
```
`FastMCP.prompt(self, name_or_fn=None, *, name=None, title=None, description=None, tags=None, ...)`
— source : `fastmcp/server/server.py:2172`

### Lancer le serveur
```python
mcp.run()                       # stdio (défaut : settings.transport = "stdio")
mcp.run("http")                 # streamable HTTP
mcp.run("http", host="127.0.0.1", port=8000, path="/mcp")
await mcp.run_async("stdio")    # version async
```
- `run(self, transport: Literal["stdio","http","sse","streamable-http"] | None = None, show_banner: bool | None = None, **transport_kwargs) -> None`
  est synchrone (`anyio.run`) et délègue à `run_async` → `run_stdio_async` ou
  `run_http_async`. `"http"` et `"streamable-http"` sont deux noms pour le
  même transport. — source : `fastmcp/server/mixins/transport.py:73`, `:107`
- `run_stdio_async(self, show_banner=True, log_level=None, stateless=False)`
  — source : `fastmcp/server/mixins/transport.py:214`
- `run_http_async(self, show_banner=True, transport="http", host=None, port=None, log_level=None, path=None, ..., stateless_http=None, ...)`
  — source : `fastmcp/server/mixins/transport.py:253`
- **Valeurs par défaut HTTP** (`fastmcp/settings.py:196-203`) :
  `host = "127.0.0.1"`, `port = 8000`, `streamable_http_path = "/mcp"`.
  L'URL par défaut est donc **`http://127.0.0.1:8000/mcp`** (vérifié :
  uvicorn logge `POST /mcp HTTP/1.1 200`).
  On peut aussi les changer par variable d'env (`FASTMCP_HOST`,
  `FASTMCP_PORT`, …, via pydantic-settings).
- Le banner part sur **stderr** et se coupe avec `show_banner=False`. En mode
  stdio, **stdout est le canal du protocole JSON-RPC** : aucun `print()` côté
  serveur, les logs vont sur stderr. En HTTP, les access logs uvicorn vont
  sur stdout.

---

## 2. Client

Le client s'utilise **toujours** dans `async with` : sinon on obtient
`RuntimeError` (client non connecté).
```python
async with Client(transport) as client:
    ...
```
`Client.__init__(self, transport, name=None, ..., timeout: timedelta | float | int | None = None, init_timeout=None, ...)`
— `timeout` est le timeout par défaut de **chaque requête** (0 = désactivé).
— source : `fastmcp/client/client.py:422`

`transport` accepte aussi une `str` / un `Path` / une instance `FastMCP`, et
le type de transport est alors deviné (`fastmcp/client/transports/inference.py`).
On peut ainsi passer une instance `FastMCP` en mémoire, pratique pour les tests.

### Client stdio (commande + arguments)
```python
from fastmcp.client.transports import StdioTransport

transport = StdioTransport(
    command="uv",
    args=["run", "python", "-m", "src.mcp_server"],
    env={"FOO": "bar"},      # optionnel
    cwd="/chemin/projet",    # optionnel
)
```
`StdioTransport.__init__(self, command: str, args: list[str], env: dict[str, str] | None = None, cwd: str | None = None, keep_alive: bool | None = None, log_file: Path | TextIO | None = None)`
- `args` est **obligatoire** (pas de valeur par défaut) : passer `[]` si besoin.
- **Piège `env`** : le sous-processus n'hérite **pas** de tout `os.environ`.
  Il reçoit `get_default_environment() | env`, et sous Linux
  `get_default_environment()` ne contient que `HOME, LOGNAME, PATH, SHELL,
  TERM, USER`. Si le serveur a besoin d'une clé d'API ou de `VIRTUAL_ENV`, il
  faut la passer explicitement dans `env`.
  — source : `mcp/client/stdio.py:41-58`, `:76`, `:129`
- `keep_alive` vaut `True` par défaut : le sous-processus survit à la sortie
  du `async with`, pour être réutilisé. Avec `False`, il est tué à chaque
  déconnexion.
- `log_file` reçoit le **stderr** du serveur (par défaut `sys.stderr`).

— source : `fastmcp/client/transports/stdio.py:33`

### Client HTTP (URL)
```python
from fastmcp.client.transports import StreamableHttpTransport

transport = StreamableHttpTransport("http://127.0.0.1:8000/mcp")
```
`StreamableHttpTransport.__init__(self, url: str | AnyUrl, headers: dict[str, str] | None = None, auth=None, httpx_client_factory=None, verify=None, *, max_sse_event_size: int | None = 1048576)`
— source : `fastmcp/client/transports/http.py:35`

---

## 3. Méthodes du Client (toutes `async`)

| Méthode | Signature exacte | Retour | Source |
|---|---|---|---|
| `list_tools` | `(max_pages: int = 250, *, cache_mode: CacheMode = 'use')` | `list[mcp_types.Tool]` | `fastmcp/client/mixins/tools.py:89` |
| `call_tool` | `(name: str, arguments: dict[str, Any] \| None = None, *, version: str \| None = None, timeout: timedelta \| float \| int \| None = None, progress_handler=None, raise_on_error: bool = True, meta: dict[str, Any] \| None = None)` | `fastmcp.client.client.CallToolResult` | `fastmcp/client/mixins/tools.py:282` |
| `call_tool_mcp` | `(name: str, arguments: dict[str, Any], progress_handler=None, timeout=None, meta=None)` | `mcp_types.CallToolResult` (brut, **ne lève jamais** sur `is_error`) | `fastmcp/client/mixins/tools.py:145` |
| `list_resources` | `(max_pages: int = 250)` | `list[mcp_types.Resource]` | `fastmcp/client/mixins/resources.py:73` |
| `list_resource_templates` | `(max_pages: int = 250)` | `list[mcp_types.ResourceTemplate]` | `fastmcp/client/mixins/resources.py` |
| `read_resource` | `(uri: AnyUrl \| str, *, version: str \| None = None, meta=None)` | `list[TextResourceContents \| BlobResourceContents]` | `fastmcp/client/mixins/resources.py:278` |
| `list_prompts` | `(max_pages: int = 250)` | `list[mcp_types.Prompt]` | `fastmcp/client/mixins/prompts.py:72` |
| `get_prompt` | `(name: str, arguments: dict[str, Any] \| None = None, *, version: str \| None = None, meta=None)` | `mcp_types.GetPromptResult` | `fastmcp/client/mixins/prompts.py:186` |

### `call_tool` : timeout et erreurs (vérifiés à l'exécution)
- **`timeout`** : oui, il existe par appel. Il est en secondes ou en
  `timedelta`, et `0` signifie désactivé. S'il vaut `None`, c'est le
  `timeout` du `Client` qui s'applique (`fastmcp/client/client.py:1490`).
  Quand il expire, `call_tool` lève
  **`mcp.shared.exceptions.MCPError`** (`code=-32001`,
  `"Request 'tools/call' timed out"`), et non `TimeoutError`. L'alias
  `fastmcp.exceptions.McpError` désigne la même classe.
- **`raise_on_error=True`** (défaut) : si `is_error` vaut true, on obtient
  **`fastmcp.exceptions.ToolError`** avec le texte du premier `TextContent`.
  C'est aussi le cas pour un **tool inconnu** (`ToolError: Unknown tool: 'nope'`).
- **`raise_on_error=False`** : pas d'exception, le résultat revient avec
  `is_error=True`.
- Si le client n'est pas connecté : `RuntimeError`.

— source : `fastmcp/client/mixins/tools.py:282-340` (`call_tool`) et
`_parse_call_tool_result` juste en dessous

### Champs utiles des types MCP (`mcp/types/__init__.py`)
- `Tool` : `name, title, description, input_schema, output_schema, annotations, meta, ...`
- `Resource` : `name, title, uri, description, mime_type, size, ...`
  Les **templates** (`data://item/{id}`) n'apparaissent **pas** dans
  `list_resources()`, seulement dans `list_resource_templates()`.
- `TextResourceContents` : `uri, mime_type, text` / `BlobResourceContents` : `uri, mime_type, blob` (base64)
- `Prompt` : `name, title, description, arguments: list[PromptArgument(name, description, required)]`
- `GetPromptResult` : `description, messages: list[PromptMessage(role, content)]`

---

## 4. L'objet renvoyé par `call_tool`

C'est un dataclass FastMCP, **différent** de `mcp_types.CallToolResult` :
```python
class CallToolResult:
    content: list[mcp_types.ContentBlock]
    structured_content: dict[str, Any] | None
    meta: dict[str, Any] | None
    data: Any = None
    is_error: bool = False
```
— source : `fastmcp/client/client.py:260`

| Champ | Contenu |
|---|---|
| `content` | Liste de blocs MCP non structurés (`TextContent \| ImageContent \| AudioContent \| ResourceLink \| EmbeddedResource`). En général `[TextContent(type='text', text='5')]`. En cas d'erreur, il contient le message (`"Error calling tool 'boom': kaboom"`). C'est ce qu'on renvoie au LLM sous forme de texte. |
| `structured_content` | Le JSON structuré envoyé par le serveur, ou `None`. Pour un retour scalaire, FastMCP l'enveloppe : `{'result': 5}`. Il vaut `None` en cas d'erreur. |
| `data` | La valeur Python **désérialisée et déballée** depuis `structured_content` à l'aide de l'`output_schema` (`5`, `'hi'`, un dict, un dataclass…). Il vaut `None` s'il n'y a pas de sortie structurée ou en cas d'erreur. |
| `is_error` | `True` si le tool a échoué côté serveur. On ne le voit à `True` qu'avec `raise_on_error=False`, sinon c'est un `ToolError` qui est levé. |
| `meta` | Métadonnées du protocole, par ex. `{'fastmcp': {'wrap_result': True}, 'io.modelcontextprotocol/serverInfo': {'name': 'demo', 'version': '4.1.8'}}`. |

Exemples réels (sortie de `print(result)`) :
```text
add  -> CallToolResult(content=[TextContent(type='text', text='5', ...)],
        structured_content={'result': 5}, meta={...}, data=5, is_error=False)
boom -> CallToolResult(content=[TextContent(type='text',
        text="Error calling tool 'boom': kaboom", ...)],
        structured_content=None, meta={...}, data=None, is_error=True)
```

Pour le texte d'un résultat, il faut tester `isinstance(block, mcp_types.TextContent)`
avant de lire `block.text`, car les autres types de bloc n'ont pas `.text`.
