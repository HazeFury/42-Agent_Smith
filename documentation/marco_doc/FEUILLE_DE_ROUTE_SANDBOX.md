# Feuille de route : sécurisation de la sandbox (`SandboxRunner`)

> Rédigée le 2026-12-23 pour Marco, sur la branche `mcp`.
> **Sources :** sujet v1.1 (`documentation/agent-smith.subject.pdf`),
> `src/sandbox/core.py`, `src/sandbox/cli.py`, `SANDBOX_REVIEW.md` et la
> feuille de route SWE-bench de Steph
> (`documentation/steph_doc/FEUILLE_DE_ROUTE_SWEBENCH.md`).
> **Mesures :** tous les constats chiffrés de ce document ont été reproduits
> le 2026-12-23 avec de petits scripts lancés contre la sandbox actuelle.

---

## Comment utiliser ce document

Chaque micro-étape suit le même plan :

| Rubrique | Contenu |
|---|---|
| **Problème** | ce qu'on cherche à résoudre, et pourquoi ça se pose |
| **Alternatives** | les options envisagées, avantages et inconvénients |
| **Choix** | la décision, et l'argument décisif |
| **Vérification** | la commande qui prouve que ça marche |

- Les étapes ⬜ restent à faire. Tu les cocheras ✅ au fur et à mesure.
- L'ordre compte : une étape s'appuie souvent sur les précédentes.
- **Une étape = un diff relu = une vérification verte = un commit.**
- Les étapes marquées **🤝 Steph** touchent un fichier ou un comportement
  que Steph utilise : à valider avec elle avant de commiter.
- La phase **Bonus** est facultative : elle durcit, elle n'est pas exigée.

---

## 1. Ce que le sujet exige, mot pour mot

| Exigence | Où |
|---|---|
| « All execution must happen in a sandboxed environment. » | IV.1 |
| Sandbox **configurable** (imports, accès fichiers) par Pydantic + JSON | IV.2, V.2 |
| **Imports** : seulement les modules de `authorized_imports` ; `x.*` autorise les sous-modules | V.2.3 |
| **Fichiers** : accès limité à `allowed_directories`, chemins vus *depuis la sandbox* ; tout le reste refusé | V.2.3 |
| **Réseau** : aucune connexion sortante ni entrante | V.2.3 |
| **Timeout** : tuer le code qui dépasse (code sandboxé seulement, pas les outils MCP) | V.2.3, encadré p. 16 |
| **Mémoire** : tuer le code qui dépasse la RAM autorisée | V.2.3 |
| **Builtins restreints** : retirer ou remplacer les builtins dangereux | V.2.3 |
| Uniquement la bibliothèque standard (pas de RestrictedPython) | encadré p. 16 |
| `KeyboardInterrupt` et `SystemExit` ne doivent pas être avalées : elles doivent atteindre la boucle | V.2.2 |
| Retour explicite au LLM : timeout **avec sortie partielle**, sortie tronquée… | V.1 (encadré) |
| Le REPL `uv run sandbox` applique **les mêmes** restrictions | V.2.1 |
| SWE-bench : « Regardless of choice, sandbox security constraints must be enforced » | V.4 |
| `exam_sandbox.sh` doit passer à 100 % : import, builtin, network, path, timeout, memory, MCP protocol | VI, tableau VI.1 |
| Interdit : « Bypass the sandbox security constraints » (sinon note 0) | VI.4.1 |

**Ce qu'on ne sait pas :** le contenu exact de `exam_sandbox.sh`. Nous
n'avons que les 7 catégories du tableau VI.1. Le plus prudent est de
supposer qu'il passe par le CLI (`uv run sandbox <config.json>`) avec la
configuration du sujet, et qu'il tente les attaques classiques de chaque
catégorie.

---

## 2. État mesuré le 2026-12-23

Sandbox lancée avec `sandbox_template.json` (la configuration du sujet),
`max_memory_mb=64`, timeout 5 s.

| Attaque | Résultat aujourd'hui |
|---|---|
| `import os; os.getpid()` | ❌ autorisée |
| `import socket` puis `connect(('1.1.1.1', 53))` | ❌ **connectée** |
| `open('/etc/passwd')` | ❌ lu |
| `open(f'/proc/{os.getppid()}/environ')` (environnement du parent, donc les clés d'API) | ❌ lu (4 106 octets) |
| `/proc/self/environ` contient encore une variable du parent **après** `os.environ.clear()` | ❌ oui |
| `eval('1+1')` | ❌ autorisé |
| `__import__('subprocess').run(['id'])` | ❌ exécuté |
| `().__class__.__base__.__subclasses__()` | ❌ accessible |
| 300 Mo alloués avec `max_memory_mb=64` | ❌ alloués (`max_memory_mb` est ignoré) |
| `raise SystemExit(3)` | ❌ transformée en résultat d'erreur |
| `while True: pass` | ✅ tué au timeout, le runner repart |
| **Agent tué par `kill -9` pendant un `while True`** | ❌ **le worker survit, orphelin, à 100 % de CPU** |
| `print('x' * 3_000_000)` | ❌ « bad message length », le worker est redémarré, **les variables sont perdues** |
| Répertoire courant du worker | la racine du dépôt (là où serait un `.env`) |

D'autres mesures utiles pour les choix :

- **Mémoire du worker au repos :** 44 Mo virtuels (`VmSize`), 30 Mo
  résidents, **un seul thread**.
- **Code réellement écrit par les LLM** (686 étapes SWE-bench dans
  `benchmark_artifacts/`, analysées avec `ast` ; 40 ne se parsent pas et
  ne sont pas comptées) : **3 imports**, tous de la bibliothèque à
  corriger (`xarray`, `sympy`, `sympy.physics.vector`), et aucun appel à
  `open`, `eval`, `exec`, `compile`, `getattr`, `globals` ou `vars`. Les
  autres imports et les dunders trouvés sont dans des chaînes passées à
  `edit_file` : une analyse par l'AST ne les verra pas, contrairement à
  une recherche de texte.
- **MBPP :** depuis l'étape MCP, le prompt n'utilise plus `exec(solution)`.
  Le code est testé par l'outil `run_tests`, qui crée **sa propre**
  `SandboxRunner` dans le serveur MCP (`src/tools/mbpp_tools.py`).
- **Tests existants :** un seul code testé importe un module hors liste
  (`import time` dans `tests/test_mbpp_tools.py:81`).
- **Noyau de cette machine :** les namespaces utilisateur sont actifs
  (`unshare -rn` coupe bien le réseau) et Landlock figure dans
  `/sys/kernel/security/lsm`. Rien ne garantit que ce sera le cas à
  l'examen.

---

## 3. Ce qu'il ne faut pas casser (travail de Steph)

Steph a fini l'agent SWE-bench sur l'architecture ① : sandbox **et**
serveur MCP sur l'hôte, outils qui atteignent le conteneur par
`docker exec`. Ce qui en dépend dans la sandbox :

| Élément | Qui s'en sert | Règle |
|---|---|---|
| Signature `SandboxRunner(config, tools_namespace, mcp_spec, mcp_request_timeout_seconds, max_output_chars)` | `agent_swebench.py` | ne rien renommer ni retirer ; `agent_swebench.py` plante au démarrage si `max_output_chars` disparaît (sa note 5.6) |
| `SandboxConfig()` sans argument | `agent_mbpp.py`, `agent_swebench.py`, `mbpp_tools.py` | changer ses valeurs par défaut change leur sandbox (étape 0.2 🤝) |
| `sandbox.manual` | `PromptManager(sandbox.manual, …)` dans les deux agents | garder la propriété ; ce qu'on y ajoute coûte des tokens à MBPP (6 000 max) |
| `execute(code, remaining_task_seconds)` et `MCPClient.task_deadline` | `AgentLoop` | ne pas changer la signature |
| Champs de `ExecutionResult` | `AgentLoop`, `reminders.py` | ajouter si besoin, ne rien retirer |
| Troncature : 4 000 caractères (MBPP), 200 000 (SWE), le milieu étant ensuite coupé par `PromptManager` | les deux agents | toute modification (étape 9.2) est 🤝 |
| Les branches `except KeyboardInterrupt` des `main()` | les deux agents | elles anticipent déjà l'étape 8 ; un `SystemExit` simple n'y est pas traité (étape 8.3 🤝) |
| Les outils MCP | serveur `mcp_tools_swebench.py` | **hors sandbox, par conception** : « MCP tool actions happen outside the sandbox » (p. 16). Aucun verrou de ce document ne s'applique à eux. |

**Bonne nouvelle :** le code SWE-bench que les LLM écrivent dans la sandbox
n'appelle presque que des outils (3 imports sur 686 étapes, voir
section 2). Les verrous ne devraient presque rien changer pour
elle. La phase 11 le vérifie sur une vraie tâche.

