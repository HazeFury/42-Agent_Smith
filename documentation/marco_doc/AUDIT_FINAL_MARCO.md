# Audit final — Agent Smith

> Revue complète du projet relu à l'aune du sujet 42 (PDF), après le merge
> du travail de Marco et Steph. Objectif : dire ce qui est conforme, ce qui
> manque ou ne marche pas, et si on peut partir en correction.
>
> Rien n'a été modifié : ceci est un constat, pas un correctif.

## Verdict en une phrase

Le projet est **quasi prêt** : tout le sujet est couvert côté code, 958
tests passent, `flake8` et `mypy --strict` sont verts. Il reste **deux
bloquants** (le README est encore le template ; une évasion de la sandbox
à connaître) et une poignée de nettoyages.

---

## 1. Conformité au sujet, point par point

| Exigence du sujet | État | Remarque |
|---|---|---|
| Boucle Thought → Code → Observation | ✅ | `src/core/loop.py` |
| Extraction multi-format (Markdown, XML, JSON/Hermes, ReAct) | ✅ | `src/core/extraction.py`, les 4 formats |
| Exécution en sandbox + observation renvoyée | ✅ | |
| Prompt système (outils, slots, exemples de raisonnement) | ✅ | `prompt.py` + instructions MBPP/SWE + manuel |
| Feedback explicite : pas de code / bloc malformé / timeout partiel / sortie tronquée | ✅ | |
| Feedback explicite : **edit → erreur de lint** | ⚠️ **Manque** | voir §3 |
| Modèles `StepMetrics` / `SolutionOutput` conformes | ✅ | `models_public.py`, tous les champs |
| CLI sandbox (REPL + toutes les variantes) | ✅ | `src/sandbox/cli.py` |
| `final_answer` (pas un outil MCP) | ✅ | |
| Propagation `KeyboardInterrupt` / `SystemExit` | ✅ | |
| Sécurité : imports, fichiers, réseau, timeout, mémoire, builtins | ✅ au sens des tests | **contournable**, voir §2 |
| MCP : tools + resources + prompts, stdio + HTTP, serveur inconnu | ✅ | `src/mcp/` |
| Manuel dynamique généré depuis les schémas MCP | ✅ | `dynamic_manual.py` |
| Sandbox configurable (Pydantic + JSON) | ✅ | `SandboxConfig`, `sandbox_template.json` |
| Sécurité en bibliothèque standard uniquement | ✅ | `guards.py` n'utilise que la stdlib |
| Agent MBPP (CLI, `run_tests`, modèles) | ✅ | `agent_mbpp.py` |
| Agent SWE-bench (CLI, Docker, `git diff core.fileMode=false`, `TESTBED_PATH`) | ✅ | `agent_swebench.py` |
| 9 outils obligatoires (fichiers, recherche, exécution) | ✅ | `src/tools/swebench_tools/` |
| Multi-fournisseurs, multi-clés, rotation, fallback, clés en `.env` | ✅ | `src/llm/` |
| Aucune clé API en dur | ✅ | |
| `BENCHMARK_REPORT.md` (≥5 modèles, ≥2 fournisseurs, ≥3 tâches, tableau, fiabilité, 2 métriques, ablation, conclusions, `solution.json`) | ✅ | très complet |
| **README** (sections imposées, 1re ligne, resources) | ❌ **Template** | voir §3 |

**Conclusion de conformité :** sur le fond, tout y est. Les deux seules
cases non cochées sont le README et le feedback de lint.

---

## 2. Ce qui ne marche pas : l'isolation de la sandbox est contournable

C'est le point le plus important de l'audit, à **comprendre pour la
défense** même si on décide de ne rien changer avant l'examen.

### Le constat