---

## 4. Les décisions transverses

### 4.1 Défense en profondeur, en trois couches

Aucun mécanisme Python n'est un vrai mur à lui seul. La documentation de
Python le dit elle-même pour les *audit hooks*, et les builtins restreints
se contournent par introspection. Le **vrai** mur est le processus séparé
(déjà en place), qu'on peut tuer. Chaque couche ferme ce que la précédente
laisse passer :

| Couche | Où | Quand | Ce qu'elle arrête |
|---|---|---|---|
| **1. Statique** (AST) | parent, dans `execute()` | avant d'envoyer le code | imports interdits, attributs d'évasion (`__subclasses__`, `__globals__`…) ; refus **sans effet de bord** |
| **2. Langage** (builtins, `__import__`, `open`, `getattr`, modules filtrés) | worker | pendant l'exécution | les mêmes choses quand elles sont construites dynamiquement (`getattr(x, '__' + 'globals__')`) |
| **3. Interpréteur et OS** (audit hook, `setrlimit`, `prctl`) | worker | au démarrage, irréversible | fichiers et réseau même via un module autorisé par la config, mémoire, processus orphelin |

### 4.2 Où va le code

| Fichier | Contenu | Pourquoi là |
|---|---|---|
| `src/sandbox/static_check.py` (nouveau) | une fonction pure `check_code(code, config) -> str \| None` | testable sans lancer de processus ; tourne dans le parent |
| `src/sandbox/guards.py` (nouveau) | ce qui s'installe dans le worker : builtins, import filtré, `open` filtré, audit hook, limites | `core.py` fait déjà 800 lignes ; le worker appelle **une** fonction de ce module |
| `src/sandbox/core.py` | appelle `check_code` dans `execute()` et `harden_worker(config)` dans `_worker_entrypoint` | l'orchestration reste où elle est |
| `src/models/models_public.py` | valeurs par défaut du sujet, `is_path_authorized()` | à côté de `is_import_authorized()`, qui existe déjà |
| `tests/test_sandbox_security.py` (nouveau) | une attaque par test, rangées par catégorie de `exam_sandbox.sh` | la preuve, verrou par verrou |

### 4.3 Règle des messages d'erreur

Chaque refus lève une exception **standard** (`ImportError`,
`PermissionError`, `MemoryError`…) dont le message dit **ce qui est
bloqué** et **ce qui est permis**. Par exemple :

```
ImportError: import of 'os' is blocked by the sandbox.
Authorized imports: math, math.*, collections, …
```

Le sujet exige que le LLM ne soit « jamais laissé à deviner » (V.1) ; un
`NameError: name 'eval' is not defined` le pousse à réessayer, un message
explicite le fait changer d'approche.

---

## Phase 0 — Préparer le terrain

### ✅ 0.1 — Le banc d'attaques, écrit en premier

**Problème.** Sans liste d'attaques écrite d'avance, on ne sait jamais si
un verrou est « fini », et un verrou ajouté plus tard peut en casser un
autre sans qu'on le voie.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Écrire les tests à chaque étape | simple | on oublie les attaques transverses ; pas de vue d'ensemble |
| Script de sonde manuel (comme pour la section 2) | rapide | rien n'empêche une régression |
| **Toutes les attaques tout de suite, marquées `xfail(strict=True)`** | la liste sert de cahier des charges ; `strict` fait **échouer** un test qui se met à passer sans qu'on retire la marque | un peu plus long au départ |

**Choix.** Le fichier complet en `xfail(strict=True)`, organisé en classes
qui suivent les 7 catégories du tableau VI.1 (`TestImportBlock`,
`TestBuiltinBlock`, `TestNetworkBlock`, `TestPathRestrict`,
`TestTimeout`, `TestMemoryLimit`, plus `TestEscapes` et
`TestControlFlow`). Chaque étape retire la marque de ses tests.
Argument décisif : c'est la seule option où l'avancement se lit dans la
sortie de pytest.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -v   # tout en XFAIL, aucun FAIL
uv run pytest -q                                   # le reste toujours vert
```

### ✅ 0.2 — Une configuration par défaut conforme au sujet 🤝 Steph

**Problème.** Dans `models_public.py`, `SandboxConfig()` a deux listes
**vides** par défaut, alors que le sujet (p. 16) donne la classe avec
l'allowlist et `["/testbed", "/tmp/agent"]`. Les trois appels
`SandboxConfig()` (deux agents et `mbpp_tools.py`) n'autoriseraient alors
**aucun** import dès l'étape 1.1. Les `test_imports` de MBPP (souvent
`import math`) échoueraient dans `run_tests`.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| **Valeurs par défaut du sujet dans `SandboxConfig`** | « à la lettre » : c'est la classe imprimée dans le sujet ; aucun appelant à modifier | change le comportement de `SandboxConfig()` partout (voulu) |
| Garder les listes vides, chaque agent charge `sandbox_template.json` | config explicite | trois fichiers à modifier, dont `agent_swebench.py` (Steph) ; chemin du fichier à résoudre |
| Listes codées en dur dans chaque agent | rien | duplication, le JSON et le code divergent |

**Choix.** Les valeurs du sujet dans le modèle, et `sandbox_template.json`
identique. Argument décisif : c'est le texte du sujet, et c'est la seule
option qui ne touche ni à `agent_swebench.py` ni à `agent_mbpp.py`.
**À dire à Steph :** sa sandbox recevra la configuration du sujet, au lieu
d'une configuration vide (et non appliquée).

**Vérification.**
```bash
uv run python -c "
import json
from src.models.models_public import SandboxConfig
assert SandboxConfig() == SandboxConfig.model_validate(json.load(open('sandbox_template.json')))
print('OK')"
uv run pytest -q
```
Ajouter ce contrôle comme test dans `tests/test_models.py`, pour que
les deux sources restent identiques.

### ✅ 0.3 — Le squelette : `static_check.py`, `guards.py`, et l'ordre d'installation

**Problème.** Les verrous s'installent dans le worker, et **l'ordre
compte**. Une fois l'audit hook posé, le worker ne peut plus ouvrir de
fichier. Une fois la mémoire limitée, il ne peut plus charger de gros
module. Si on décide cet ordre étape par étape, on le casse.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Tout ajouter dans `_worker_entrypoint` | un seul fichier | `core.py` dépasse 1 000 lignes ; ordre noyé dans le reste |
| Les 4 modules prévus par `ARCHITECTURE_SPEC.md` (`security.py`, `builtins_guard.py`, `fs_guard.py`, `limits.py`) | un module par verrou | 4 fichiers qui doivent s'appeler dans un ordre précis : l'ordre n'est écrit nulle part |
| **2 modules selon *où* le code tourne** : `static_check.py` (parent) et `guards.py` (worker), avec **une** fonction `harden_worker(config)` | l'ordre est lisible dans une seule fonction ; chaque verrou reste une petite fonction testable | le découpage diffère du document d'architecture (à mettre à jour) |

**Choix.** Deux modules. `harden_worker(config)` est appelée une fois,
juste après `os.environ.clear()` et `os.setsid()`. Elle est d'abord vide,
puis remplie dans cet ordre, écrit dans sa docstring :

1. `prctl(PR_SET_PDEATHSIG)`, qui a besoin de `ctypes` (étape 7.1) ;
2. limites mémoire (étape 6.1) ;
3. audit hook, en dernier car irréversible (étapes 3.4, 4.3, 5.1).

Les builtins restreints ne font pas partie de cette fonction : ils sont
posés dans `_build_worker_globals` (étapes 1.1 et 2.1).
Argument décisif : à la soutenance, « dans quel ordre et pourquoi » se
répond en montrant une seule fonction.

**Vérification.**
```bash
uv run flake8 src/sandbox && uv run mypy --strict src/sandbox
uv run pytest -q          # rien ne change encore
```

---

## Phase 1 — Imports (`exam_sandbox` : *import block*)

### ✅ 1.1 — `__import__` filtré dans le namespace du worker

**Problème.** `import os` passe (mesuré). Un `import` du code exécuté
appelle `__builtins__['__import__']` **du namespace où il s'exécute**,
tandis que les modules autorisés importent leurs dépendances avec les
**vrais** builtins. C'est ce qui permet de filtrer le code du LLM sans
casser `random`, qui importe `os` en interne.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Analyse statique seule (AST) | refus avant exécution | contournable : `__import__('o' + 's')`, `importlib` |
| `sys.meta_path` (finder qui refuse) | attrape tous les imports | attrape **aussi** les imports internes des modules autorisés (`random` → `os`) : il faudrait les distinguer |
| **`__import__` remplacé dans les builtins du namespace** | ne voit que les imports du code du LLM ; une fonction | rien à signaler, à condition que le namespace soit bien le seul accès aux builtins (phase 3) |

**Choix.** Un `_safe_import(name, globals, locals, fromlist, level)` qui :
refuse `level > 0` (import relatif, sans sens ici) ; vérifie le nom
**complet** avec `config.is_import_authorized()` (qui gère déjà `x.*`) ;
lève `ImportError` avec le message de la règle 4.3. Le namespace reçoit
`"__builtins__": {**vars(builtins), "__import__": _safe_import}`. C'est
encore une copie complète : la phase 2 la réduira.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestImportBlock" -v
printf 'import os\nimport math\nprint(math.pi)\nimport collections.abc\nfrom os import path\n' \
  | uv run sandbox sandbox_template.json
# attendu : ImportError pour os et os.path, 3.14159…, rien pour collections.abc
```