Avec la **config par défaut** (aucun import ajouté), du code généré peut
récupérer le **vrai module `os`**, et non la copie filtrée. Le point
d'entrée est `string.Formatter().get_field(...)` : cette fonction fait ses
accès d'attributs **au niveau C**, donc elle contourne à la fois l'analyse
AST (couche 1, qui ne voit qu'une chaîne de caractères) et le `getattr`
surveillé (couche 2, jamais appelé). Via l'attribut `__globals__` d'une
fonction d'un module autorisé (ex. `random`), on remonte au vrai `os`, puis
à `sys.modules`.

### Pourquoi c'est grave

Une fois le vrai `sys.modules` en main, on atteint **le module des gardes
lui-même** (`src.sandbox.guards`), qui vit dans le même interpréteur que le
code non fiable. Ses protections sont des attributs **modifiables** :

- réassigner la liste `FORBIDDEN_EVENTS` → le hook d'audit ne bloque plus
  rien (processus, réseau) ;
- réassigner `SandboxConfig.is_path_authorized` → le verrou fichiers tombe.

Autrement dit, la couche 3 (hook d'audit) peut être **désactivée depuis
l'intérieur**. Je l'ai vérifié : `os.system('true')` finit par s'exécuter.

### La cause de fond

C'est la limite inhérente à une sandbox **dans le même processus** : dès
qu'un vrai module « fuit », l'attaquant partage l'interpréteur et peut
défaire ce qui a été posé en Python. La doc actuelle
(`SANDBOX_SECURITY_PROPOSITION.md`, phase 3) sous-estime ce point : elle dit
que `str.format()` « lit seulement le texte » d'un attribut. C'est faux pour
`Formatter().get_field()`, qui rend **l'objet**. Le test
`test_format_leak_holds_no_secret` donne donc une fausse assurance.

### Est-ce bloquant pour l'examen ?

Probablement pas : `exam_sandbox.sh` teste des catégories d'attaques
classiques (import, builtin, réseau, path, timeout, mémoire, MCP), que vous
bloquez toutes. Ce gadget précis n'y est sans doute pas. **Mais** un
correcteur qui connaît le truc peut le tenter en live, et la revue note
explicitement « sandbox isolation guarantees ».

### Que faire (par ordre d'effort)

1. **Minimum honnête (recommandé avant l'examen) :** corriger la limite
   documentée pour dire la vérité (« l'objet fuit, pas seulement le
   texte »), et pouvoir l'expliquer à la défense. C'est défendable : vous
   connaissez votre trou.
2. **Colmatage stdlib :** retirer/neutraliser `string.Formatter` et
   `str.format` sur les objets sensibles. Ça ferme *ce* gadget, mais pas la
   classe entière (d'autres accès C existent). À ne faire que si c'est
   rapide et testé.
3. **Vraie étanchéité :** c'est la couche OS (seccomp/landlock, ou un
   interpréteur séparé durci), que le sujet range en **bonus**. Hors scope
   pour valider, mais c'est la seule réponse complète — bon point à citer en
   défense comme « ce qu'on ferait ensuite ».

---

## 3. Les autres bloquants / manques de conformité

### a. README encore au format template (bloquant soumission)

`README.md` est le gabarit 42 non rempli : titre `[PROJECT TITLE]`,
« To define » partout, badge `Score-0/100`. Or le sujet (chapitre VII)
**impose** ces sections : *System architecture, Agent loop explanation,
Sandbox design, Tool implementation details, Benchmark results and
analysis*, plus une section *Resources* avec l'usage de l'IA.
Détail : la 1re ligne ne cite que `marberge` ; le sujet veut tous les
auteurs → ajouter `stmaire`.
Vous le saviez — c'est le plus gros reste de travail.

### b. Feedback de lint après édition (conformité V.1)

Le sujet liste parmi les retours obligatoires : « An edit introduced a
**syntax error or lint violation** ». `edit_file` vérifie bien la
**syntaxe** (`ast.parse`), mais **pas le lint**. Un TODO l'admet dans
`src/core/prompt.py:114`. Deux options défendables :
- ajouter un passage `flake8`/`pyflakes` sur le fichier édité et renvoyer
  ses avertissements dans l'observation ;
- ou décider que ce n'est pas souhaitable (on corrige un vrai dépôt, pas on
  impose un style) et pouvoir le justifier. Dans tous les cas, **retirer le
  TODO** ou trancher.

---

## 4. Code mort / à nettoyer

Au nom de la règle 42 « chaque ligne doit être justifiable » :

- **`src/utils/math_helpers.py`** (`add`, `divide`) : reste du template, non
  utilisé par l'agent (seulement par `tests/test_math_helpers.py`).
  `divide` n'est appelé nulle part. → supprimer le module et son test.
- **`src/core/exceptions.py`** : `SandboxSecurityError`, `SandboxTimeoutError`,
  `SandboxMemoryError` ne sont **jamais levées** dans `src/` (0 `raise`).
  Seuls leurs tests les mentionnent. → soit les utiliser (par ex. lever
  `SandboxMemoryError`/`SandboxTimeoutError` au lieu des messages texte dans
  `core.py`), soit les retirer. À trancher, car un correcteur peut demander
  « où lèves-tu cette exception que tu définis ? ».
- **`pyproject.toml`** : encore des restes de template —
  `name = "template-42-project"`, email `stmaire@student.42.lyon.fr`
  (faute : `42lyon.fr`), une source `mazegenerator` pour un wheel absent du
  dépôt, et un bloc `[tool.ruff]` alors que la CI utilise flake8/mypy. →
  renommer le projet, corriger l'email, retirer `mazegenerator` et (au
  choix) le bloc ruff.
- **`.github/workflows/unit_test_ci.yml`** : nom `CI - [Project] Tests`
  (placeholder).

Faux positifs à ignorer (vus par l'outil mais légitimes) : validateurs
Pydantic, paramètres `__exit__`, `frame` des gestionnaires de signal,
`estimate_tokens` (utilitaire de mesure du manuel).

---

## 5. Docstrings de package périmées (trompeuses)

Plusieurs `__init__.py` décrivent des fichiers **qui n'existent pas** — elles
ont été écrites au début puis jamais mises à jour. Un correcteur qui les lit
est induit en erreur :

- **`src/llm/__init__.py`** cite `base.py`, `key_manager.py`,
  `token_tracker.py`. Les vrais fichiers sont `api_keys.py`,
  `openai_compatible.py`, `providers.py`, `retry.py`.
- **`tests/__init__.py`** liste `test_code_extractor.py`,
  `test_llm_rotation.py`, `test_mcp_tools.py`, `test_mbpp_loop.py`,
  `test_swebench_patch.py` : **aucun n'existe**.
- **`src/__init__.py`** mentionne un package `agent/` inexistant (les agents
  sont `agent_mbpp.py` / `agent_swebench.py` à la racine).

→ Réécrire ces trois docstrings pour qu'elles décrivent la réalité.

**Commentaires en français :** beaucoup de modules gardent des commentaires
et docstrings en français (`shutdown.py`, les `__init__.py`,
`providers.py`, `retry.py`, `paths.py`, `process.py`, en-têtes des agents…).
Vous le savez déjà ; à traduire avant la soumission pour l'homogénéité.

---

## 6. Points positifs qui tiendront bien en défense

- **Architecture propre et testable :** la boucle reçoit ses collaborateurs
  par injection (LLM, sandbox, extracteur, prompt), donc tout se teste avec
  des faux. C'est exactement ce que le sujet valorise.
- **Gestion des limites et du temps** très soignée (double horloge timeout
  tâche / sandbox, budget tokens, marges mesurées et commentées).
- **Rotation multi-clés / multi-fournisseurs** robuste et bien isolée
  (`RetryingClient` ne connaît rien des fournisseurs).
- **Outils SWE-bench** complets, avec un vrai souci du message renvoyé au
  LLM (chemins `/testbed`, troncature qui dit ce qu'elle coupe, refus
  expliqués).
- **`BENCHMARK_REPORT.md`** dépasse les exigences : 10 modèles, ablation,
  métriques intermédiaires, coûts, fiabilité. Très bon support d'oral.
- **Nettoyage Docker / arrêt propre** (signal → `SystemExit` → `finally`)
  pensé pour le kill de la moulinette.

---

## 7. Sommes-nous prêts pour la correction ?

**Presque.** Avant de présenter :

**Indispensable**
1. Écrire le vrai **README** (sections imposées + 1re ligne avec les deux
   logins).
2. Trancher le **feedback de lint** (l'ajouter, ou retirer le TODO en
   l'assumant).
3. Savoir **expliquer l'évasion sandbox** (§2) et, au minimum, corriger la
   limite documentée pour qu'elle soit honnête.

**Fortement conseillé**
4. Retirer le code mort (`math_helpers`, exceptions jamais levées, restes de
   `pyproject.toml`).
5. Corriger les 3 docstrings de package périmées.
6. Traduire les commentaires français restants.

**À vérifier en live (pas testable ici, sans clés API ni moulinette)**
7. Un run MBPP réel (seuil 4/5) : le rapport ne couvre que SWE-bench (ce que
   le sujet demande pour le rapport), mais l'examen note **les deux**.
   Confirmer que le prompt système MBPP + manuel + règles tiennent sous les
   6 000 tokens d'entrée.

Rien de tout ça n'est une réécriture : ce sont des finitions. Le cœur
technique est solide et défendable.