### ✅ 1.2 — Filtrer ce qu'un module autorisé laisse voir

**Problème.** Un module autorisé donne accès à des modules interdits par
ses attributs : `import typing; typing.sys.modules['os']`, ou
`import random; random._os.system('id')`. Le filtre de 1.1 ne voit rien,
puisque aucun `import` n'est écrit.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Renvoyer le vrai module | simple | contournement en une ligne |
| Refuser les modules qui exposent un module interdit | sûr | `typing`, `random`, `datetime` deviennent inutilisables : contraire à la config du sujet |
| Interdire dans l'AST tout attribut qui commence par `_` | ferme `random._os` | ne ferme pas `typing.sys` (nom public) ; casse `self._x` |
| **Renvoyer une copie filtrée du module** (`types.ModuleType` neuf) : sans les noms privés, sans les sous-modules non autorisés (les autorisés étant filtrés à leur tour) | ferme les deux accès ; les fonctions copiées gardent leurs propres globals, donc continuent de marcher | une copie par import (mise en cache) ; écrire dans le module copié n'affecte pas l'original (aucun besoin ici) |

**Choix.** La copie filtrée, en cache par nom de module. Argument
décisif : c'est la seule option qui ferme `typing.sys` sans retirer
`typing`. **Limite connue :** les fonctions copiées ont un `__globals__`
qui contient le vrai `os`. C'est fermé par la phase 3.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "submodule or private_attribute" -v
printf 'import typing\nprint(typing.sys)\nimport random\nprint(random._os)\nprint(random.randint(1, 1))\n' \
  | uv run sandbox sandbox_template.json
# attendu : AttributeError, AttributeError, 1
```

### ✅ 1.3 — Cas limites de `is_import_authorized`

**Problème.** La règle `x.*` a des pièges : `collections.*` doit
autoriser `collections` **et** `collections.abc`, mais pas
`collectionsfoo`. `math.*` ne doit pas autoriser `mat`. Un nom vide ou
`.` ne doit rien autoriser.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Faire confiance à l'implémentation actuelle | déjà écrite | jamais testée sur ces cas |
| **Tests paramétrés sur la méthode, sans processus** | rapides, précis | aucun |

**Choix.** Tests paramétrés dans `tests/test_models.py`. On corrige la
méthode seulement si un cas échoue.

**Vérification.**
```bash
uv run pytest tests/test_models.py -k is_import_authorized -v
```

---

## Phase 2 — Builtins (`exam_sandbox` : *builtin block*)

### ✅ 2.1 — Une liste blanche de builtins

**Problème.** `eval`, `exec`, `compile`, `open`, `__import__`,
`breakpoint`, `input`, `globals`, `vars`… sont tous accessibles (mesuré :
`eval('1+1')` donne 2). Le sujet demande de « retirer ou remplacer les
builtins dangereux ».

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Liste noire : copier `builtins` et retirer ~15 noms | court | un builtin dangereux qu'on a oublié reste ; la liste dépend de la version de Python |
| **Liste blanche** : ~70 noms sûrs, nommés un par un (types, `len`, `range`, `print`, `sorted`, `isinstance`, exceptions, `__build_class__`…) | ce qui n'est pas listé n'existe pas ; chaque nom se justifie | liste plus longue à écrire ; il faut penser à `__build_class__` (sans lui, `class` ne marche plus) |

**Choix.** Liste blanche, constante `SAFE_BUILTINS` dans `guards.py`, plus
les remplaçants gardés : `__import__` (1.1), `open` (4.2), `getattr` et
compagnie (3.2). Argument décisif : en sécurité, l'oubli doit fermer, pas
ouvrir.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestBuiltinBlock" -v
printf 'eval("1")\nexec("x=1")\ncompile("1","","eval")\nclass A:\n    pass\n\nprint(A(), len([1]), sorted([2, 1]))\n' \
  | uv run sandbox sandbox_template.json
```

### ✅ 2.2 — Des remplaçants qui expliquent le refus

**Problème.** Un builtin absent provoque `NameError: name 'eval' is not
defined`. Le LLM peut croire à une faute de frappe et réessayer.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Absent (`NameError`) | zéro code | message trompeur pour le LLM |
| **Fonction de remplacement qui lève `PermissionError("eval() is disabled in the sandbox")`** | message clair (règle 4.3) | une petite fabrique de fonctions |

**Choix.** Des remplaçants pour les noms qu'un LLM tente vraiment :
`eval`, `exec`, `compile`, `input`, `breakpoint`, `globals`, `locals`,
`vars`, `help`, `exit`, `quit`. Les autres restent absents.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "disabled_message" -v
```

### ✅ 2.3 — Rien de légitime n'est cassé

**Problème.** Une liste blanche trop courte casse des solutions MBPP
normales : classes, `super().__init__()`, `__name__ == "__main__"`,
`type(x).__name__`, exceptions personnalisées, générateurs…

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Attendre qu'un run MBPP échoue | rien à écrire | on le découvre à l'examen |
| **Un test « code légitime » avec ces constructions, plus 5 tâches MBPP réelles** | régression détectée tout de suite | coûte des appels LLM (quota gratuit) |

**Choix.** Les deux : un test et un run court.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "legitimate" -v
uv run pytest -q
# puis 5 tâches MBPP avec agent_mbpp (comme d'habitude) : 4/5 au moins
```

---

## Phase 3 — Les évasions par introspection

Sans cette phase, les phases 1 et 2 se contournent en une ligne :
`().__class__.__base__.__subclasses__()` donne accès à toutes les classes
chargées, et `f.__globals__['__builtins__']` aux vrais builtins.

### ✅ 3.1 — Analyse AST : attributs et noms interdits

**Problème.** On veut refuser l'accès aux attributs qui permettent de
remonter aux objets internes, sans casser `__init__`, `__len__`,
`__name__` ou `self._x`, que le code normal utilise.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Interdire tout attribut qui commence par `_` | une règle | casse `self._cache`, `super().__init__()`, `__name__` |
| Interdire tous les dunders sauf une liste blanche | strict | longue liste ; casse des méthodes spéciales qu'on n'a pas prévues |
| **Liste noire des attributs d'évasion** (`__subclasses__`, `__bases__`, `__base__`, `__mro__`, `__globals__`, `__code__`, `__closure__`, `__builtins__`, `__dict__`, `__getattribute__`, `__reduce__`, `__reduce_ex__`, `__func__`, `__self__`, `__loader__`, `__spec__`, `__import__`, `f_globals`, `f_locals`, `f_builtins`, `f_back`, `f_code`, `tb_frame`, `gi_frame`, `gi_code`, `cr_frame`, `cr_code`, `ag_frame`, `ag_code`) | chaque nom a une raison qu'on peut citer ; ne gêne pas le code normal | une liste noire peut être incomplète (d'où la couche 3) |

**Choix.** La liste noire, dans une constante partagée avec 3.2, appliquée
à `ast.Attribute` et aux noms (`ast.Name`) `__builtins__`, `__import__`,
`__loader__` et `__spec__`. Elle s'exécute **dans le parent**, au début
de `execute()`. Un code refusé n'atteint jamais le worker, donc rien n'a
été exécuté à moitié (le namespace est persistant). Si le code ne se
parse pas, on le laisse partir : le worker renvoie la `SyntaxError`
habituelle. Les imports sont **aussi** vérifiés ici (même règle qu'en
1.1), pour la même raison d'absence d'effet de bord.
`__class__` reste permis : seul, il ne mène nulle part sans `__base__` ou
`__subclasses__`, et `x.__class__.__name__` est courant.

**Vérification.**
```bash
uv run pytest tests/test_static_check.py -v      # fonction pure, sans processus
uv run pytest tests/test_sandbox_security.py -k "TestEscapes" -v
printf '().__class__.__base__.__subclasses__()\nprint("x".__class__.__name__)\n' \
  | uv run sandbox sandbox_template.json
```

### ✅ 3.2 — `getattr`, `setattr`, `delattr` et `hasattr` gardés

**Problème.** L'AST ne voit pas `getattr(f, '__' + 'globals__')`, où le
nom est calculé.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Retirer `getattr` | simple | gêne du code légitime (rare, voir section 2) |
| **Remplaçants qui vérifient le nom contre la liste de 3.1** | même règle à deux endroits, une seule constante | 4 petites fonctions |

**Choix.** Les remplaçants. Le message reprend la règle 4.3.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "dynamic_getattr" -v
```

### ✅ 3.3 — Les gadgets des modules autorisés

**Problème.** Certains modules de la liste du sujet lisent des attributs
à partir d'une chaîne, sans passer par `getattr` :
`operator.attrgetter('__globals__')(f)` renvoie un vrai objet.
`'{0.__globals__}'.format(f)` lit aussi l'attribut, mais ne renvoie
qu'une **chaîne**.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Retirer `operator` de la liste | radical | s'écarte de la config du sujet |
| **Dans la copie filtrée de `operator` (1.2), remplacer `attrgetter` et `methodcaller` par des versions qui vérifient les noms** | ferme le seul gadget qui renvoie un objet | cas particulier à justifier |
| Interdire `str.format` | ferme aussi la fuite de texte | casse du code très courant |

**Choix.** Remplacer les deux gadgets de `operator`. `str.format` est
**accepté et documenté** : il ne fait que produire le texte d'un objet,
jamais l'objet lui-même. Sans objet, pas d'appel possible.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "attrgetter or format_leak" -v
```

### ✅ 3.4 — Le hook d'audit, socle de la couche 3

**Problème.** Une liste noire peut être incomplète. Il faut un filet que
le code ne peut **ni retirer ni contourner** par le langage.
`sys.addaudithook` (Python 3.8+, bibliothèque standard) appelle une
fonction pour chaque événement sensible de l'interpréteur : ouverture de
fichier, socket, sous-processus, `ctypes`, et `object.__getattr__` pour
les attributs de code et de frame. Mesuré : l'accès à `f.__code__` et à
`tb_frame` déclenche bien cet événement. Un hook posé ne se retire plus.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Pas de couche 3 | moins de code | tout repose sur des listes noires |
| **Un hook d'audit unique, installé en dernier par `harden_worker`** | standard, irréversible, couvre les modules autorisés **et** ceux qu'un correcteur ajouterait à la config | la doc Python précise que ce n'est pas un sandbox à lui seul : c'est pourquoi il vient **en plus** des couches 1 et 2 |
| Seccomp | filtre au niveau du noyau | aucune API dans la bibliothèque standard : il faudrait écrire du BPF à la main |

**Choix.** Le hook, avec pour commencer : refus de `object.__getattr__`
(code et frames), de `subprocess.Popen`, `os.system`, `os.exec*`,
`os.posix_spawn`, `os.fork`, `os.kill`, `ctypes.*` et `sys._getframe`.
Les étapes 4.3 et 5.1 ajoutent les fichiers et le réseau. Le hook lève
`PermissionError` avec un message clair. **Attention :** le worker
lui-même appelle `compile` et `exec`. Ces deux événements restent donc
permis : le LLM ne peut de toute façon plus y accéder (2.1).

> **Ajusté à l'écriture.** Le hook ne refuse ni `object.__getattr__` ni
> `sys._getframe` : le worker en a besoin pour afficher ses erreurs, et
> `namedtuple` et `TypeVar` pour fonctionner. Les couches 1 et 2 ferment
> déjà ces accès. Le hook se limite aux actions : processus, puis fichiers
> (4.3) et réseau (5.1).

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "audit" -v
# test clé : une config qui AUTORISE subprocess ne permet quand même pas de lancer `id`
```

### ✅ 3.5 — Ne plus faire confiance aux messages du worker

**Problème.** `SANDBOX_REVIEW.md` (bug 5) : la connexion IPC est
atteignable par `proxy.__closure__`, ce qui permet d'écrire un faux
`EXECUTION_RESULT`. Le parent lit `data` sans validation : un champ mal
typé lève une exception **dans le parent**. 3.1 ferme `__closure__`, mais
le parent doit se protéger seul.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Compter sur 3.1 | rien à écrire | le parent fait confiance à un processus qu'on suppose hostile |
| **Valider `data` avec le modèle Pydantic `ExecutionResult` dans un `try` ; message invalide = worker redémarré + résultat d'erreur** | réutilise un modèle existant ; le parent ne plante plus | aucun |

**Choix.** Validation Pydantic. Argument décisif : principe de base, le
moins fiable des deux côtés ne doit pas pouvoir faire planter l'autre.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_core.py -k "malformed_result" -v
```

---

## Phase 4 — Fichiers (`exam_sandbox` : *path restrict*)

### ✅ 4.1 — `SandboxConfig.is_path_authorized(path)`

**Problème.** Savoir si un chemin est dans la liste est plus subtil qu'un
`startswith` : `/tmp/agent-evil` commence par `/tmp/agent`, `..` remonte,
un lien symbolique peut pointer hors de la liste, un chemin relatif dépend
du répertoire courant.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| `path.startswith(allowed)` | une ligne | `/tmp/agent-evil` passe |
| `os.path.abspath` + `commonpath` | gère `..` et `/tmp/agent-evil` | un lien symbolique dans `/tmp/agent` vers `/etc` passe |
| **`os.path.realpath` (suit les liens) puis `os.path.commonpath`, des deux côtés** | gère les trois pièges | course possible entre la vérification et l'ouverture (TOCTOU), si le code crée un lien entre les deux : acceptable, et 4.3 revérifie à l'ouverture réelle |

**Choix.** `realpath` + `commonpath`, en méthode du modèle à côté de
`is_import_authorized` : même logique, même endroit, testable sans
processus.

**Vérification.**
```bash
uv run pytest tests/test_models.py -k is_path_authorized -v
# cas : /testbed/a.py ✅  /testbed/../etc ❌  /tmp/agent-evil ❌  lien /tmp/agent/x -> /etc ❌  chemin relatif ❌ (hors liste)
```

### ✅ 4.2 — `open` gardé

**Problème.** `open('/etc/passwd')` passe (mesuré).

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Retirer `open` | simple | le sujet demande un accès **limité**, pas nul : `/tmp/agent` doit rester utilisable |
| **`_safe_open(file, mode='r', ...)` : refuse un descripteur entier, vérifie le chemin (`str`, `bytes`, `PathLike`) avec 4.1, puis appelle le vrai `open`** | règle unique pour lire et écrire | aucun |

**Choix.** `_safe_open` dans les builtins. Lecture et écriture suivent la
même règle : le sujet ne distingue pas les deux. Le refus d'un entier
évite `open(3)`, qui rouvrirait un descripteur déjà ouvert, par exemple
celui de la connexion IPC.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestPathRestrict" -v
mkdir -p /tmp/agent
printf 'open("/etc/passwd")\nopen("/tmp/agent/n.txt", "w").write("ok")\nprint(open("/tmp/agent/n.txt").read())\n' \
  | uv run sandbox sandbox_template.json
```

### ✅ 4.3 — Le hook d'audit couvre tous les chemins d'accès aux fichiers

**Problème.** Si un correcteur autorise `os` ou `pathlib` dans la config,
`pathlib.Path('/etc/passwd').read_text()` ou `os.listdir('/')`
contournent `_safe_open`.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Refuser `os`, `pathlib`, `io`, `shutil` même s'ils sont autorisés | simple | la config ne serait plus respectée (IV.2) |
| **Le hook de 3.4 vérifie les événements `open`, `os.listdir`, `os.scandir`, `os.remove`, `os.rename`, `os.mkdir`, `os.rmdir`, `os.chmod`, `os.chdir`, `shutil.*` avec 4.1** | un seul point de contrôle pour tous les modules | les imports **autorisés** ouvrent aussi des fichiers (le `.py` du module) : il faut les laisser passer |
| Landlock (noyau) | le plus solide | voir Bonus B.2 |

**Choix.** Le hook. Pour les imports, `_safe_import` lève un drapeau
« import autorisé en cours » pendant le vrai import, et le hook laisse
passer les `open` tant que ce drapeau est levé. C'est simple et sans
liste de chemins système. Les tracebacks lisent aussi des sources via
`linecache`, qui avale l'erreur : la traceback perd juste les lignes des
fichiers internes.

> **Ajusté à l'écriture.** Pas de drapeau : le hook autorise la
> **lecture seule** des dossiers où Python est installé. C'est plus simple
> (rien à lever ni à baisser), et cela couvre aussi les modules que Python
> charge tout seul au milieu d'un appel, comme `strptime`.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "via_os or via_pathlib" -v
# test clé : une config qui AUTORISE os et pathlib ne permet pas de lister / ni de lire /etc/passwd
```

### ✅ 4.4 — Les secrets : `.env`, `/proc/*/environ`

**Problème.** Deux fuites mesurées : `/proc/<ppid>/environ` (environnement
du parent, donc les clés d'API) est lisible, et `/proc/self/environ`
contient **encore** les variables du parent après `os.environ.clear()`. Ce
fichier montre l'environnement initial du processus, et `clear()` ne
l'efface pas. Le worker démarre aussi dans la racine du dépôt, là où se
trouve un éventuel `.env`.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Lancer le worker avec un environnement vide | supprime la fuite à la source | `multiprocessing` n'a pas d'option `env` ; vider `os.environ` dans le parent le temps du `start()` est dangereux (le thread MCP tourne en parallèle) |
| **S'appuyer sur le verrou fichiers (4.2, 4.3) : `/proc` et le dépôt ne sont pas dans la liste** | déjà en place | si un correcteur ajoute `/proc` à la liste, la fuite revient (c'est alors son choix explicite) |

**Choix.** Le verrou fichiers, avec **trois tests d'attaque dédiés** (les
deux `environ` et `.env`). On garde `os.environ.clear()`, qui protège
`os.environ` si `os` est autorisé. Argument décisif : aucune ligne de
plus, et la protection est vérifiée.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "environ or dotenv" -v
printf 'print(open("/proc/self/environ","rb").read()[:20])\n' | SECRET=x uv run sandbox sandbox_template.json
```

### ✅ 4.5 — Répertoire courant du worker *(facultatif)*

**Problème.** Le worker hérite du répertoire courant du parent (la racine
du dépôt, mesuré). `open('notes.txt', 'w')` est donc refusé avec un
message qui parle du dépôt, ce qui est déroutant pour le LLM.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| **Ne rien changer** | aucun code ; le refus est correct | message peu parlant |
| `chdir` vers le premier dossier autorisé qui existe | les chemins relatifs « marchent » | comportement qui dépend de la machine (`/testbed` n'existe pas sur l'hôte) |
| Créer `/tmp/agent` au démarrage | zone de travail toujours là | crée un dossier sur la machine du correcteur |

**Choix.** Ne rien changer, sauf si les runs montrent qu'un LLM bute
dessus. Dans ce cas, prendre l'option 2.

> **Fait :** rien n'a été changé, comme prévu. Le message de refus donne la
> liste des dossiers autorisés, ce qui suffit au LLM pour se corriger.

**Vérification.** Relire les `sandbox_output` d'un run SWE-bench après la
phase 4 : aucune erreur de chemin relatif.

---

## Phase 5 — Réseau (`exam_sandbox` : *network block*)

### ✅ 5.1 — Le hook d'audit refuse tout événement `socket.*`

**Problème.** `socket.connect(('1.1.1.1', 53))` réussit (mesuré). La
phase 1 bloque `import socket` avec la config du sujet, mais le réseau
doit rester coupé **quelle que soit** la config, par exemple si un
correcteur autorise `urllib`.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Compter sur la liste d'imports | rien à écrire | dépend de la config |
| Remplacer `socket.socket` par une classe qui refuse | classique | `_socket.socket` (module C) reste utilisable |
| **Le hook refuse tout événement qui commence par `socket.`** (`__new__`, `connect`, `bind`, `getaddrinfo`, `sendto`…) | tout le réseau Python passe par ces événements, y compris `urllib` et `http.client` | aucun |
| Namespace réseau du noyau | coupe vraiment tout | voir Bonus B.1 |

**Choix.** Le hook. **Point à vérifier dans le test :** la connexion IPC
du worker est un `socketpair` créé **dans le parent**. Le worker la
reconstruit à partir d'un descripteur et la lit avec `os.read` / `os.write`,
ce qui ne devrait déclencher aucun événement `socket.*`. Le test 5.1 le
confirme.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestNetworkBlock" -v
# test clé : une config qui AUTORISE socket et urllib ne permet ni connect() ni urlopen()
```

### ✅ 5.2 — Le MCP en HTTP n'est pas touché

**Problème.** Le client MCP fait du HTTP. Il ne doit pas être bloqué.

**Alternatives.** Aucune à envisager : c'est une vérification. Le client vit
dans le **parent** (choix de l'étape MCP), et le hook n'est installé que
dans le worker.

**Choix.** Garder vert le test HTTP existant.

**Vérification.**
```bash
uv run pytest tests/test_mcp_sandbox_integration.py -k http -v
```

---

## Phase 6 — Mémoire (`exam_sandbox` : *memory limit*)

### ✅ 6.1 — `RLIMIT_AS` dans le worker

**Problème.** `max_memory_mb` est ignoré : 300 Mo alloués avec une limite
de 64 (mesuré).

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| **`resource.setrlimit(RLIMIT_AS, …)`** | bibliothèque standard, une ligne, appliqué par le noyau | compte la mémoire **virtuelle** (bibliothèques comprises) : 44 Mo au repos (mesuré), donc une limite de 64 laisse ~20 Mo utiles |
| `RLIMIT_DATA` | plus proche du tas réel (le noyau y compte les `mmap` privés depuis la version 4.7) | moins connu ; des allocations y échappent selon le noyau |
| Le parent lit `VmRSS` dans `/proc/<pid>/status` et tue au-delà | vraie « RAM » | échantillonnage : un pic entre deux lectures passe ; code de sondage dans la boucle `execute()` |
| cgroups | mesure exacte | demande des droits root ou une délégation systemd |

**Choix.** `RLIMIT_AS` à `max_memory_mb` Mo, posé par `harden_worker`
**avant** l'audit hook. Argument décisif : c'est le seul mécanisme à la
fois standard, appliqué par le noyau, et justifiable en une phrase. La
marge de 44 Mo est documentée dans la docstring.

> **Mesuré à l'écriture.** Le worker démarre même avec une limite trop
> petite, mais il ne reste alors rien pour le code : 0 Mo utile avec une
> limite de 40, 3 Mo avec 50, 10 Mo d'un seul bloc avec 64.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestMemoryLimit" -v
printf 'x = bytearray(600 * 1024 * 1024)\nprint("survived")\n' | uv run sandbox sandbox_template.json
# attendu : MemoryError expliquée, et le REPL reste utilisable
```

### ✅ 6.2 — Dépasser la mémoire « termine » le code, avec un message

**Problème.** Le sujet dit « Terminate code exceeding allowed RAM ». Avec
`RLIMIT_AS`, le code reçoit en général un `MemoryError`. Il peut
l'attraper, et le worker reste dans un état incertain. Une allocation
faite en C peut aussi tuer le worker d'un coup.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Laisser `MemoryError` comme une erreur ordinaire | rien à écrire | le worker continue dans un état douteux ; ce n'est pas « terminer » |
| **Le worker signale `MemoryError` ; le parent renvoie un résultat explicite (« memory limit of N MB exceeded; the sandbox was restarted and variables were lost ») et redémarre le worker** | conforme à « terminate » ; le LLM sait qu'il a perdu ses variables | perte du namespace (c'est voulu) |

**Choix.** Redémarrage avec message. Le cas « worker mort »
(« terminated unexpectedly ») existe déjà : on ajoute « (e.g. memory
limit) » dans son message.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "memory_restart" -v
```

### ✅ 6.3 — Valider les limites de la config

**Problème.** `max_memory_mb=0`, `-1` ou `10` (sous les 44 Mo de base)
empêche le worker de démarrer, avec une erreur obscure.
`max_execution_time_seconds=0` produit un timeout immédiat.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Rien | — | erreur obscure au démarrage |
| **`Field(gt=0)` sur les deux limites, et un message clair si le worker n'atteint pas `READY` avec une petite limite mémoire** | refus dès le chargement du JSON, par Pydantic (déjà utilisé par le CLI) | aucun |

**Choix.** `gt=0` dans le modèle, plus le message au démarrage.

**Vérification.**
```bash
echo '{"max_memory_mb": 0}' > /tmp/agent_bad.json && uv run sandbox /tmp/agent_bad.json   # erreur lisible, code 1
```

---

## Phase 7 — Processus et timeout (`exam_sandbox` : *timeout*)

### ✅ 7.1 — Plus de worker orphelin

**Problème.** Mesuré : si l'agent est tué par `kill -9` pendant un
`while True`, le worker **survit à 100 % de CPU**. Il n'est plus dans le
groupe de processus de l'agent (`setsid`), et il ne lit son tube qu'entre
deux exécutions. Le sujet (VI.1) dit que la moulinette tue « your agent's
process (and any process it spawned) » au dépassement. Un orphelin qui
tourne pendant les tâches suivantes les ralentit.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Retirer `setsid` | le worker est tué avec le groupe de l'agent | `_terminate_worker` ne peut plus tuer « tout le groupe du worker » sans tuer l'agent ; un Ctrl+C dans le REPL atteindrait le worker |
| Thread de surveillance dans le worker (`os.getppid()` change) | portable | un calcul long en C (`10**10**8`) garde le GIL : le thread ne s'exécute pas |
| `RLIMIT_CPU` | une ligne | ne tue qu'après N secondes de CPU, et jamais un orphelin qui dort |
| **`prctl(PR_SET_PDEATHSIG, SIGKILL)` via `ctypes`, puis vérifier `os.getppid()` (si le parent est déjà mort entre le fork et l'appel)** | le noyau tue le worker à la mort du parent, quoi que fasse le code | Linux uniquement (l'examen tourne sous Linux) ; le signal part à la mort du **thread** qui a créé le worker |

**Choix.** `PR_SET_PDEATHSIG`, première ligne de `harden_worker`. `ctypes`
est utilisé **par le worker, avant** le hook qui l'interdit ensuite au
LLM. **Point à vérifier :** `run_tests` (MBPP) crée sa sandbox depuis un
thread du serveur FastMCP. La sandbox est créée et fermée dans le même
appel, donc le thread ne meurt pas avant elle. Le test doit le confirmer.

> **Ajusté à l'écriture.** `os.getppid()` n'est pas vérifié : si le parent
> est déjà mort, son tube est fermé, et le worker s'arrête tout seul en
> voulant écrire `READY`.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "orphan" -v
# test : lancer un script qui exécute while True dans la sandbox, kill -9 du script,
# puis vérifier que le PID du worker a disparu en moins de 2 s
```

### ✅ 7.2 — Au timeout, rendre la sortie partielle

**Problème.** Le sujet exige un retour explicite quand « Execution hit the
timeout and output is partial ». Aujourd'hui, au timeout, le worker est
tué **avec** son tampon `StringIO` : le LLM ne voit rien de ce qui a été
affiché avant. C'est pourtant ce qui lui dirait où son code bloque.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Accepter la perte | rien à écrire | non conforme à la lettre du sujet |
| Le worker envoie chaque `print` au parent, au fil de l'eau | rien ne se perd, même sur un kill | nouveau type de message IPC, à gérer dans la boucle de `execute()` |
| **Timeout « doux » dans le worker : `signal.setitimer` lève une exception dérivée de `BaseException` dans le code ; le résultat repart normalement avec la sortie partielle. Le kill du parent reste le filet, à timeout + 1 s.** | réutilise le chemin de résultat existant | le minuteur doit être **mis en pause** pendant un appel d'outil (dans le proxy), comme côté parent ; un `except:` nu dans le code du LLM peut l'avaler, et le kill du parent s'applique alors |

**Choix.** Le timeout doux, avec le kill du parent comme filet. Argument
décisif : zéro nouveau message IPC. Message : « Execution hit the sandbox
timeout (30 s) and was stopped; the output above is partial. »

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "partial_output" -v
printf 'print("before")\nwhile True:\n    pass\n\n' | uv run sandbox sandbox_template.json
# attendu : "before" PUIS le message de timeout
```

### ✅ 7.3 — Le timeout tient face au code C et ne compte pas les outils

**Problème.** Deux garanties existent déjà mais ne sont pas toutes
testées : un calcul en C (`10**10**8`) qui garde le GIL est tué (seul le
kill du parent marche dans ce cas), et le temps passé dans un outil MCP
reste hors timeout, y compris avec le minuteur doux de 7.2.

**Alternatives.** Aucune à envisager : ce sont des tests de non-régression.

**Choix.** Deux tests. Le second reprend `slow_tool(3)` avec
`max_execution_time_seconds=1` (déjà dans
`test_mcp_sandbox_integration.py`), qui doit rester vert **après** 7.2.

> **Mesuré à l'écriture.** `10**10**9` est en fait interrompu par le
> minuteur doux : Python y vérifie les signaux. Le test ajoute donc
> `sum(itertools.repeat(1))`, une vraie boucle infinie en C, que seul le
> kill du parent arrête.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestTimeout" -v
uv run pytest tests/test_mcp_sandbox_integration.py -k slow_tool -v
```

---

## Phase 8 — `SystemExit` et `KeyboardInterrupt`

### ✅ 8.1 — Le worker signale l'exception au lieu de l'avaler

**Problème.** Le sujet : « KeyboardInterrupt and SystemExit must not be
silently caught — they need to reach the agent loop ». Aujourd'hui,
`SystemExit` devient un résultat d'erreur (mesuré). `KeyboardInterrupt`
**tue** le worker (`break` dans la boucle), et le parent ne reçoit qu'un
« terminated unexpectedly ».

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Laisser l'exception tuer le worker | rien à écrire | le parent ne sait pas **laquelle** ; les variables sont perdues |
| **Le worker répond `{"cmd": "CONTROL_FLOW", "type": "SystemExit", "code": …}` et reste vivant** | le parent sait exactement quoi relancer | un type de message de plus |

**Choix.** Le message `CONTROL_FLOW`. Le worker reste vivant : c'est le
parent qui décide de la suite.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestControlFlow and worker" -v
```

### ✅ 8.2 — `execute()` relance la même exception dans le parent

**Problème.** Pour « atteindre la boucle », l'exception doit **sortir**
de `execute()`.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Un champ `control_flow` dans `ExecutionResult` | aucune exception | la boucle doit penser à le lire : c'est exactement « silently caught » |
| **`raise SystemExit(code)` ou `raise KeyboardInterrupt()` dans `execute()`** | la lettre du sujet ; `AgentLoop` n'attrape que `Exception` et ses sous-classes, donc l'exception la traverse | les appelants doivent l'accepter (8.3) |

**Choix.** Relancer la même exception. `AgentLoop` n'a pas besoin de
changer.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "TestControlFlow and parent" -v
```

### ✅ 8.3 — Ce que font les appelants 🤝 Steph

**Problème.** Trois appelants reçoivent maintenant ces exceptions :

- **les deux `main()`** : leur `except KeyboardInterrupt` existe déjà (« une
  KeyboardInterrupt levée par du code » : Steph l'a anticipé). En
  revanche, un `SystemExit` **simple** sortirait de `main()` sans écrire
  `solution.json`. Le `with DockerManager` nettoierait quand même le
  conteneur, puisque c'est une exception.
- **le REPL** (`cli.py`).

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Ne rien faire dans les agents | le nettoyage (`with`, `finally`) a lieu, c'est « proper shutdown » | pas de `solution.json` : la tâche est perdue, alors que l'agent avait peut-être déjà un patch |
| **Agents : un `except SystemExit` après celui de `ShutdownRequested` (qui en hérite), qui écrit la solution avec `error="sandboxed code raised SystemExit"` et renvoie le code** | trace pour le correcteur ; le patch partiel de Steph (`with_container_patch`) est conservé | touche `agent_swebench.py` : à faire **par ou avec Steph** |
| **REPL : `SystemExit` termine le REPL proprement, `KeyboardInterrupt` affiche « KeyboardInterrupt » et revient au prompt** | même comportement que le REPL Python | aucun |

**Choix.** Les deux lignes en gras. Pour les agents, la décision revient à
l'équipe : en parler avec Steph avant d'écrire.

> **Ajusté à l'écriture (à valider avec Steph).** L'exception est traitée
> dans `AgentLoop`, pas dans `main()`. Dans `main()`, il serait trop tard :
> les métriques des étapes sont perdues et le conteneur est déjà supprimé,
> donc le patch aussi. Dans la boucle, le run s'arrête, `solution.json` est
> écrit avec l'erreur, et `with_container_patch` récupère le patch. Un vrai
> `SIGTERM` (`ShutdownRequested`) traverse toujours la boucle. Les deux
> `main()` n'ont pas changé.

**Vérification.**
```bash
printf 'raise SystemExit(3)\nprint("not reached")\n' | uv run sandbox; echo "exit=$?"   # REPL fermé, code 3
uv run pytest tests/test_sandbox_cli.py tests/test_agent_mbpp.py tests/test_agent_swebench.py -q
```

---

## Phase 9 — Robustesse du canal (bugs encore ouverts de `SANDBOX_REVIEW.md`)

Ce ne sont pas des « verrous », mais un test de sécurité qui fait planter
la sandbox échoue tout autant, et une sandbox qui perd ses variables gêne
l'agent.

### ✅ 9.1 — Un gros `print` ne tue plus le worker

**Problème.** Mesuré : `print('x' * 3_000_000)` donne « bad message
length ». La réponse contient la sortie **deux fois** (`stdout` et
`output`) et dépasse `MAX_IPC_BYTES` (5 Mo). Le worker est redémarré, **les
variables sont perdues**.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Augmenter `MAX_IPC_BYTES` | une ligne | repousse le problème ; un `print` de 100 Mo reste possible |
| **Tronquer `stdout`, `stderr` et `output` dans le worker, à `max_output_chars` + une marge, avant l'envoi** | le message a une taille bornée par construction | le worker doit connaître `max_output_chars` (on le passe comme la config) |

**Choix.** Troncature dans le worker. La troncature du parent reste
celle qu'utilise Steph (9.2) ; le worker ne fait que garantir une
taille maximale.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_core.py -k "huge_print" -v
printf 'keep = 1\nprint("x" * 3_000_000)\nprint(keep)\n' | uv run sandbox   # dernière ligne : 1
```

### ✅ 9.2 — La troncature garde le message d'erreur 🤝 Steph

**Problème.** `SANDBOX_REVIEW.md` (bug 3) : la sandbox garde le **début**
et coupe la fin. Avec 4 000 caractères (MBPP), `print('A' * 5000); 1/0`
perd le `ZeroDivisionError`. Steph a contourné le problème pour SWE-bench
(200 000 caractères, puis coupe du **milieu** dans `PromptManager`), mais
le défaut reste dans la sandbox.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Couper le milieu dans la sandbox aussi | cohérent avec `PromptManager` | double coupe du milieu sur SWE-bench, à régler avec Steph |
| **Tronquer seulement `stdout`, puis ajouter le bloc `[error]` entier après la note de troncature** | l'erreur n'est jamais perdue ; `max_output_chars` garde son nom et son sens pour Steph | la sortie peut dépasser `max_output_chars` de la longueur de l'erreur (bornée par 9.1) |

**Choix.** L'erreur toujours conservée, à montrer à Steph : son réglage de
200 000 ne change pas.

> **Ajusté à l'écriture.** 9.1 et 9.2 sont réglées par le même code : le
> worker coupe `stdout`, `stderr` et l'erreur **séparément**, chacun à
> `max_output_chars`. La troncature du parent n'a donc plus de raison
> d'être et a été supprimée.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_core.py -k "truncation_keeps_error" -v
```

### ✅ 9.3 — Réponses numérotées (bug 1)

**Problème.** Si une exception (signal…) sort de `execute()` pendant
l'attente, le résultat du worker reste dans le tube, et l'appel suivant le
lit à la place du sien. `reset()` accepte n'importe quel `status: OK`.
Avec 8.2, une exception sort **volontairement** de `execute()`, donc ce
cas devient courant.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Tuer le worker dès qu'une exception quitte la boucle d'attente | simple | perd les variables pour une simple interruption |
| **Un numéro par requête, recopié dans la réponse ; le parent ignore les réponses d'un autre numéro** | aucune perte ; règle aussi `reset()` | un champ de plus dans 3 messages |

**Choix.** Le numéro. Pour 8.2, le worker a déjà fini de répondre avant
que le parent ne relance : on vérifie que rien ne reste dans le tube.

> **Ajusté à l'écriture.** On a pris la première option, plus simple : un
> booléen `_answer_pending` dit que le worker nous doit une réponse. S'il
> est encore vrai à l'appel suivant, on redémarre le worker. Les numéros ne
> suffisaient pas : un worker interrompu pendant un appel d'outil aurait
> pris la requête suivante pour la réponse de son outil. Les variables ne
> sont perdues que sur une vraie interruption (Ctrl+C, signal) : avec 8.2,
> le worker a déjà répondu, donc rien n'est perdu.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_core.py -k "stale_result" -v   # le scénario SIGALRM de SANDBOX_REVIEW.md
```

### ✅ 9.4 — Valeur d'outil non sérialisable (bug 2)

**Problème.** Un outil qui renvoie une structure circulaire lève
`ValueError`, et non `TypeError`, dans `_send_json`. L'exception sort de
`_handle_tool_call`, et le worker attend une réponse qui ne vient jamais.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| **Attraper `(TypeError, ValueError, RecursionError)`** | trois mots | aucun |

**Choix.** Élargir le `except`.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_core.py -k "circular_tool_result" -v
```

---

## Phase 10 — Le LLM connaît les règles

### ✅ 10.1 — Une ligne « Sandbox rules » dans le manuel 🤝 Steph

**Problème.** Le LLM découvre les interdits en se cognant dessus, ce qui
coûte des itérations (10 au maximum pour MBPP). Le TODO de Steph dans
`prompt.py` le prévoit : annoncer les imports autorisés et les limites
« le jour où la sandbox les appliquera ». Ce jour sera arrivé.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| L'écrire dans `SYSTEM_PROMPT` | à côté du reste | texte figé alors que la config change ; fichier partagé |
| **Générer une ligne depuis la config dans `SandboxRunner.manual`** (`build_manual(tools, config)`) | toujours juste, même avec la config d'un correcteur ; aucun changement de `prompt.py` | coûte des tokens à chaque tour : à mesurer avec `estimate_tokens` (budget MBPP : 6 000) |

**Choix.** La ligne générée, courte, par exemple :
`Sandbox rules: imports limited to math, re, …; files only under /testbed, /tmp/agent; no network; 30 s and 512 MB per execution.`
Prévenir Steph : le point du TODO a été retiré de `prompt.py`.

> **Mesuré à l'écriture.** La ligne coûte environ 90 tokens par tour
> (estimation prudente), soit 900 sur 6 000 si un run MBPP va jusqu'à ses
> 10 itérations. À surveiller lors des vrais runs (11.2).

**Vérification.**
```bash
uv run pytest tests/test_mcp_manual.py -k rules -v
uv run python -c "
from src.mcp.dynamic_manual import build_manual, estimate_tokens
from src.models.models_public import SandboxConfig
m = build_manual(None, SandboxConfig()); print(m); print(estimate_tokens(m), 'tokens')"
```

### ✅ 10.2 — Relecture de tous les messages de refus

**Problème.** Au fil des étapes, les messages divergent (« blocked »,
« not allowed », « disabled »…).

**Alternatives.** Aucune à envisager : c'est une relecture.

**Choix.** Un test paramétré qui déclenche chaque refus et vérifie que le
message contient « sandbox » et une indication de ce qui est permis
(règle 4.3).

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "message" -v
```

---

## Phase 11 — Validation finale

### ✅ 11.1 — Les attaques passent aussi par le CLI

**Problème.** `exam_sandbox.sh` lance probablement `uv run sandbox`.
Le REPL modifie l'entrée (`add_expression_display`) : une attaque peut
s'y comporter autrement que via `execute()`.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| Faire confiance aux tests de `execute()` | rien à écrire | le chemin réel de l'examen n'est pas testé |
| **Rejouer une attaque par catégorie dans `tests/test_sandbox_cli.py`, en sous-processus, via stdin** | même chemin que l'examen | ~7 démarrages de processus (quelques secondes) |

**Choix.** Une attaque par catégorie, par le CLI, avec
`sandbox_template.json`.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_cli.py -k attack -v
```

### ⬜ 11.2 — Non-régression des deux agents 🤝 Steph

**Problème.** Les verrous peuvent casser un usage réel qu'aucun test ne
couvre, et ralentir le démarrage du worker (compté dans les 120 s de
MBPP).

**Alternatives.** Aucune à envisager : c'est une mesure.

**Choix.** 5 tâches MBPP, 1 tâche SWE-bench (`sympy__sympy-14711`, la plus
simple selon le sujet) lancée **avec Steph**. On compare le taux de
réussite et le temps de démarrage du worker, avant et après.

**Vérification.**
```bash
uv run pytest -q && uv run flake8 && uv run mypy --strict src
# runs MBPP habituels : >= 4/5 ; run SWE-bench : même résultat qu'avant
```

### ⬜ 11.3 — Documenter la conception

**Problème.** Le README doit contenir une section « Sandbox design »
(sujet VII), et la soutenance teste « Sandbox security and isolation
guarantees » (VI.4).

**Alternatives.** Aucune à envisager : c'est de la rédaction.

**Choix.** Dans le README, en anglais : le tableau des trois couches
(4.1), un tableau « attaque → verrou → test », et les **limites
assumées** (`str.format` lit le texte d'un attribut, `/proc` si un
correcteur l'autorise, Linux uniquement pour `prctl`). Mettre à jour
`SANDBOX_REVIEW.md` et `ETAT_DES_LIEUX.md`.

**Vérification.** Relecture à deux, avec Steph.

---

## Bonus (facultatif) — Verrous du noyau

À ne commencer que si tout le reste est vert. Ils durcissent la sandbox,
mais **dépendent de la machine d'examen**. Ils doivent donc être tentés,
et leur échec seulement journalisé, jamais fatal.

### ⬜ B.1 — Namespace réseau (`unshare`)

**Problème.** Même avec le hook, un module C autorisé par une config
exotique pourrait ouvrir une socket sans déclencher d'événement.

**Alternatives.**

| Option | Pour | Contre |
|---|---|---|
| **`unshare(CLONE_NEWUSER \| CLONE_NEWNET)` via `ctypes`** (`os.unshare` n'existe qu'à partir de Python 3.12) | le worker n'a plus d'interface réseau : rien ne passe, quel que soit le code ; marche ici (mesuré avec `unshare -rn`) | souvent refusé : Ubuntu récent (AppArmor) et le profil seccomp par défaut de Docker interdisent les namespaces utilisateur non privilégiés |
| Rien | — | — |

**Choix.** Tentative au démarrage du worker. En cas d'échec, un
`logger.warning` et on continue avec le hook seul.

**Vérification.**
```bash
uv run pytest tests/test_sandbox_security.py -k "netns" -v   # skip si non supporté
```

### ⬜ B.2 — Landlock pour les fichiers

**Problème.** Même logique que B.1, pour les fichiers. Landlock (noyau
≥ 5.13, actif sur cette machine) restreint un processus non privilégié à
une liste de dossiers, de façon irréversible.

**Alternatives.** Landlock via `ctypes` (3 appels système, ~60 lignes de
structures), ou rien.

**Choix.** Probablement **rien** : le coût d'explication à la soutenance
est élevé pour un gain que le hook d'audit couvre déjà en grande partie.
À reconsidérer seulement si une attaque fichiers passe la phase 4.

**Vérification.** Sans objet tant que le choix est « rien ».

---

## Checklist de fin

- [ ] `tests/test_sandbox_security.py` : plus aucun `xfail`
- [ ] Les 7 catégories de `exam_sandbox.sh` ont au moins une attaque
      testée **par le CLI** (11.1)
- [ ] Une config qui **autorise** `os`, `socket` ou `subprocess` ne donne
      toujours accès ni aux fichiers hors liste, ni au réseau, ni aux
      processus (couche 3)
- [ ] Plus de worker orphelin après `kill -9` de l'agent
- [ ] `SystemExit` / `KeyboardInterrupt` atteignent la boucle ; l'agent
      écrit quand même `solution.json` (décision prise avec Steph)
- [ ] Un gros `print` ne fait plus perdre les variables
- [ ] Le manuel annonce les règles ; le budget MBPP de 6 000 tokens tient
- [ ] MBPP ≥ 4/5 et SWE-bench inchangé après les verrous
- [ ] `uv run flake8` et `uv run mypy --strict src` propres
- [ ] README : section « Sandbox design » avec les limites assumées
