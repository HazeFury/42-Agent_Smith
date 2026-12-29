# Feuille de route SWE-bench

> Document de travail autonome. Il contient tout ce qu'il faut pour
> avancer sans relire le fil de discussion : l'état du code, les
> décisions déjà prises avec leurs raisons, et la suite des micro-étapes.

---

## Comment utiliser ce document

Chaque micro-étape suit le même plan :

| Rubrique | Contenu |
|---|---|
| **Problème** | ce qu'on cherche à résoudre, et pourquoi ça se pose |
| **Alternatives** | les options envisagées, avantages et inconvénients |
| **Choix** | la décision, et l'argument décisif |
| **À écrire** | le code, ou les consignes pour l'écrire soi-même |
| **Vérification** | la commande qui prouve que ça marche |

Les étapes marquées ✅ sont faites et vérifiées. Les ⬜ restent à faire.
L'ordre est contraignant : chaque étape s'appuie sur la précédente.

---

## Les contraintes du sujet, en un tableau

### Limites dures (VI.1.2) — dépassement = tâche échouée

| Métrique | Limite |
|---|---|
| Itérations | **30** |
| Jetons d'entrée (cumulés sur toute la tâche) | **300 000** |
| Jetons de sortie (cumulés) | **10 000** |
| Durée | **900 s** |

Le délai est appliqué par un `SIGTERM` puis un `SIGKILL` sur le
processus de l'agent **et sur tout ce qu'il a lancé**. Le sujet précise
explicitement : *« make sure your Docker container cleanup can still run
in that case (e.g. a signal handler) »*.

### Seuil de réussite (VI.2)

**2 tâches sur 3**, tirées au hasard. Aucune reprise en cas d'échec.
Tâches recommandées pour les essais : `sympy__sympy-14711`,
`sympy__sympy-13480`, `pydata__xarray-4629`.

### Les 9 outils obligatoires (V.5)

Chacun **sera testé indépendamment** par la moulinette, qui positionne
`TESTBED_PATH` sur la racine du dépôt avant de démarrer le serveur MCP.

**Système de fichiers (V.5.1)**

| Outil | Format de sortie imposé |
|---|---|
| `read_file(filepath, start_line, end_line)` | comme `cat -n` : `<n>: <contenu>` |
| `edit_file(filepath, old_str, new_str)` | remplacement d'une chaîne exacte |
| `list_files(directory, pattern)` | — |

**Recherche de code (V.5.2)**

| Outil | Format de sortie imposé |
|---|---|
| `search_code(pattern, file_pattern)` | `/chemin/absolu.py:<n> <contenu>` |
| `search_function_or_class_definition_in_code(name)` | même format |
| `find_references(name, filepath, line)` | même format |

**Exécution (V.5.3)**

| Outil | Rôle |
|---|---|
| `run_tests()` | exécute le `eval_script` de la tâche |
| `get_patch()` | `git -c core.fileMode=false diff` |
| `run_command(command, workdir)` | stdout, stderr et code de retour |

### Journalisation (V.4)

`SolutionOutput` doit contenir `system_prompt` (le prompt système
complet). Chaque étape doit contenir `llm_output`, `sandbox_input`,
`sandbox_output`, `retries`, `input_tokens`, `output_tokens`.
Ces données sont inspectées pour vérifier que l'agent a résolu la tâche
par exploration légitime, et non en allant chercher la solution dans la
pull request d'origine.

---

## Partie A — Les 8 acquis de l'exploration manuelle

Vérifiés à la main dans un conteneur, sur `sympy__sympy-13480`. Ce sont
les faits sur lesquels tout le reste repose.

**1. Image, conteneur, `/testbed`.** L'image est un modèle figé ; le
conteneur en est une copie vivante. Le dépôt est toujours dans
`/testbed`. Un conteneur sans processus au premier plan s'arrête
immédiatement : il faut lui donner une commande qui attend. C'est `cat`
(voir l'étape 1.5).

**2. Conda est obligatoire.** Sans activation, `python` vaut **3.11.5**
(l'environnement de base) ; avec `conda activate testbed`, **3.9.20**
pour sympy, **3.10.15** pour xarray. Le dépôt n'est installé que dans
`testbed`. Une commande qui l'oublie échoue sur un `ImportError` qui ne
dit rien de la vraie cause.

```bash
source /opt/miniconda3/bin/activate && conda activate testbed
```

**3. `cat -n | sed -n 'A,Bp'` préserve l'indentation.** Un pipeline
`awk` la détruit. C'est exactement le format que le sujet impose pour
`read_file`.

**4. Le remplacement exact doit exiger une occurrence unique.** Sinon
`edit_file` modifie silencieusement le mauvais endroit.

**5. `git diff` ignore les fichiers nouveaux.** Il faut `git add -A`
avant. Vérifié : sans cela, un fichier créé par l'agent disparaît du
patch.

**6. `run_tests` doit extraire la portion entre les marqueurs.** Mesuré
sur `eval.sh` : sortie brute **9 007 lignes / 356 252 caractères
≈ 119 000 jetons** ; portion entre `>>>>> Start Test Output` et
`>>>>> End Test Output` : **74 lignes / 3 055 caractères ≈ 1 000
jetons**. **Facteur 117**, contre un budget total de 300 000 jetons.
C'est la décision la plus rentable du projet.

**7. Modifier les tests est inutile.** Le `eval_script` restaure le
fichier de tests avec `git checkout` avant *et* après. L'agent ne peut
réussir qu'en réparant réellement le code source.

**8. La commande de test change selon le dépôt.** sympy utilise
`bin/test -C --verbose`, xarray utilise `pytest -rA`. **Ne jamais coder
la commande de test en dur** : exécuter le `eval_script` fourni dans
`task.json`. Les marqueurs, eux, sont identiques partout.

---

## Partie B — Les décisions d'architecture

### B.1 Où placer la sandbox et le serveur MCP

Le sujet (V.4) autorise deux approches : *(a)* la sandbox dans le
conteneur, *(b)* la sandbox sur l'hôte avec des outils MCP qui
atteignent le conteneur.

Quatre combinaisons possibles, classées sur trois critères :

| | Sandbox | Serveur MCP | Sécurité | Cohérence | Simplicité |
|---|---|---|---|---|---|
| **①** | hôte | hôte | 🥉 | 🥇 | 🥇 |
| **②** | hôte | conteneur | 🥈 | 🥈 | 🥈 |
| **③** | conteneur | conteneur | 🥇 | 🥉 | 🥉 |
| ④ | conteneur | hôte | — | incohérent | — |

**Choix : ①**, sandbox et serveur MCP sur l'hôte, les outils atteignant
le conteneur par `docker exec`.

**L'argument décisif est la parité du code testé.** Le correcteur teste
les outils en mode local (`TESTBED_PATH` sur un dépôt accessible) ;
l'agent les utilise en mode Docker. Avec un seul corps par outil, ce que
le correcteur valide est littéralement ce qui tourne. Avec deux
implémentations, on peut passer le test isolé et échouer en production,
et ne s'en apercevoir qu'en relisant un journal à la trentième
itération.

**Arguments secondaires :**
- Aucune dépendance réseau pendant l'examen. L'option ② exige un
  `pip install fastmcp` dans le conteneur, à chaque tâche.
- Même architecture que MBPP, qui fonctionne déjà.
- Le débogage se fait sur sa propre machine.

**Faiblesse assumée :** l'option ① est 3ᵉ en sécurité. La réponse est
que la sandbox est précisément l'objet que le sujet charge de cette
protection, qu'elle est testée pour ça par `exam_sandbox.sh`, et que les
commandes issues du LLM atterrissent de toute façon dans le conteneur.

**Mesures à l'appui (16 décembre 2026) :**

| Image | env `testbed` | `pip install fastmcp` |
|---|---|---|
| sympy-13480 | Python 3.9.20 | **impossible** (fastmcp exige ≥ 3.10) |
| xarray-4629 | Python 3.10.15 | 7 s |

Dans l'environnement de base de sympy (3.11.5) : 9 s, ~60 paquets,
138 Mo, avec un conflit `pyopenssl` / `cryptography`. L'option ② est
donc praticable mais fragile, et la version de Python y est imposée par
l'image.

### B.2 Qui démarre le serveur MCP, et quand

Confusion fréquente. Il y a **deux situations distinctes** :

| | Qui démarre le serveur | Où est le dépôt | `TESTBED_PATH` |
|---|---|---|---|
| **Test du correcteur** | la moulinette | un dossier sur la machine | ce dossier |
| **Mode agent** | `agent_swebench.py` | dans le conteneur | `/testbed` |

**Aucun conteneur n'est nécessaire pour le test du correcteur.** Le
serveur doit donc savoir lire un dépôt local — c'est non négociable, et
c'est ce qui impose le `LocalRunner`.

La conséquence tient en trois lignes, au démarrage du serveur :

```python
testbed = os.environ.get("TESTBED_PATH", "/testbed")  # defaut : /testbed
container = os.environ.get("AGENT_SMITH_CONTAINER")   # mode agent seulement

runner = (
    DockerManager.use_existing_container(container)
    if container
    else LocalRunner(testbed)
)
```

Il n'existe pas de classe `DockerRunner` : `DockerManager` joue les deux
rôles. `use_existing_container()` renvoie un manager qui utilise un
conteneur démarré par un autre processus (ici `agent_swebench.py`) sans
en être propriétaire : son `stop()` ne fait rien. `LocalRunner` et
`DockerManager` offrent la même méthode `exec_argv()`, c'est ce qui
permet aux neuf outils de ne pas savoir où ils tournent.

**C'est le seul embranchement de toute l'affaire**, et il est au
démarrage, pas dans les neuf outils.

### B.3 Pas de shell pour les outils qui n'en ont pas besoin

Les motifs de recherche et les chemins viennent du LLM. Les passer à
`bash -c` les expose à l'interprétation du shell (`;`, `>`, `$(...)`).
La parade n'est pas de citer correctement, c'est de **ne pas appeler de
shell du tout** : une liste d'arguments n'est jamais réinterprétée.

| Outil | Shell ? | Conda ? |
|---|---|---|
| `read_file`, `list_files`, `search_code`, `search_function_or_class_definition_in_code`, `find_references`, `edit_file`, `get_patch` | **non** | non |
| `run_tests`, `run_command` | **oui**, assumé | oui |

Seuls les deux derniers lancent du Python et ont donc besoin de conda,
qui exige un shell.

#### Pour comprendre depuis la base (note pédagogique)

**1. Un shell, c'est quoi ?** Un traducteur de texte en commandes
(bash, zsh). Il ne fait pas que découper la ligne : il **interprète**
des caractères spéciaux.

| Caractère | Ce que le shell en fait |
|---|---|
| `;` | fin de commande, j'en lance une autre derrière |
| `>` | écris le résultat dans un fichier |
| `$(...)` | exécute l'intérieur et colle le résultat ici |
| `&&`, `\|` | enchaîner, rediriger |

**2. Le problème.** Le texte vient du LLM, que l'on ne contrôle pas
(erreur, ou prompt injection via du texte piégé dans le dépôt). Si on
construit la commande en texte :

```python
subprocess.run(f"grep -rn {motif} /repo", shell=True)
```

- `motif = "def foo"` : tout va bien.
- `motif = "x; rm -rf /repo"` : le shell voit le `;` et lance **deux**
  commandes, la deuxième supprime tout.
- Même sans malveillance : chercher `x > 5` redirigerait la sortie
  vers un fichier nommé `5`.

**3. La fausse solution : bien citer** (`shlex.quote`, guillemets).
Fragile : un seul cas oublié laisse une faille.

**4. La vraie solution : ne pas appeler de shell**, donner une liste.

```python
subprocess.run(["grep", "-rn", motif, "/repo"])   # pas de shell
```

`motif` arrive à `grep` comme **un seul argument, tel quel**. Si
`motif = "x; rm -rf /repo"`, `grep` cherche littéralement cette chaîne.

**5. Comment lancer un programme sans shell ?** Le shell n'est **pas
obligatoire** : c'est un programme parmi d'autres. Linux sait lancer un
programme seul, via l'appel système **`execve`**, qui reçoit :

1. le chemin de l'exécutable (`/usr/bin/grep`) ;
2. **un tableau d'arguments déjà découpé** (`["grep", "-rn", "x", "/repo"]`).

`subprocess.run([...])` transmet la liste presque telle quelle à
`execve`. Personne ne relit le texte : `;`, `>` et `$(...)` deviennent
des caractères ordinaires. Le **découpage est fait par le code Python**,
avant le lancement, pas par un shell.

```python
subprocess.run(["echo", "bonjour; echo piege"])
# -> bonjour; echo piege        (un seul echo)
subprocess.run("echo bonjour; echo piege", shell=True)
# -> bonjour / piege            (deux echo : le shell a coupé au ;)
```

Image : avec shell, on donne **une phrase à un secrétaire** qui
l'interprète et peut en tirer plusieurs ordres ; sans shell, on donne
**une liste découpée à l'avance** que le programme reçoit telle quelle.

**6. Ce qu'on perd sans shell** : `&&`, `;`, `|`, `>`, les jokers
(`*.py` serait cherché littéralement) et `conda activate` (fonction du
shell, pas un programme). C'est exactement pourquoi `run_tests` et
`run_command` gardent un shell : ils ont besoin de
`conda activate testbed && pytest ...`. Pour `run_command`, le shell est
même le but ; le risque est **assumé** et borné par le conteneur Docker
jetable.

**7. `grep` n'est pas magique.** C'est un fichier exécutable ordinaire
(`which grep` donne en général `/usr/bin/grep`), installé avec la
distribution (GNU grep), pas dans le noyau. `bash` est dans la même
situation (`/usr/bin/bash`). Conséquence : `grep` n'existe que **là où il
est installé**. Dans le conteneur SWE-bench, s'il manque, on obtient
`No such file or directory: 'grep'`, sans rapport avec le shell. À
vérifier : `docker exec <conteneur> which grep`.

**Résumé en 3 lignes**

1. Un shell réinterprète le texte (`;`, `>`, `$(...)`), et ce texte vient
   du LLM : risqué.
2. Lire, chercher, éditer n'ont pas besoin de shell : liste d'arguments
   (`execve`), jamais réinterprétée.
3. Seuls `run_tests` et `run_command` gardent un shell (conda l'exige),
   risque assumé et limité par Docker.

### B.4 `stdin` ne doit jamais être hérité

En transport **stdio**, l'entrée standard du serveur MCP *est* le tuyau
JSON-RPC. Un processus enfant lancé sans précaution en hérite, et
`grep` sans fichier en argument lit stdin : il avalerait un message du
protocole. Le client attend alors une réponse qui n'arrivera jamais,
sans aucune trace de la cause.

Vérifié en direct :

```
subprocess.run(["grep", "SECRET"], capture_output=True)
    l'enfant a lu : b'SECRET_PROTOCOLE_MCP\n'
avec input=b""
    l'enfant a lu : b''
```

**Règle : tout `subprocess.run` du projet passe `input=b""`.**

#### Pour comprendre depuis la base (note pédagogique)

**1. Les trois canaux de tout programme.** `stdin` (ce qu'il **lit**,
par défaut le clavier), `stdout` (ce qu'il écrit), `stderr` (ses
erreurs). Ils peuvent être branchés ailleurs : dans `echo salut | grep s`,
la sortie de `echo` devient le `stdin` de `grep`, qui ne voit pas la
différence.

**2. Un programme sans fichier lit `stdin`.** `grep SECRET` sans fichier
ne sait pas où chercher : il lit son `stdin`.

**3. Le `stdin` du serveur MCP n'est pas un clavier.** En transport
stdio, c'est le **tuyau par lequel arrivent les requêtes** de l'agent :

```
Agent ──(JSON-RPC)──▶ stdin du serveur MCP
Agent ◀──(réponses)── stdout du serveur MCP
```

**4. L'héritage, c'est le piège.** Un processus enfant (le `grep` lancé
par `subprocess.run`) hérite **par défaut** des canaux de son parent. Il
reçoit donc le tuyau du protocole. S'il lit `stdin`, il **avale une
requête** destinée au serveur.

**5. Conséquence : un blocage silencieux.** Le serveur ne reçoit jamais
la requête et ne répond pas. Le client attend indéfiniment. **Aucune
erreur, aucune trace** : le pire type de bug.

**6. La solution : `input=b""`.** On donne à l'enfant un `stdin` **à
lui, vide** (zéro octet). Quand `grep` lit, il tombe aussitôt sur une
fin de fichier (EOF), s'arrête proprement et ne touche plus au tuyau.
`grep` sans fichier rend alors simplement un résultat vide.

**7. Pourquoi partout.** On ne peut pas prédire quelle commande lira un
jour `stdin` (`grep`, `cat`, `sed`, `git` sur argument erroné, un test
lancé par `run_tests`). Une règle simple appliquée partout vaut mieux
qu'une analyse au cas par cas où un oubli passe inaperçu.

**Résumé en 3 lignes**

1. `stdin` du serveur MCP = tuyau du protocole, pas un clavier.
2. Un enfant en hérite par défaut et peut avaler un message : blocage
   silencieux.
3. `input=b""` lui donne un `stdin` vide à lui : règle valable pour
   tout `subprocess.run`.

### B.5 Traduction du préfixe `/testbed`

Le LLM voit toujours `/testbed` dans son prompt, dans les deux modes.
L'outil traduit ce préfixe en la valeur réelle de `TESTBED_PATH`.

Sans cela, il faudrait deux prompts différents. Avec, **prompt
identique, code identique**, seule la résolution de chemin diffère — et
elle est centralisée dans une fonction, qui en profite pour normaliser
les `..` et refuser tout ce qui sort du dépôt.

La traduction ne se fait qu'**à l'entrée**. En sortie, les outils
renvoient le vrai chemin (voir **3.1**).

### B.6 Troncature asymétrique

| Famille d'outils | On garde | Pourquoi |
|---|---|---|
| recherche, lecture | le **début** | les premiers résultats sont les plus pertinents |
| `run_tests`, `run_command` | la **fin** | les erreurs et le récapitulatif des tests sont à la fin |

Avec un marqueur chiffré, exigé par le sujet (p. 11) : le LLM doit
savoir qu'il manque quelque chose **et combien**, pour pouvoir affiner
sa requête.

```
[Truncated: showing 50 of 312 lines]
```

### B.7 Exclusions de recherche

`.git`, `.venv` et `__pycache__` sont exclus de toutes les recherches.
Un `grep -rn` dans `.git` renvoie des objets binaires : illisible pour
le LLM, et des milliers de jetons brûlés pour rien.

---

## Partie C — Les micro-étapes

### Vue d'ensemble

```
Phase 1  DockerManager                     [12/12]
Phase 2  Les deux runners                  [3/3]
Phase 3  Les neuf outils                   [5/5]
Phase 4  Le serveur MCP                    [2/2]
Phase 5  L'agent                           [7/7]
Phase 6  Mesure et rapport                 [2/3]
```

---

## Phase 1 — `DockerManager`

Fichier : `src/tools/docker_manager.py`
Dépendances créées : `DockerError` dans `src/core/exceptions.py`,
`CommandResult` dans `src/models/models_private.py`.

### ✅ 1.1 — `run_docker_command()`

**Problème.** Lancer une commande `docker` depuis Python et récupérer sa
sortie, son erreur et son code de retour.

**Alternatives.**

| | Avantages | Inconvénients |
|---|---|---|
| `os.system` | une ligne | ne capture rien, passe par un shell |
| `subprocess.run` avec `shell=True` | commande lisible | **injection shell**, et le LLM fournit des chaînes |
| `subprocess.run` avec une **liste d'arguments** | aucun shell, rien à citer | une liste à construire |
| SDK Python `docker` | API objet | dépendance supplémentaire, et le sujet impose `git -c ... diff` en ligne de commande de toute façon |

**Choix : `subprocess.run` avec une liste d'arguments.** Le noyau reçoit
`argv` tel quel ; aucun caractère n'est réinterprété.

**Points à retenir.**
- `capture_output=True` récupère stdout et stderr.
- `check=False` : on ne veut **pas** d'exception sur un code non nul ; un
  `docker image inspect` qui renvoie 1 est une réponse, pas une panne.
- La sortie est en `bytes` → `.decode("utf-8", errors="replace")`, car
  un dépôt réel contient des fichiers mal encodés.

### ✅ 1.2 — Le modèle `CommandResult`

**Problème.** Renvoyer quatre informations. Un tuple
`(stdout, stderr, code, timed_out)` s'inverse silencieusement à l'appel.

**Choix : un modèle Pydantic**, comme le reste du projet. Noms
explicites, validation, et de la place pour grandir.

```python
class CommandResult(BaseModel):
    """Result of one external command run on the host via subprocess."""

    stdout: str = Field(default="", description="Standard output of the command")
    stderr: str = Field(default="", description="Standard error of the command")
    exit_code: int = Field(default=0, description="Exit status; 0 means success")
    timed_out: bool = Field(default=False, description="Whether the command was killed for exceeding its time")

    @property
    def success(self) -> bool:
        """True when the command finished successfully."""
        return self.exit_code == 0 and not self.timed_out
```

`@property` se lit sans parenthèses : `if result.success:`.

### ✅ 1.3 — Délai et exception métier

**Problème.** Une commande peut ne jamais rendre la main (un `pull` sur
un réseau mort), et `docker` peut ne pas être installé.

**Choix.**
- `docker` absent → **lever** `DockerError`, avec `raise ... from err`
  pour conserver la cause. Le code appelant n'y peut rien : c'est un
  problème d'installation.
- Délai dépassé → **renvoyer** un `CommandResult` avec `timed_out=True`
  et `exit_code=124`. L'appelant doit pouvoir décider quoi en faire.

**La règle générale, qui vaut pour tout le projet :**

> On **lève** pour ce que l'appelant ne peut pas réparer.
> On **renvoie** une valeur pour ce dont l'appelant doit décider.

Le `124` est la convention POSIX pour « tué par dépassement de temps ».

### ✅ 1.4 — `__init__` et `ensure_image()`

**Problème.** Nommer le conteneur, et s'assurer que l'image est là.

**Pourquoi `os.getpid()` dans le nom.** Deux noms identiques déclenchent
`Conflict. The container name "/x" is already in use.` Trois cas :
deux terminaux ouverts en développement, un benchmark lancé en parallèle
par le shell (`&`), et un conteneur resté d'un run précédent, qui ferait
échouer le run **suivant**.

```python
self.container_name = f"agent_smith_{instance_id}_{os.getpid()}"
```

Bonus : le pid dans `docker ps` dit quel processus a créé quel
conteneur.

Limite à connaître : le pid ne protège que du parallélisme
**inter-processus**. En asynchrone dans un seul processus, il faudrait
un `uuid4()`. L'architecture du projet ne produit que le premier cas.

**`ensure_image()`** : `docker image inspect` ; si échec, `docker pull`
avec un délai long (une image fait plusieurs gigaoctets) ; si le pull
échoue, `DockerError`.

### ✅ 1.5 — `start`, `stop`, `__enter__`, `__exit__`

**Problème.** Un conteneur appartient au démon Docker, pas au processus
Python. Il **survit** à un agent qui meurt sans nettoyer. Et le sujet
(V.4) rend ce nettoyage obligatoire.

**Choix.** Faire de `DockerManager` un gestionnaire de contexte :

```python
with DockerManager(image, instance_id) as docker:
    ...
# le conteneur est supprime ici, QUOI QU'IL SE SOIT PASSE
```

Python garantit l'appel de `__exit__` à la sortie normale, sur
exception, sur `return`, et sur le `SystemExit` que lève
`src/core/shutdown.py` quand la moulinette envoie `SIGTERM`.

**Détails importants :**
- `docker run --rm --interactive --name <nom> <image> cat` : `cat` garde
  le conteneur en vie tant que l'agent est vivant (voir ci-dessous).
- Sans `--detach`, Docker ne dit pas quand le conteneur est prêt : c'est
  le rôle de `wait_until_ready()` (voir ci-dessous).
- `stop()` **ne lève jamais**. Elle journalise. Une erreur de nettoyage
  ne doit pas masquer l'erreur d'origine qui a provoqué la sortie.
- `__exit__` renvoie `None`, donc l'exception poursuit sa route : on
  nettoie, on n'avale pas l'erreur.

**Le cas `kill -9` (`SIGKILL`).**

*Problème.* Rien ne peut intercepter `SIGKILL` : l'agent meurt sur le
coup et `__exit__` ne s'exécute pas. Avant, le conteneur tournait sur
`tail -f /dev/null`, qui ne se termine jamais. Il restait donc allumé
après la mort de l'agent.

*Solution.* Le conteneur s'arrête de lui-même. `cat` lit une entrée que
l'agent garde ouverte. Quand l'agent meurt, même par `kill -9`, Linux
ferme cette entrée :

```
agent tué ──▶ entrée fermée ──▶ cat se termine ──▶ conteneur arrêté
                                               ──▶ supprimé (--rm)
```

`stop()` reste le nettoyage normal ; `cat` et `--rm` sont le filet de
sécurité. Explication complète : `GESTION_DES_ARRETS.md`, section 4.

**Les trois fonctions qui tiennent la ligne.** Le lien entre l'agent et
le conteneur ressemble à un appel téléphonique :

| Fonction | Rôle | Appelée par |
|---|---|---|
| `open_docker_client()` | passer l'appel | `start()` |
| `wait_until_ready()` | « allô, tu es là ? » | `start()` |
| `_close_client()` | raccrocher | `stop()` |

**`open_docker_client()` : passer l'appel.**

*Problème.* `run_docker_command()` attend la fin de la commande. Or
`docker run … cat` dure aussi longtemps que le conteneur : l'agent
resterait bloqué.

*Solution.* `subprocess.Popen` lance la commande et rend la main tout de
suite. `start()` range le processus dans `self._client`, ce qui garde la
ligne ouverte pendant toute la tâche.

| Paramètre | Rôle |
|---|---|
| `stdin=PIPE` | la ligne vers le conteneur ; si elle se ferme, `cat` s'arrête |
| `stdout=PIPE` | la ligne de retour, pour recevoir `ready` |
| `stderr=PIPE` | le message d'erreur, si `docker run` échoue |
| `bufsize=0` | envoie les messages tout de suite |
| `start_new_session=True` | met `docker run` dans un autre groupe de processus : Ctrl+C et les signaux de la moulinette ne le touchent pas |

**`wait_until_ready()` : « allô, tu es là ? »**

*Problème.* `Popen` n'attend pas : le conteneur n'est peut-être pas
encore démarré, et une commande lancée trop tôt échouerait.

*Solution.* `cat` répète tout ce qu'il reçoit. L'agent envoie `ready` et
attend de le voir revenir :

| Ce qui se passe | Signification | Résultat |
|---|---|---|
| `ready` revient | le conteneur est prêt | succès |
| rien au bout de 120 s | le conteneur ne répond pas | erreur « no answer » |
| la ligne se ferme sans réponse | `docker run` a échoué | erreur, avec le message de Docker |

L'attente passe par `select.select()`, qui accepte un délai. Un `read()`
seul attendrait sans limite.

**`_close_client()` : raccrocher.**

`stop()` l'appelle juste après `docker rm`. Elle ferme la ligne, puis
laisse 1 s à `docker run` pour se terminer. Au-delà, elle écrit un
avertissement et continue : `docker run` finira tout seul.

*Pourquoi raccrocher, si `docker rm` a déjà supprimé le conteneur ?* Pour
un arrêt **pendant le démarrage** : `docker rm` peut passer avant que le
conteneur existe.

```
SIGTERM ──▶ docker rm : rien à supprimer ──▶ la ligne est fermée
        ──▶ docker run crée quand même le conteneur
        ──▶ cat s'arrête aussitôt ──▶ conteneur supprimé (--rm)
```

C'est pour cela qu'on ne tue jamais `docker run` : il doit pouvoir finir
ce travail.

### ✅ 1.6 et 1.7 — `exec_shell()` et son délai

**Problème.** Lancer une commande *dans* le conteneur, avec conda actif,
et pouvoir la tuer.

**Le piège, démontré en direct.** `docker exec` n'exécute rien :
c'est un **client** qui transmet la demande au démon. Tuer le client
côté hôte ne tue pas le processus dans le conteneur.

```
timeout cote hote a 3 s :
   run_docker_command est revenu en 3.0s, timed_out=True   <- cote hote, OK
   ps dans le conteneur : 7  00:04  sleep 60               <- toujours vivant
                          7  00:08  sleep 60               <- 4 s plus tard
```

**Choix : un `timeout` *dans* le conteneur**, l'utilitaire Unix, qui tue
le vrai processus. Le délai côté hôte reste comme filet de dernier
recours.

**Pourquoi garder le filet alors ?** Trois cas :
1. les commandes sans timeout interne possible (`pull`, `rm`,
   `inspect`) — c'est leur seule protection ;
2. le démon qui ne répond plus ;
3. un processus que `timeout` n'arrive pas à tuer.

Le cas 3 a été vérifié : avec `trap '' TERM`, `timeout 2s` seul laisse
le client pendu jusqu'aux 10 s de l'hôte. Avec `timeout -k 2s 2s`, mort
en 4,1 s avec le code **137**.

**D'où les constantes :**

```python
SIGKILL_EXIT_CODE = 137          # 128 + 9, convention Unix "tue par le signal 9"
TIMEOUT_EXIT_CODES = (124, 137)  # poliment (SIGTERM) ou de force
SIGKILL_GRACE_SECONDS = 5        # le "-k 5s"
DOCKER_CLIENT_GRACE_SECONDS = 15.0
```

**La chronologie, pour `inner_timeout=30` :**

```
t=0s   ──▶ la commande demarre
t=30s  ──▶ `timeout` envoie SIGTERM        (le "30s")
t=35s  ──▶ `timeout` envoie SIGKILL        (le "-k 5s")
t=50s  ──▶ l'hote abandonne                (le filet, +15s)
```

`host_timeout = 30 + 5 + 15 = 50`. L'hôte doit se réveiller **en
dernier**, sinon il coupe la ligne pendant que le conteneur fait le
ménage, et on retombe sur le processus orphelin.

**Limite assumée :** `timeout` ne tue que son enfant direct. `pytest`
lance des petits-enfants, qui peuvent survivre. L'architecture le
neutralise : `stop()` fait `docker rm --force`, et tout ce qui vit dans
le conteneur disparaît avec lui. Les survivants sont bornés à la durée
d'une tâche.

**Vérifié :** `sleep 60` avec `inner_timeout=3` → 3,1 s, code 124,
`timed_out=True`, sortie partielle `'debut'` conservée, et le `sleep`
disparu du conteneur.

#### Synthèse : quelle méthode, et quel délai ?

**Les noms.** `exec_shell()` passe par `bash -c` dans le conteneur ;
`exec_argv()` (étape 1.9) n'utilise aucun shell. Le nom dit lequel des
deux est appelé.

| Avant | Après | Pourquoi |
|---|---|---|
| `exec()` | `exec_shell()` | distinguer de `exec_argv()` |
| paramètre `timeout` | `inner_timeout` | dit que le délai s'applique **dans** le conteneur |
| `inner` (deux sens) | `shell_script`, puis `timed_script` | un nom par étape : la commande, puis la commande enveloppée par `timeout` |
| `client_timeout` | `host_timeout` | le délai de l'hôte, par opposition à celui du conteneur |
| `DEFAULT_DOCKER_TIMEOUT_SECONDS` | `DEFAULT_HOST_TIMEOUT_SECONDS` | il sert aussi à `run_docker_command`, pas seulement à `exec` |

**Choisir la méthode : deux questions.**
1. La commande a-t-elle besoin de **conda** (elle lance du Python ou
   le code du dépôt) ? Conda s'active avec `source … && conda activate`,
   ce que seul un shell sait lire.
2. Contient-elle du vocabulaire de **shell** (`&&`, `|`, `>`) ?

Oui à l'une des deux : `exec_shell()`. Sinon : `exec_argv()`.

| Commande | Vocabulaire de shell | Conda | Méthode |
|---|---|---|---|
| `run_tests` (`bash /tmp/eval.sh 2>&1`) | `2>&1` | non, le script l'active | `exec_shell(use_conda=False)` |
| `get_patch` (`git add -A && git … diff HEAD`) | `&&` | non, git n'en a pas besoin | `exec_shell(use_conda=False)` |
| `run_command` (`python -c …` du LLM) | aucun | **oui**, rien d'autre ne l'active | `exec_shell` |
| `grep`, `cat`, `ls`, `sed` | aucun | non | `exec_argv` |

Deux lignes demandent une explication.

**`run_tests` a besoin du shell pour sa redirection, pas pour un `&&`.**
Le `eval_script` écrit ses marqueurs avec `:`, la commande « ne rien
faire », qui n'affiche rien : ils n'apparaissent que dans la trace que
`set -x` envoie sur **stderr**, alors que les tests écrivent sur
stdout. Sans `2>&1`, on ne trouve jamais les marqueurs. Détail et
mesures en 3.5.

**`run_tests` n'a pas besoin de conda** : le script l'active lui-même
dans ses premières lignes (`source /opt/miniconda3/bin/activate`, puis
`conda activate`), vérifié dans `swebench/harness/test_spec/python.py`.
Le préfixe `CONDA_ACTIVATE` devrait en plus réussir *avant* que bash ne
lise le script, alors que c'est précisément ce dont le script
s'occupe.

**`run_command` est donc le seul à avoir besoin de conda** : le LLM y
lance du Python sans script pour préparer l'environnement — c'est le
risque ③ de la partie D.

`use_conda=False` ne retire que le préfixe `CONDA_ACTIVATE` : le shell
reste là, pour le `&&` ou la redirection.

**Les deux délais.**

| | Où il s'applique | Ce qu'il tue |
|---|---|---|
| `inner_timeout` | dans le conteneur, par l'utilitaire `timeout` | le vrai processus |
| `host_timeout` | sur l'hôte, calculé : `inner_timeout + 5 + 15` | le client `docker`, **pas** le processus du conteneur |

`inner_timeout=None` ne veut pas dire « sans limite » : il reste le
délai de l'hôte (120 s), qui laisse le processus vivant dans le
conteneur. **Règle : toujours passer un `inner_timeout`**, `get_patch`
compris (30 s suffisent en général). Git peut être borné comme toute
autre commande du conteneur.

**Ce qu'un `inner_timeout` ne peut pas borner** : les commandes qui
ne tournent pas dans le conteneur, mais sur l'hôte, via
`run_docker_command()`.

| Commande | Protection |
|---|---|
| `docker pull`, `run`, `rm`, `image inspect` | délai de l'hôte seulement |
| `docker cp` (le futur `copy_in`) | délai de l'hôte seulement |

**Pourquoi l'hôte attend 20 s de plus que le conteneur.**

Trois acteurs, trois rôles :

| Acteur | Où | Rôle |
|---|---|---|
| `timeout` | dans le conteneur | envoie SIGTERM à 30 s, puis SIGKILL à 35 s |
| client `docker` | sur l'hôte | relaie la sortie et le **code de sortie** (124 ou 137) |
| Python (`subprocess.run`) | sur l'hôte | attend le client, puis construit le `CommandResult` |

Le client n'écrit pas le `CommandResult` : il transmet seulement la
sortie et le code. C'est Python qui construit le résultat, **après** le
retour du client.

```
t=0s   la commande démarre
t=30s  timeout envoie SIGTERM        ┐
t=35s  timeout envoie SIGKILL        ├─ dans le conteneur
t=35s+ le client reçoit le code      ┘  (124 ou 137) et se termine
t=50s  Python abandonne le client    <- dernier recours
```

Si l'hôte attendait seulement 30 s, Python tuerait le client **en même
temps** que `timeout` envoie SIGTERM : on perdrait le code 124/137 (donc
`timed_out` resterait faux) et le processus resterait vivant dans le
conteneur. Les 5 s du SIGKILL plus 15 s de marge garantissent que le
client a fini avant que Python ne l'arrête.

Dans le code, tout est dans `exec_shell()` : le préfixe `timeout -k …`
(délai du conteneur), la somme `inner_timeout + 5 + 15` (délai de
l'hôte), puis `result.exit_code in TIMEOUT_EXIT_CODES` (lecture du code).

---

### ✅ 1.8 — Ajouter `input=b""`

**Problème.** Voir **B.4**. Le risque est faible pour `docker exec` sans
`-i`, mais **certain** pour le `LocalRunner`, qui lancera `grep` et
`cat` directement.

**À écrire.** Dans `run_docker_command`, une ligne dans l'appel :

```python
        completed = subprocess.run(
            ["docker", *args],
            capture_output=True,
            check=False,
            timeout=timeout,
            input=b"",          # <-- stdin du serveur MCP = tuyau JSON-RPC
        )
```

**Où elle a fini.** Pas dans `run_docker_command` : l'extraction de
`run_subprocess()` (voir **2.1**) a eu lieu entre-temps, et la ligne
est dans `src/tools/process.py`, écrite une seule fois pour les deux
modes. Couverte par
`tests/test_process.py::test_stdin_is_closed_so_a_reader_gets_eof` et
`tests/test_local_runner.py::test_exec_shell_inherits_no_stdin`, qui
vérifient qu'un `cat` reçoit une fin de fichier au lieu d'attendre.

**Vérification.**

```bash
uv run flake8 src/tools/process.py && uv run mypy src/tools/process.py
```

### ✅ 1.9 — Ajouter `exec_argv()`

**Problème.** Voir **B.3**. Sept outils sur neuf n'ont besoin ni de
shell ni de conda.

**Alternatives.**

| | Avantages | Inconvénients |
|---|---|---|
| Un seul `exec_shell()` qui accepte `str` ou `list[str]` | une méthode | le type de retour dépend du type d'entrée, mypy râle, lecture ambiguë |
| **Deux méthodes** `exec_shell()` et `exec_argv()` | explicite, chacune simple | une méthode de plus |

**Choix : deux méthodes.** Le nom dit lequel passe par un shell.

**À écrire.**

```python
    def exec_argv(
        self,
        argv: list[str],
        workdir: str = TESTBED_PATH,
        inner_timeout: float | None = None,
    ) -> CommandResult:
        """Run a command inside the container without any shell.

        The arguments are passed to the kernel as they are, so a
        pattern or a path coming from the LLM is never read as shell
        syntax. Use exec_shell() instead for the two tools that need the
        conda environment, which only a shell can activate.

        Args:
            argv: Program and its arguments, already split.
            workdir: Directory to run it from.
            inner_timeout: Seconds before the command is killed
                INSIDE the container. None lets it run until the host
                backstop.

        Returns:
            The command's output, exit status and timeout flag.

        Raises:
            DockerError: If the container was never started.
        """
```

Le corps suit `exec_shell()` de près :
1. garde `if not self._started` → `DockerError` ;
2. si `inner_timeout` n'est pas `None`, préfixer la liste par
   `["timeout", "-k", f"{SIGKILL_GRACE_SECONDS}s", f"{int(inner_timeout)}s"]`
   — **pas de `shlex.quote` ici**, puisqu'il n'y a pas de shell ;
3. `run_docker_command(["exec", "--workdir", workdir, self.container_name, *argv], timeout=host_timeout)` ;
4. mapper `TIMEOUT_EXIT_CODES` vers `timed_out`.

**Vérification.**

```bash
uv run python -c "
from src.tools.docker_manager import DockerManager
IMG = 'swebench/sweb.eval.x86_64.sympy_1776_sympy-13480:latest'
with DockerManager(IMG, 'test') as d:
    r = d.exec_argv(['grep', '-rn', 'cotm', '--include=*.py', '/testbed'])
    print(r.exit_code, r.stdout.strip()[:120])
    r = d.exec_argv(['sleep', '60'], inner_timeout=3)
    print('timeout:', r.exit_code, r.timed_out)
"
```

### ✅ 1.10 — `copy_in()`

**Problème.** Le `eval_script` arrive dans `task.json` sous forme de
**texte**. `bash` a besoin d'un **fichier**.

**Alternatives.**

| | Avantages | Inconvénients |
|---|---|---|
| `docker cp` | simple, une commande | passe par le disque de l'hôte |
| Rediriger du texte dans `bash -c "cat > fichier"` | pas de fichier temporaire | problème de citation sur un script entier |
| SDK Docker `put_archive` | pas de citation du tout | dépendance supplémentaire |

**Choix : `docker cp`**, pour rester cohérent avec le reste (aucune
dépendance, tout en ligne de commande).

**À écrire.**

```python
    def copy_in(self, host_path: Path, container_path: str) -> None:
```

Corps : `run_docker_command(["cp", str(host_path), f"{self.container_name}:{container_path}"])`,
puis `DockerError` si échec.

**Deux questions à se poser, dont les réponses découlent de 1.3 :**
- Lever ou renvoyer ? → **lever**. Si la copie échoue, l'appelant ne
  peut rien faire d'utile, et la suite (exécuter le script) est
  impossible.
- Faut-il une garde `if not self._started` ? → **oui**, `docker cp` sur
  un conteneur inexistant donne une erreur Docker obscure ; autant
  donner un message qui dit quoi faire.

Importer `from pathlib import Path`.

### ✅ 1.11 — Passer les échecs en `logger.debug`

**Problème.** `run_docker_command` journalise en `WARNING` tout code de
retour non nul. Or la plupart sont **normaux** : un `grep` sans
résultat, un `image inspect` sur une image absente, un timeout attendu.
Observé lors des tests : quatre `WARNING` dont trois parfaitement
sains. Sur 30 itérations, les journaux deviennent illisibles.

**Choix.** `logger.debug` pour un code non nul ordinaire ;
`logger.error` reste pour le timeout et `logger.warning` pour le pull.

### ✅ 1.12 — Tests unitaires

**Problème.** Le dépôt a une CI GitHub, qui **n'a pas de démon Docker**.
Les tests ne peuvent pas lancer de conteneur.

**Choix.** Remplacer `run_docker_command` par une fausse fonction
(`monkeypatch`) et vérifier la **logique**, pas Docker :

| À vérifier | Attendu |
|---|---|
| la commande construite par `exec_shell()` | contient `CONDA_ACTIVATE`, le bon `--workdir`, le bon nom |
| `use_conda=False` | ne contient pas `CONDA_ACTIVATE` |
| `exec_argv()` | ne contient ni `bash` ni `-c` |
| `exec_shell()` avant `start()` | lève `DockerError` |
| `exit_code=137` | donne `timed_out=True` |
| `stop()` jamais démarré | ne fait rien, ne lève pas |
| double `start()` | une seule création |
| `ensure_image()` avec pull en échec | lève `DockerError` |

Fichier : `tests/test_docker_manager.py`, sur le modèle des 14 fichiers
de tests existants.

---

## Phase 2 — Les deux runners

### ✅ 2.1 — Extraire l'interface commune

**Problème.** Les outils doivent fonctionner dans deux mondes : le
dépôt local (test du correcteur) et le conteneur (mode agent). Voir
**B.2**.

**Alternatives.**

| | Avantages | Inconvénients |
|---|---|---|
| **A.** Un `if` dans chaque outil | aucun code nouveau | neuf outils doublés, neuf fois le risque de divergence |
| **B.** Deux classes avec la même méthode `exec_argv()` | un seul corps par outil | une classe de plus |
| **C.** Une fonction `_run()` avec un `if` au-dedans | la plus courte | mélange deux responsabilités |

**Choix : B**, deux classes — `DockerManager` (déjà écrit) et
`LocalRunner`. L'argument est celui de **B.1** : un seul corps par outil
garantit que ce que le correcteur valide est ce qui tourne.

C est une variante défendable et plus courte ; B a l'avantage que
`DockerManager` porte déjà tout le cycle de vie du conteneur, qui n'a
aucun sens en local.

**Ce qui a changé à l'écriture.** Deux décisions prises en cours de
route, qui complètent le choix B sans le contredire.

*Un socle commun, finalement.* `LocalRunner` recopiait presque
entièrement le corps de `run_docker_command` : `subprocess.run`, la
récupération des sorties partielles, le code 124, le drapeau
`timed_out`. Ces lignes n'encodent pas du texte mais des
**conventions**, qui doivent rester identiques dans les deux modes,
sinon un outil ne se comporte pas pareil selon l'environnement — ce
que **B.1** cherche précisément à éviter. D'où `run_subprocess()` dans
`src/tools/process.py` : un emprunt à l'option C, mais pour la seule
couche basse. Les deux appelants se réduisent à une ligne, et
`FileNotFoundError` reste hors de la fonction partagée, puisque c'est
la seule chose qui diffère vraiment (client `docker` absent contre
exécutable introuvable). Effet de bord utile : le `input=b""` de
l'étape **1.8** n'est écrit qu'une fois, pour les deux modes.

*Pas de `Protocol`, ni d'ABC.* Une ABC obligerait `DockerManager` —
déjà écrit et testé — à hériter d'une base dont il ne partage aucune
implémentation. Un `Protocol` évite ce couplage, mais son seul gain
réel sur une annotation `DockerManager | LocalRunner` est d'épargner
un import inoffensif. Ce que coûte vraiment la divergence, c'est un
paramètre renommé d'un seul côté : les outils appellent par mot-clé,
et `inner_timeout=` ne pardonne pas. Ce risque est couvert par un test
d'introspection,
`test_both_runners_accept_the_same_keyword_arguments`, qui compare les
noms de paramètres des deux classes. Une assertion contre un fichier.
Le `Protocol` reste disponible le jour où un troisième backend
apparaîtrait.

*Au passage*, `container_timeout` est devenu `inner_timeout` : le nom
devait cesser de parler de conteneur dès lors que `LocalRunner`
l'emploie, et il fait maintenant la paire avec le `host_timeout`
calculé dans `exec_shell()`.

### ✅ 2.2 — `LocalRunner`

**À écrire.** Fichier `src/tools/local_runner.py`, ~30 lignes.

```python
class LocalRunner:
    """Run commands on the host, against a repository on disk.

    Mirrors DockerManager's exec_argv() so that the tools do not need
    to know which of the two they were given. Used when the grader
    tests the MCP server in isolation, with TESTBED_PATH pointing at a
    plain directory and no container anywhere.
    """

    def __init__(self, testbed_path: str) -> None: ...

    def exec_argv(
        self,
        argv: list[str],
        workdir: str | None = None,
        inner_timeout: float | None = None,
    ) -> CommandResult: ...
```

Corps : `subprocess.run(argv, cwd=workdir or self.testbed_path,
capture_output=True, check=False, timeout=inner_timeout,
input=b"")`, enveloppé
dans le même `try/except TimeoutExpired` que `run_docker_command`.

**Attention :** `input=b""` est ici **indispensable**, pas optionnel.
C'est le cas où un `grep` sans fichier mangerait un message JSON-RPC.

**Faut-il aussi un `exec_shell()` avec shell ?** Oui, pour `run_tests` et
`run_command`. En local il n'y a pas de conda à activer : `bash -c
<commande>` suffit. Signature identique à celle de `DockerManager.exec_shell`,
le paramètre `use_conda` étant simplement ignoré.

### ✅ 2.3 — `resolve_path()`

**Problème.** Voir **B.5**. Trois choses à faire en une fonction :
traduire `/testbed`, normaliser les `..`, refuser ce qui sort du dépôt.

**À écrire.** Dans `src/tools/paths.py` :

```python
def resolve_path(filepath: str, testbed_path: str) -> str:
    """Map a path the LLM gave onto the real repository root.

    The prompt always shows /testbed, in both modes; here that prefix
    becomes the value of TESTBED_PATH. The result is normalised and
    checked to be inside the repository, so '../../etc/passwd' is
    refused rather than read.

    Raises:
        ToolError: If the path escapes the repository.
    """
```

Marche à suivre :
1. si `filepath` commence par `/testbed`, remplacer ce préfixe par
   `testbed_path` ;
2. sinon, joindre à `testbed_path` (un chemin relatif est relatif au
   dépôt) ;
3. `os.path.normpath` pour résoudre les `..` ;
4. si le résultat ne commence pas par `testbed_path`, lever.

**Attention au piège du préfixe.** `/testbed_autre` commence par
`/testbed` sans être dedans. Comparer sur `testbed_path + os.sep`, ou
utiliser `Path.is_relative_to()`.

**Vérification.** Des tests unitaires purs, sans Docker ni fichiers :

| Entrée | Attendu |
|---|---|
| `/testbed/src/a.py` | `<testbed>/src/a.py` |
| `src/a.py` | `<testbed>/src/a.py` |
| `/testbed/../etc/passwd` | **refusé** |
| `../../etc/passwd` | **refusé** |
| `/etc/passwd` | **refusé** |

---

## Phase 3 — Les neuf outils

Fichiers : `src/tools/swebench_tools.py` (ou découpé en `file_tools.py`,
`search_tools.py`, `execution_tools.py` si ça dépasse ~300 lignes).

**Principe commun.** Chaque outil reçoit le runner et renvoie une
**chaîne**. Pas de dictionnaire, pas de modèle : le pont MCP sérialise
en JSON, et le LLM lit du texte. C'est la même convention que
`src/tools/mbpp_tools.py`.

### ✅ 3.1 — Le socle commun

**Problème.** Les neuf outils partagent trois comportements : la
troncature, le format des erreurs, et les exclusions de recherche.
Les écrire neuf fois, c'est neuf occasions de diverger.

**À écrire.**

```python
#: Searching inside these is noise: binary objects, vendored code and
#: compiled bytecode, none of which the LLM can act on.
EXCLUDED_DIRS = (".git", ".venv", "__pycache__")

def truncate(text: str, max_lines: int, keep: str = "head") -> str:
    """Cut a long output down, saying how much was left out.

    The LLM must know that something is missing and how much, so that
    it can narrow its request instead of reasoning on a silent partial
    answer.

    Args:
        text: The full output.
        max_lines: How many lines to keep.
        keep: "head" for search and read tools, "tail" for command and
            test output, where the errors and the summary are.
    """
```

Le marqueur : `[Truncated: showing {kept} of {total} lines]`.

**Combien de lignes ?** Deux repères issus des mesures : le budget total
est de 300 000 jetons, et une ligne de code fait environ 15 jetons.
Un plafond de **200 lignes** par observation laisse environ 3 000 jetons
par tour, soit 90 000 sur 30 tours — un tiers du budget. Raisonnable.
`run_tests` mérite un plafond plus large (la portion entre marqueurs ne
faisait que 74 lignes sur la tâche sympy).

**Les chemins renvoyés sont les vrais.** `resolve_path` traduit
`/testbed` vers la racine réelle, à l'entrée. À la sortie, rien n'est
traduit : les outils rendent le chemin tel que `grep` ou `find` le
donne.

| | Racine réelle | Chemin renvoyé |
|---|---|---|
| Mode agent (Docker) | `/testbed` | `/testbed/src/mail.py` |
| Test du correcteur | `/un/dossier` | `/un/dossier/src/mail.py` |

*Pourquoi.* Le sujet impose à `search_code` un format à **chemin
absolu** (`/absolute/path_to_file.py:<line_number> <line_content>`,
V.5.2), et les outils sont testés indépendamment (V.5). Un chemin
absolu doit désigner un fichier qui existe : le correcteur peut le
comparer au sien, ou l'ouvrir.

*Qui est concerné.* Les trois outils de recherche de **3.3** et
`list_files` de **3.2**, c'est-à-dire tout ce qui renvoie des chemins.
`read_file` ne renvoie que des numéros et du contenu.

*Un chemin renvoyé peut être redonné à un outil.* `resolve_path`
accepte trois formes : `/testbed/src/a.py`, `src/a.py`, et le vrai
chemin.

*La racine est nettoyée au démarrage du serveur*, par
`os.path.abspath(TESTBED_PATH)`. Les outils comparent les chemins comme
du texte : avec `/un//dossier`, `find_references` ne reconnaissait plus
la définition à retirer.

**Ce qui a été retiré : `to_prompt_path`.** Une première version
retraduisait les chemins en `/testbed` à la sortie. Trois raisons
l'avaient motivée, et aucune ne tient :

1. *la capture de la p. 7 montre `/testbed/src/mail.py:65`* : elle
   montre l'agent au travail, dont le dépôt est dans `/testbed` ;
2. *le prompt se contredirait* : pas en mode agent, où la vraie racine
   est déjà `/testbed`. Et dans le test du correcteur, aucun modèle ne
   lit les réponses ;
3. *l'arborescence du correcteur fuirait* : c'est lui qui la donne,
   dans `TESTBED_PATH`.

La fonction ne changeait donc rien en mode agent, et renvoyait des
chemins inexistants en mode local. Vérifié sur un conteneur sympy :
avec et sans elle, cinq appels donnent des réponses identiques.

**Ce qui a changé à l'écriture.** Le socle est devenu un paquet,
`src/tools/swebench_tools/`, un module par famille d'outils du sujet.
`truncate` et `EXCLUDED_DIRS` vivent dans `common.py`, la traduction
de chemin dans `paths.py` : les exclusions sont du socle,
et les laisser dans `file_tools.py` aurait obligé `search_tools.py` à
en dépendre sans raison.

`PROMPT_ROOT` doit être **absolu** (`"/testbed"`, pas `"testbed/"`) :
écrite en relatif, la constante fait refuser *tout* chemin en mode
local. Un commentaire `#:` le dit au-dessus d'elle.

### ✅ 3.2 — `read_file` et `list_files`

**`read_file(filepath, start_line, end_line)`**

Format imposé par le sujet : `<n>: <contenu>`.

**Problème.** Préserver l'indentation. Un pipeline `awk` la détruit
(vérifié en Phase 0) — et une indentation fausse rend le code Python
illisible pour le LLM, qui proposera des `edit_file` qui échoueront.

**Choix : `sed -n 'A,Bp'` seul, et la numérotation en Python.**

```python
result = runner.exec_argv(
    ["sed", "-n", f"{start_line},{end_line}p", resolved_path]
)
numbered = [
    f"{start_line + offset}: {line}"
    for offset, line in enumerate(result.stdout.splitlines())
]
```

*Pourquoi pas `cat -n`, finalement.* L'hypothèse de départ était juste
mais incomplète : ce qui détruisait l'indentation, c'était le
**découpage en champs d'`awk`**, pas l'absence de `cat -n`. Or `sed`
est un filtre de lignes pur, il ne touche jamais au contenu — **seul,
il préserve déjà tout**. Mesuré sur un fichier indenté :
`sed -n '2,4p'` rend `    if x:` intact.

Une fois ce constat fait, `cat -n` ne laissait que des inconvénients :

1. *Son format n'est pas celui du sujet.* `cat -n` produit
   `␣␣␣␣␣2<TAB>    if x:` — nombre cadré sur six, puis une tabulation.
   Le sujet impose `2:     if x:`. Il aurait fallu redécouper chaque
   ligne pour reformater, c'est-à-dire refaire le geste même qui met
   l'indentation en danger.
2. *Il impose un shell.* Le tube n'existe que dans un shell, donc
   `exec_shell` au lieu d'`exec_argv`, contre **B.3**. Et deux
   `exec_argv` séparés ne peuvent pas se brancher l'un sur l'autre :
   chaque `docker exec` est un processus indépendant.
3. *Il lit tout le fichier* pour le numéroter, avant que `sed` n'en
   garde trois lignes.

La numérotation en Python règle au passage l'inquiétude de départ (les
numéros doivent être ceux du fichier, pas du fragment) : `start_line`
est connu, donc `start_line + offset` est exact par construction, sans
rien lire. Un fichier plus court que la plage demandée se traite tout
seul — `sed` rend moins de lignes, les numéros restent justes.

Garde-fous : refuser `start_line < 1`, refuser `end_line < start_line`,
et plafonner l'étendue à `MAX_LINES_TO_READ` (un
`read_file(f, 1, 100000)` brûlerait le budget). Attention, la plage est
**inclusive** : le compte est `end_line - start_line + 1`, des deux
côtés — la condition et le message d'erreur.

`resolve_path()` est appelé avant toute lecture. Le message d'échec
cite le chemin tel que l'appelant l'a écrit, et ne reprend pas le
`stderr` de `sed`.

**`list_files(directory, pattern)`**

`find <dir> -name <pattern> -type f`, avec les exclusions de 3.1
(`-not -path "*/.git/*"` etc.). Trier la sortie : une liste stable aide
le LLM à comparer deux appels.

**Ce qui a changé à l'écriture.** Les exclusions passent par
`--exclude-dir` / `-not -path`, construites en bouclant sur
`EXCLUDED_DIRS` : ajouter un dossier à la constante suffit, et les
tests qui en dérivent se créent tout seuls.

Deux pièges rencontrés, tous deux sans message d'erreur. Le décalage
d'une ligne : `+1` dans le message mais pas dans la condition, et 201
lignes passaient. Et le `stderr` de `sed` recopié dans le message
d'erreur, avec un chemin que l'appelant n'avait pas écrit. Chacun a son
test.

### ✅ 3.3 — Les trois outils de recherche

Format imposé, identique pour les trois :
`/chemin/absolu.py:<n> <contenu>`

**`search_code(pattern, file_pattern)`**

`grep -rn <pattern> --include=<file_pattern> <testbed>` plus les
exclusions. Noter que `grep -rn` sur un chemin **absolu** produit déjà
des chemins absolus — d'où l'importance de passer `/testbed` et non `.`
(vérifié en Phase 0).

Le format de `grep -rn` est `chemin:n:contenu` (deux-points) ; le sujet
demande `chemin:n contenu` (deux-points puis **espace**). Une
transformation est donc nécessaire — attention, un contenu de ligne peut
lui-même contenir des deux-points : découper sur les **deux premiers**
seulement (`split(":", 2)`).

**« Rien trouvé » n'est pas une erreur.** `grep` renvoie 1 quand il ne
trouve rien. L'outil doit renvoyer un message explicite
(`No match for 'xxx' in ...`), pas lever. C'est exactement la règle
de 1.3.

**`search_function_or_class_definition_in_code(name)`**

**Alternatives.**

| | Avantages | Inconvénients |
|---|---|---|
| un `grep` sur `def`/`class` | simple, rapide, aucune dépendance | rate les assignations, les décorateurs, les définitions sur plusieurs lignes |
| Analyse AST avec `ast` | exact | il faut lire et analyser chaque fichier, donc du Python dans le conteneur |
| `ctags` | outil fait pour ça | pas installé dans les images |

**Choix : `grep` avec un motif étendu.** Le sujet demande « le même
format que `search_code` », ce qui suggère une recherche, pas une
analyse. Motif :
`^[[:space:]]*(async[[:space:]]+)?(def|class)[[:space:]]+<name>\b`,
avec `grep -rnE`.

#### Comprendre le motif, morceau par morceau (note pédagogique)

Le motif est dense parce que **chaque morceau répare une erreur
précise**. Voici, pour chacun, ce qui arrive si on l'enlève. Tout a été
mesuré sur un fichier contenant les cas limites.

| Morceau | Ce qu'il fait | Si on l'enlève |
|---|---|---|
| `^` | le motif doit commencer la ligne | `# def validate commented out` passe pour une définition |
| `[[:space:]]*` | accepte n'importe quelle indentation | toutes les méthodes de classe disparaissent |
| `(async[[:space:]]+)?` | `async` présent ou absent | aucune coroutine n'est trouvée |
| `(def\|class)` | l'un ou l'autre | — (exige `-E`, voir plus bas) |
| `[[:space:]]+` | **au moins un** séparateur | `defvalidate_truc = 1` passe pour une définition |
| `<name>` | le nom cherché | — |
| `\b` | frontière de mot | chercher `validate` ramène `validate_email`, `validate_async`, `validateur`… |

`[[:space:]]` plutôt que `\s` : c'est la classe POSIX, présente dans
toute variante de `grep`, là où `\s` est une extension GNU. Les images
SWE-bench ne sont pas les nôtres, autant ne rien supposer.

**Deux drapeaux indispensables.**

`--extended-regexp` choisit le dialecte. Par défaut, `grep` lit des
expressions rationnelles *basiques*, où `(`, `)` et `|` sont des
caractères **ordinaires** : il chercherait littéralement le texte
`(def|class)`, qui n'existe dans aucun fichier Python.

`-e` dit « ce qui suit est le motif ». Sans lui, un motif commençant
par `-` est pris pour une option : `grep -n -v <fichier>` lit `-v`
comme `--invert-match`. Le `pattern` de `search_code` venant du modèle,
il peut parfaitement valoir `-v` ou `--force`.

**Le danger commun à ces deux drapeaux : l'échec est silencieux.**
Oublier `-E`, ou coller `-e` au motif en un seul argument
(`[f"-e {pattern}"]`), ne provoque ni message ni code d'erreur : `grep`
sort avec le code **1**, qui veut dire « aucune correspondance ». Or
« rien trouvé » est une réponse légitime, que l'outil traduit
fidèlement par « No definition found ». Résultat : plus aucun symbole
n'est jamais trouvé, et rien ne le signale.

D'où un test dédié, qui affirme qu'une recherche connue rend **au moins
deux lignes**. C'est le seul garde-fou possible contre un drapeau
retiré par mégarde.

**Le nom est validé avant d'entrer dans le motif.** `name` y est
interpolé : `name.isidentifier()` garantit qu'il ne contient que
lettres, chiffres et `_` — donc aucun métacaractère. Sans ce contrôle,
`foo.bar` trouverait `fooXbar`, et `a[` ferait sortir `grep` en code 2
avec un message trompeur. Refuser est plus honnête qu'échapper :
l'outil cherche un **nom**, et `ToolError` le dit au modèle, qui se
corrige au tour suivant.

**`find_references(name, filepath, line)`**

Les paramètres `filepath` et `line` servent à désigner **quel** symbole,
quand plusieurs portent le même nom. Une implémentation par `grep` les
ignore largement — c'est acceptable, mais à documenter honnêtement dans
la docstring plutôt qu'à passer sous silence.

Motif : `\b<name>\b`, en excluant la ligne de définition elle-même.

#### Pourquoi `filepath` passe par `resolve_path` (note pédagogique)

Pour retirer la définition du résultat, il faut comparer `filepath` aux
lignes que `grep` a produites. La comparaison se fait sur du texte : les
deux chemins doivent être écrits **exactement** pareil.

```python
definition = resolve_path(filepath, testbed_path)
```

`grep` écrit toujours le vrai chemin. L'appelant, lui, écrit comme il
veut. `resolve_path` ramène toutes les formes à une seule :

| Ce que l'appelant écrit | `definition`, si la racine est `/un/dossier` |
|---|---|
| `src/mail.py` | `/un/dossier/src/mail.py` |
| `/testbed/src/mail.py` | `/un/dossier/src/mail.py` |
| `/testbed/src/../src/mail.py` | `/un/dossier/src/mail.py` |
| `/un/dossier/src/mail.py` | `/un/dossier/src/mail.py` |

Au passage, un chemin hors du dépôt est refusé.

**Le piège.** En mode agent, la racine vaut justement `/testbed` :
comparer directement `/testbed/src/mail.py` aux lignes de `grep`
fonctionne, par coïncidence. En mode local, donc chez la moulinette qui
note, la même comparaison échoue sans message d'erreur, et la
définition reste dans la réponse. C'est pourquoi les tests tournent sur
une racine qui n'est pas `/testbed`.

#### Ce qui a changé à l'écriture (3.3)

**Un assistant commun, `_grep`.** Les trois outils ne diffèrent que par
leur motif : les codes de sortie, le format des lignes et la
troncature vivent en un seul endroit, pour qu'ils ne puissent pas
diverger. Chacun lui passe son `argv`, sa phrase « rien trouvé » et sa
phrase « n'a pas pu chercher ».

**Le filtrage de `find_references` reste chez l'appelant.** Retirer la
définition désignée demandait soit un paramètre de plus à `_grep`, soit
trois lignes dans `find_references` — le même volume. Le choix est le
second : `_grep` est partagé par trois outils, et le faire grossir pour
un seul appelant coûte plus que la petite imprécision que cela laisse
(au-delà de 200 résultats, le marqueur annonce une ligne de plus qu'il
n'en reste). À déplacer dans `_grep` si la troncature devient visible
en phase 6.

**`find_references` garde les définitions homonymes.** Un `def` du même
nom ailleurs est le plus souvent une **surcharge** : si l'on change la
méthode de base, elle casse. C'est la ligne la plus utile de la
réponse, pas du bruit. Seule la définition que l'appelant désigne est
retirée. Les imports sont gardés pour la même raison : un renommage
casse la ligne `from … import …`, et un filtre sur les imports raterait
de toute façon la forme sur plusieurs lignes, où la ligne du nom ne
contient pas le mot `import`.

**Les chaînes et les commentaires sont rendus**, et c'est assumé :
`grep` ne distingue pas le code du texte. Deux tests l'affirment comme
**limite**, pour que l'ajout d'un filtre un jour pose la question au
lieu de se faire en silence.

### ✅ 3.4 — `edit_file`

**C'est l'outil le plus délicat.** Trois exigences :

**① L'occurrence doit être unique.** Si `old_str` apparaît trois fois,
l'outil doit **refuser** et le dire, pas modifier la première. Sinon
l'agent casse silencieusement du code qu'il n'a pas regardé.

**② Il doit signaler les erreurs de syntaxe introduites** (sujet p. 11).
Après l'écriture, lancer un contrôle :

```python
runner.exec_argv(["python", "-c", f"import ast,sys; ast.parse(open({path!r}).read())"])
```

Attention : en mode Docker il faut **conda** pour avoir un Python, donc
`exec_shell()` et non `exec_argv()` pour cette vérification précise. Ou bien
`python3 -m py_compile <fichier>`, disponible hors conda.

Si la syntaxe est cassée, deux options :

| | Avantages | Inconvénients |
|---|---|---|
| Avertir et laisser le fichier modifié | l'agent peut corriger par un second `edit_file` | un fichier cassé reste cassé si l'agent abandonne |
| **Annuler** et renvoyer l'erreur | le dépôt reste toujours valide | l'agent doit tout retaper |

**Choix : avertir et laisser.** C'est ce que fait un éditeur de texte, et
l'agent a besoin de pouvoir réparer en deux temps. Mais le message doit
être sans ambiguïté : `SyntaxError introduced at line N: ...`.

**③ Le contenu ne doit pas passer par un shell.** `new_str` vient du
LLM et contient du code Python : des guillemets, des `$`, des
apostrophes. Trois façons :

| | Avantages | Inconvénients |
|---|---|---|
| `sed -i` | une commande | `old_str` serait traité comme une expression régulière — faux dès qu'il contient un `.` ou un `(` |
| **Lire, remplacer en Python côté hôte, réécrire** | remplacement **littéral**, aucune citation | deux allers-retours vers le conteneur |
| `docker cp` d'un fichier temporaire | propre | un fichier temporaire par édition |

**Choix : lire, remplacer, réécrire.** Lire le fichier avec
`exec_argv(["cat", path])`, faire `content.replace(old, new)` en Python
sur l'hôte — où `str.replace` est **littéral**, jamais une expression
régulière — puis réécrire. Pour la réécriture, `docker cp` d'un fichier
temporaire évite tout problème de citation.

#### Les cinq temps de `edit_file` (note pédagogique)

| # | Temps | Pourquoi |
|---|---|---|
| 1 | `resolve_path(filepath)` | c'est le seul outil qui **écrit** : sans ce contrôle, le modèle écrit hors du dépôt, et en mode local dans le répertoire personnel |
| 2 | `exec_argv(["cat", path])` | lire par le runner, jamais avec `open()` : en mode agent le fichier est dans le conteneur |
| 3 | `content.count(old_str)` | 0 → refuser, >1 → refuser **en disant combien** ; modifier la première occurrence casserait du code jamais regardé |
| 4 | `content.replace(old, new)` | `str.replace` est **littéral** : un `.`, un `(` ou un `\` est cherché tel quel, là où `sed` les lirait comme une expression régulière |
| 5 | contrôle de syntaxe | signaler une erreur introduite (sujet p. 11) |

**L'écriture passe par un dossier temporaire**, pas par un fichier
temporaire :

```python
with tempfile.TemporaryDirectory() as tmp_dir:
    tmp_path = Path(tmp_dir) / Path(real_path).name
    tmp_path.write_text(new_content, encoding="utf-8")
    runner.copy_in(tmp_path, real_path)
```

Trois raisons, toutes mesurées. Le dossier **s'efface tout seul** à la
sortie du `with`, exception comprise — pas de `try/finally`.
`NamedTemporaryFile` crée en **0600**, et `docker cp` recopie le mode de
la source : le fichier du dépôt deviendrait illisible pour les autres,
alors qu'un `write_text` dans un dossier temporaire donne le mode
habituel, 0664. Enfin le fichier intermédiaire **porte le vrai nom**
(`mail.py`), donc un échec de copie cite un chemin reconnaissable.

`copy_in` existe dans les deux runners (2.2), donc aucun `isinstance`
dans l'outil : le contenu ne touche jamais une ligne de commande, ce qui
est l'exigence ③.

#### Ce que fait `ast`, et pourquoi lui (note pédagogique)

**Le module `ast`** (*abstract syntax tree*, arbre syntaxique abstrait)
est le module standard qui **lit** du code Python et en construit la
structure, sans jamais l'exécuter. C'est le même analyseur que celui de
l'interpréteur, arrêté juste avant l'exécution.

```python
ast.parse("x = 1 + 2")   # d'accord : rend un arbre
ast.parse("x = 1 +")     # lève SyntaxError
```

La différence tient en une image : `ast.parse` **relit une phrase** pour
voir si elle est bien construite ; `import` **obéit** à ce qu'elle
ordonne. Le fichier vient d'être modifié par le modèle — l'exécuter
pourrait lancer n'importe quoi. On veut seulement savoir si Python
saurait le lire.

Vérifié : sur un fichier contenant `print("JE SUIS EXECUTE")`, le
contrôle rend 0 et **n'affiche rien**. Rien n'a tourné.

**Le programme passé à `python3 -c`** :

```python
SYNTAX_CHECK = (
    "import ast, sys\n"
    "try:\n"
    "    ast.parse(open(sys.argv[1]).read(), sys.argv[1])\n"
    "except SyntaxError as err:\n"
    '    sys.exit(f"line {err.lineno}: {err.msg}")\n'
)
checked = runner.exec_argv(["python3", "-c", SYNTAX_CHECK, real_path])
```

Le chemin voyage en **`sys.argv[1]`**, jamais interpolé dans le code :
`exec_argv` passe une liste, donc un nom de fichier contenant une
apostrophe ne casse rien. `sys.exit("line 2: …")` écrit le message sur
`stderr` **et** sort avec le code 1 : une ligne fait les deux.

**Pourquoi pas `py_compile`.** Il écrit un `__pycache__` dans le dépôt,
et crache une trace d'appels de huit lignes là où `ast` tient sur une
ligne prête à être rendue au modèle.

**Pourquoi pas de conda ni de shell.** Vérifié dans l'image `sympy` :
`PATH` contient déjà `/opt/miniconda3/bin`, donc
`exec_argv(["python3", …])` trouve un Python sans activer quoi que ce
soit. La note qui demandait `exec_shell` ici était fausse.

**Seulement les fichiers `.py`.** Mesuré : un `.rst` parfaitement valide
rend `line 2: invalid syntax`. Les dépôts SWE-bench sont pleins de
`.rst`, `.cfg` et `.toml` ; sans ce garde-fou, le modèle serait envoyé
corriger une erreur qu'il n'a pas commise.

**Et on ne défait pas.** Le message est un `return`, pas un `raise` :
le fichier a réellement changé. Lever ferait croire au modèle que rien
n'a eu lieu ; il relancerait le même `edit_file`, qui échouerait cette
fois parce que `old_str` a disparu, et il tournerait en rond. En lui
disant « c'est fait, mais erreur ligne 2 », il sait qu'un second
`edit_file` répare. C'est ce que fait un éditeur de texte : il souligne
en rouge sans annuler la frappe.

### ✅ 3.5 — `run_tests`, `get_patch`, `run_command`

**`run_tests()`**

**Problème.** Voir l'acquis **6** : la sortie brute fait 119 000 jetons,
soit 40 % du budget de la tâche, et ce coût est payé **à chaque tour
suivant** puisque l'observation reste dans l'historique.

**Choix.**
1. écrire le `eval_script` de la tâche dans un dossier temporaire sur
   l'hôte ;
2. `copy_in()` vers `/tmp/eval.sh`, **hors de `/testbed`** ;
3. `exec_shell("bash /tmp/eval.sh 2>&1", use_conda=False,
   inner_timeout=...)` ;
4. **extraire les lignes entre `>>>>> Start Test Output` et
   `>>>>> End Test Output`** ;
5. tronquer la **fin** (les échecs sont à la fin) avec le marqueur
   chiffré.

Si les marqueurs sont absents (script inattendu), ne pas planter :
renvoyer la fin de la sortie brute tronquée, avec une note disant que
les marqueurs n'ont pas été trouvés.

**Le délai.** Les tests de sympy prennent plusieurs minutes. Sur un
budget total de 900 s, un `run_tests` à 300 s laisse peu de place pour
deux appels. À régler en fonction des mesures réelles, et à passer
depuis l'agent plutôt qu'à coder en dur.

#### Les quatre points délicats (note pédagogique)

Tous les quatre ont été tranchés en lisant la **source officielle**,
`swebench/harness/test_spec/python.py`, dans le `.venv` de la
moulinette. Trois d'entre eux échouent **en silence** si on se trompe :
le code tourne, ne lève rien, et rend une réponse plausible et fausse.
Les deux premiers sont résumés dans le tableau de **B.3**.

**① `2>&1` est obligatoire, pas une précaution.**

Le script écrit ses marqueurs ainsi :

```python
f": '{START_TEST_OUTPUT}'",
test_command,
f": '{END_TEST_OUTPUT}'",
```

`:` est la commande **« ne rien faire »**. Elle n'affiche rien. La
chaîne n'apparaît dans la sortie que parce que l'en-tête du script est
`set -uxo pipefail` : le `-x` fait **tracer** chaque commande avant de
l'exécuter, et une trace part sur **stderr**.

Mesuré, flux séparés :

```
stdout : 'test_a PASSED\napres\n'                 <- AUCUN marqueur
stderr : "+ : '>>>>> Start Test Output' ..."       <- les deux
```

Comme `exec_argv` capture les deux flux séparément, chercher les
marqueurs dans `stdout` ne les trouve **jamais** : l'outil tomberait sur
le repli à chaque appel, sans qu'aucun code de retour ne le signale.
`2>&1` fusionne les deux à la source, donc dans l'ordre d'apparition.

Et comme `2>&1` est une redirection, il faut un shell : `exec_shell`,
pas `exec_argv`.

**② Pas de conda.**

Le script active conda **deux fois tout seul**, dans ses premières
lignes :

```python
eval_commands = [
    "source /opt/miniconda3/bin/activate",
    f"conda activate {env_name}",
    f"cd {repo_directory}",
]
```

Donc `use_conda=False`. L'argument décisif n'est pas la redondance mais
l'ordre : avec `True`, le préfixe `CONDA_ACTIVATE && …` doit réussir
**avant** que bash ne lise le script. Un souci d'environnement
empêcherait le script de démarrer, alors que c'est précisément ce dont
il sait s'occuper.

Le drapeau reste utile à `run_command`, qui lance du Python sans script
pour l'aider.

**③ Découper en lignes entières, pas en sous-chaînes.**

Le marqueur n'arrive jamais seul : il est **enchâssé dans sa ligne de
trace**.

```
+ : '>>>>> Start Test Output'
```

Un `split(START_MARKER)` coupe au milieu de cette ligne et laisse le
`+ : '` d'un côté, l'apostrophe de l'autre. D'où une boucle sur les
lignes :

```python
collected: list[str] = []
started = False
inside = None
for line in output.splitlines():
    if START_MARKER in line:
        collected, started = [], True
    elif END_MARKER in line and started:
        inside = "\n".join(collected)
        break
    elif started:
        collected.append(line)
```

Elle se lit comme une phrase : *un début remet le panier à zéro, une fin
le referme, entre les deux on remplit*. Le drapeau `started` est
indispensable — sans lui, une fin rencontrée avant un début refermerait
un panier vide et l'outil rendrait une chaîne vide, comme si les tests
étaient passés en silence.

À noter : la trace de la commande de test reste dans le résultat
(`+ pytest …`). Une ligne pour des centaines de sortie réelle, sans
importance.

**④ Le délai se teste avant les marqueurs.**

Une exécution coupée en plein milieu a le marqueur de début et **pas**
celui de fin. Si l'on teste les marqueurs d'abord, on répond « markers
not found » — vrai, mais la vraie cause est ailleurs, et le modèle
croira que ses tests ont échoué. Il corrigerait du code qui marche.

```python
if script_result.timed_out:      # d'abord
    ...
if inside is None:               # ensuite
    ...
```

C'est l'emploi du drapeau `timed_out` de `CommandResult` : distinguer
« trop long » de « a échoué ».

**Et pourquoi on n'extrait qu'après l'exécution.** On n'extrait rien
**du script** : il tourne en entier, c'est obligatoire. Ses `git
checkout` d'avant et d'après restaurent les fichiers de tests
(acquis 7), et sa commande de test dépend du dépôt (acquis 8). Ce qu'on
coupe, c'est **ce qu'on rapporte au modèle**. Les 119 000 jetons ne
coûtent rien dans une variable Python ; ils ne coûtent qu'une fois mis
dans l'observation, et l'observation reste dans l'historique.

**`get_patch()`**

```bash
git add -A && git -c core.fileMode=false diff HEAD
```

Les deux morceaux sont obligatoires :
- `git add -A` — sans lui, un fichier **nouveau** n'apparaît pas dans le
  diff (vérifié en Phase 0) ;
- `-c core.fileMode=false` — évite le bruit de permissions induit par
  Docker, et le sujet l'impose explicitement.

Comme il y a un `&&`, c'est un des rares cas qui a besoin d'un shell —
mais pas de conda. `exec_shell(..., use_conda=False)` convient.

**Et `result.success` se teste avant le patch vide.** Un git qui échoue
n'écrit rien sur stdout non plus : répondre « the patch is empty »
enverrait l'agent refaire un travail déjà fait. `ToolError` d'abord,
phrase du patch vide ensuite.

Ne **pas** tronquer la sortie de `get_patch` : c'est la solution
elle-même. En revanche, prévenir si elle est vide — un patch vide
signifie que l'agent n'a rien modifié, et c'est une information
capitale pour lui.

#### La ligne de commande, mot à mot (note pédagogique)

```
git add -A && git -c core.fileMode=false diff HEAD
└┬┘ └┬┘ └┬┘ └┬┘ └┬┘ └──────┬──────┘ └┬┘ └─┬┘
 1   2   3   4   1     5         6    7
```

**1. `git`, deux fois.** Ce sont **deux commandes** enchaînées, pas une
commande à rallonge. Oublier le second `git` donne
`-c core.fileMode=false diff HEAD`, que le shell cherche comme un
programme nommé `-c`.

**2. `add`** range des fichiers dans l'*index* — la zone où git prépare
le prochain commit. On ne commite jamais : on s'en sert uniquement
pour que git **connaisse** les fichiers.

**3. `-A`** veut dire *all* : tous les changements, y compris les
fichiers **créés** et **supprimés**.

> C'est l'acquis **5**, et le piège le plus coûteux du projet. `git
> diff` ne compare que des fichiers que git **suit déjà**. Un fichier
> que l'agent vient de créer lui est inconnu : il n'apparaît nulle part
> dans le diff. Mesuré :
>
> ```
> sans git add -A  ->  a.py seulement
> avec git add -A  ->  a.py + nouveau.py (new file mode 100644)
> ```
>
> Le patch part, il est valide, il lui manque simplement le fichier.
> Rien ne le signale.

**4. `&&`** enchaîne : *fais la première, et si elle réussit, fais la
seconde*. C'est du **vocabulaire de shell**, d'où `exec_shell` et non
`exec_argv` — voir B.3.

**5. `-c core.fileMode=false`** pose un réglage **pour cette commande
seulement**, sans toucher à la configuration du dépôt. `core.fileMode`
dit à git s'il doit surveiller les **droits d'exécution** des fichiers.
Docker les modifie au passage, et sans ce réglage le patch se remplit de
lignes `old mode 100644 / new mode 100755` qui ne corrigent rien. Le
sujet l'impose explicitement.

**6. `diff`** affiche les différences, en format *unified diff* — c'est
exactement ce que la moulinette attend.

**7. `HEAD`** est le dernier commit, c'est-à-dire **l'état d'origine du
dépôt**. Comparer à `HEAD` revient donc à demander : *qu'est-ce que
l'agent a changé depuis son arrivée ?* Et comme `add -A` a rempli
l'index, `diff HEAD` voit l'index **et** le répertoire de travail : les
créations y sont.

**Le piège silencieux qui reste.** Si git échoue — pas un dépôt,
permissions, `safe.directory` — il n'écrit rien sur stdout non plus.
Tester `if not result.stdout.strip()` en premier ferait répondre « the
patch is empty », et le modèle refferait tout son travail. D'où
l'ordre : **`result.success` d'abord**, `ToolError`, et seulement
ensuite le cas du patch vide.

**Ce que cette ligne fait payer ailleurs.** `git add -A` ajoute *tout*
ce qui traîne dans le dépôt. C'est pourquoi `edit_file` vérifie la
syntaxe avec `ast.parse` et non `py_compile`, qui sèmerait des
`__pycache__`, et pourquoi `run_tests` dépose son script dans `/tmp` et
non dans `/testbed`. Deux décisions prises ailleurs, encaissées ici.

**`run_command(command, workdir)`**

Le seul outil qui expose un shell délibérément. Le sujet demande stdout,
stderr et le code de retour. Format de sortie :

```
--- exit_code ---
0
--- stdout ---
...
--- stderr ---
...
```

Troncature par la **fin**. C'est aussi la soupape de sûreté : si un
outil manque à l'agent, il peut s'en sortir avec `run_command`.

#### Les cinq décisions de `run_command` (note pédagogique)

**① Tronquer chaque flux, jamais le bloc.** C'est le piège principal.
Tronquer le bloc assemblé par la fin détruit l'en-tête — et le code de
retour avec, c'est-à-dire l'information la plus utile des trois.
Mesuré, avec un plafond de 4 lignes :

```
=== le BLOC assemblé, tronqué ===     === chaque flux, puis assemblé ===
[Truncated: showing 4 of 11 lines]    --- exit_code ---
ligne 4                               0
ligne 5                               --- stdout ---
--- stderr ---                        [Truncated: showing 4 of 6 lines]
(rien)                                ligne 2 … ligne 5
                                      --- stderr ---
```

L'ossature doit survivre quoi qu'il arrive : le modèle apprend un
format et le relit toujours de la même façon.

**② `workdir` vient du modèle, donc `resolve_path`.** Et `PROMPT_ROOT`
comme valeur par défaut, pas `testbed_path` : le modèle raisonne en
`/testbed`, la traduction est le travail de `resolve_path`. Les deux
coïncident en mode agent, seul `PROMPT_ROOT` est juste en mode local.

Un dossier inexistant lève `AgentSmithException`, qui **arrête le tour**
de l'agent :

```
Could not run bash in /tmp/…/absent: /tmp/…/absent does not exist.
```

Or le modèle peut s'en remettre — il lui suffit de nommer un autre
dossier. L'exception est donc convertie en `ToolError`, qui lui arrive
comme une observation. C'est le seul outil des neuf qui en a besoin,
parce que c'est le seul où le modèle choisit le répertoire de travail.

**③ Conda reste allumé**, et c'est le seul des trois outils
d'exécution dans ce cas : `run_tests` a son script pour l'activer,
`get_patch` n'utilise que git. Ici le modèle lance du Python sans rien
pour préparer l'environnement — c'est le risque ③ de la partie D.

**④ Une commande qui échoue n'est pas une erreur.** Aucun
`if not result.success` ici, contrairement à `get_patch`. La
distinction à tenir : *l'outil a-t-il échoué* — on lève —, ou *la
commande a-t-elle échoué* — on rapporte, code de retour compris, comme
le sujet le demande.

**⑤ Un délai se dit en clair.** `124` est une convention GNU que le
modèle lirait comme un échec quelconque de sa commande :

```
--- exit_code ---
timed out after 100s
```

Même ossature, une expression conditionnelle plutôt qu'un second bloc
de retour.

**Deux détails.** Les sections vides portent `(empty)` : une section
blanche se lit comme un outil qui a perdu quelque chose. Et chaque flux
perd son saut de ligne final — `rstrip("\n")` et non `strip()`, pour
qu'une sortie indentée garde sa forme.

**Le contraste avec `run_tests`.** Là-bas, `2>&1` fusionnait les deux
flux pour retrouver les marqueurs dans l'ordre. Ici le sujet demande
les trois valeurs **séparées**. Deux décisions opposées sur la même
question, chacune dictée par ce qu'on cherche à lire.

#### Synthèse : à quoi sert `run_command` ? (cas d'usage)

`run_command` est la soupape des huit autres outils. Le modèle y passe
dès qu'il lui faut **exécuter** quelque chose, pas seulement lire ou
éditer. Cinq familles d'usage :

| Intention | Exemples de commandes écrites par le LLM | Pourquoi pas un autre outil |
|---|---|---|
| **Reproduire le bug** | `python -c "from sympy import *; x=Symbol('x'); print(simplify((x**2-1)/(x-1)))"` ; `python repro.py` | Seul moyen de voir l'erreur réelle avant de toucher au code. |
| **Cibler un test** | `python -m pytest tests/test_foo.py::test_bar -x -q` | `run_tests` lance tout le `eval_script` (lent, 300 s) ; ici le test visé seul répond en secondes. |
| **Explorer au-delà des outils** | `grep -rn "TypeError" . \| head` ; `find . -name "*.cfg"` ; `wc -l f.py` ; `git log --oneline -5` ; `git blame f.py` | Pipes et options que `search_code` n'expose pas. |
| **Connaître l'environnement** | `python --version` ; `pip list \| grep -i numpy` ; `pip show django` | Les versions installées expliquent souvent un comportement. |
| **Vérifier son travail** | `git diff --stat` ; `python -m py_compile f.py` ; script jetable écrit par heredoc (`cat > /tmp/t.py << 'EOF' … EOF`) puis lancé | Contrôle rapide avant `run_tests`. Le script va dans `/tmp`, **jamais dans `/testbed`** : `get_patch` ferait `git add -A` et l'enverrait dans le patch noté. |

**Ce que le modèle ne devrait pas faire**, et ce qui l'en empêche (ou pas) :

| Risque | Exemple | Protection actuelle |
|---|---|---|
| Commande qui ne finit pas | boucle infinie, suite de tests complète | Délai de 100 s, rapporté en clair. |
| Sortie énorme | `pip list`, `grep -r` sans `head` | 200 lignes par flux, depuis la fin, avec marqueur chiffré. |
| Programme interactif | `vim`, `python` seul, `git rebase -i` | stdin vide (`input=b""`) : il se termine au lieu de bloquer. |
| Destruction | `rm -rf`, `git reset --hard`, `git clean -fd`, `git checkout .`, `git stash`, `sudo` | **Liste de blocage** (`DESTRUCTIVE_COMMANDS`) : refus en `ToolError` avant exécution, avec le conseil de remplacement. Barrière contre l'erreur de bonne foi, pas un bac à sable : `sh -c` ou un script la contourne. Le conteneur Docker jetable reste la vraie limite. `rm fichier` et `rm -f fichier` restent permis (scripts jetables dans `/tmp`). |
| Réseau | `pip install`, `curl` | **Conteneur sans réseau** (`--network none`, dans `DockerManager.start()`) : la commande échoue. |
| État d'un appel à l'autre | `cd src` puis commande suivante | Rien ne persiste : chaque appel repart de `workdir`. Le modèle doit passer `workdir` ou chaîner avec `&&`. |

Deux conséquences pour le prompt système (5.1) : dire au modèle
d'**utiliser d'abord les outils dédiés** (moins chers en jetons, sortie
déjà mise en forme), de **garder ses scripts hors de `/testbed`**, et de
**borner ses sorties** (`| head`, `-q`, `-x`).

---

## Phase 4 — Le serveur MCP

### ✅ 4.1 — `mcp_tools_swebench.py`

> **Fait.** Les neuf outils sont exposés en stdio et en HTTP. `run_tests`
> lit le `eval_script` dans un fichier de l'hôte, donné par
> `AGENT_SMITH_EVAL_SCRIPT`.

**Problème.** Exposer les neuf outils en MCP, en choisissant le runner
selon le mode.

**À écrire**, sur le modèle de `mcp_tools_mbpp.py` (à la racine, FastMCP
avec le décorateur `@mcp.tool` sans parenthèses). Se construit en trois
morceaux :

| Morceau | Contenu |
|---|---|
| A | Squelette, choix du runner, un seul outil (`read_file`) |
| B | Les huit autres outils, sur le même patron |
| C | `main()` : transport `stdio` / `http`, comme `mcp_tools_mbpp.py` |

**Morceau A :**

```python
"""MCP server exposing the SWE-bench tools."""

import os

from fastmcp import FastMCP

from src.tools.docker_manager import DockerManager
from src.tools.local_runner import LocalRunner
from src.tools.swebench_tools import file_tools

mcp = FastMCP("agent-smith-swebench")

# TESTBED_PATH : nom impose par le sujet (p. 18), ne pas le renommer.
_testbed = os.environ.get("TESTBED_PATH", "/testbed")
_container = os.environ.get("AGENT_SMITH_CONTAINER")

# Le seul embranchement de toute l'affaire (B.2) : conteneur ou depot local.
_runner: LocalRunner | DockerManager = (
    DockerManager.use_existing_container(_container)
    if _container
    else LocalRunner(_testbed)
)


@mcp.tool
def read_file(filepath: str, start_line: int = 1, end_line: int = 200) -> str:
    """Read lines of a file, each prefixed with its line number.

    ...
    """
    return file_tools.read_file(
        _runner, _testbed, filepath, start_line, end_line
    )
```

**Les wrappers cachent `runner` et `testbed_path`.** Les fonctions de
`src/tools/swebench_tools/` prennent `runner` et `testbed_path` en
premiers arguments ; le wrapper MCP les injecte (`_runner`, `_testbed`)
et n'expose au LLM que les paramètres utiles. Le LLM ne voit jamais
l'infrastructure.

**Le choix du runner est fait une seule fois, a l'import du module** :
aucun des neuf outils n'a a se demander s'il tourne en local ou dans
Docker.

**La docstring de chaque outil MCP compte double** : `dynamic_manual.py`
la transforme en manuel pour le LLM. Elle doit dire ce que l'outil fait,
ce qu'il renvoie, et ce qu'il fait quand il ne trouve rien. On n'y
recopie pas les `Args:` de la fonction interne, qui parlent de `runner`.

**Attention** : `TESTBED_PATH` est le nom **exact** imposé par le sujet
(p. 18). Ne pas le renommer.

### ✅ 4.2 — Le test d'isolation

> **Fait**, et automatisé dans `tests/test_mcp_server_swebench.py` : le
> serveur est lancé avec `TESTBED_PATH` seul, sans conteneur.

**Problème.** Vérifier que le serveur passe le test du correcteur,
c'est-à-dire sans conteneur du tout.

**Vérification.** Reproduire son protocole à la main :

```bash
# un depot quelconque, par exemple une copie de ce projet
TESTBED_PATH=/tmp/un_depot uv run python mcp_tools_swebench.py
```

puis appeler les outils via le client MCP du projet, et vérifier que
`read_file("/testbed/src/x.py")` lit bien `/tmp/un_depot/src/x.py` —
c'est la traduction de préfixe de **B.5**.

---

## Phase 5 — L'agent

### ✅ 5.1 — Le prompt système

> **Fait.** La base du prompt système reste commune aux deux agents. Les
> consignes SWE-bench sont dans `SWEBENCH_INSTRUCTIONS` (`agent_swebench.py`),
> ajoutées au prompt système par `PromptManager`. Aucune ne vise une tâche précise. Le manque de
> `print()` faisait perdre jusqu'à 6 tours : d'où les exemples complets.

**Problème.** Le prompt de MBPP ne convient pas : la tâche n'est plus
« écris une fonction » mais « explore, comprends, répare ».

**Ce qu'il doit contenir :**
- la méthode (localiser, lire, comprendre, modifier, tester, livrer) —
  exactement la séquence suivie à la main en Phase 0 ;
- que le dépôt est dans `/testbed` ;
- que **modifier les tests est inutile** (acquis 7), pour éviter que
  l'agent y perde des tours ;
- qu'il doit terminer par `final_answer(get_patch())` ;
- les limites : 30 itérations, et qu'un `run_tests()` coûte cher.

Le manuel des outils vient de `dynamic_manual.py`, généré depuis les
schémas MCP — ne pas le réécrire à la main.

**Interdiction du sujet (VI.4.1)** : l'agent ne doit pas aller chercher
la solution dans les pull requests, issues ou sources externes. Le
prompt doit le dire, et la sandbox l'empêche déjà (pas de réseau).

### ✅ 5.2 — La politique d'historique

> **Fait**, avec le choix recommandé. `AgentLimits` a deux réglages :
> `full_exchanges` (3 pour SWE-bench, 2 pour MBPP) et
> `keep_old_exchanges`. Une observation ancienne devient une ligne :
> `[old output removed, 180 line(s): call the tool again if you need it]`.
> La fonction est `trim_history()` dans `src/core/loop.py`.
>
> Limite observée : l'agent relit parfois ce qu'il a oublié, d'où **5.7**.

**Problème.** `src/core/loop.py` faisait au départ :

```python
messages = messages[:2] + messages[2:][-2:]
```

Soit : on garde le prompt système, l'énoncé, et **le dernier échange
seulement**. C'est bon pour MBPP, où chaque tour est indépendant. C'est
**fatal pour SWE-bench**, où l'agent doit se souvenir de ce qu'il a lu
il y a dix tours.

**Alternatives.**

| | Avantages | Inconvénients |
|---|---|---|
| Tout garder | mémoire parfaite | 300 000 jetons dépassés vers le tour 15 |
| Garder les N derniers échanges | simple, borné | l'agent oublie le fichier qu'il a lu au tour 2 |
| **Fenêtre + résumé des tours anciens** | mémoire longue, coût borné | il faut un appel LLM de plus pour résumer |
| Fenêtre + troncature agressive des observations | aucun appel de plus | on perd du détail, mais le détail est relisible |

**Choix recommandé : fenêtre glissante + troncature agressive des
observations anciennes.** Les observations sont la partie volumineuse ;
le raisonnement de l'agent (ses `Thought`) est court et précieux. Garder
tous les `Thought`, et ne garder en entier que les 2 ou 3 dernières
observations, en remplaçant les plus anciennes par une ligne
(`[observation from step 4, 180 lines, truncated]`).

Avantage secondaire : l'agent voit qu'il a déjà lu ce fichier et peut
le relire s'il en a besoin, au lieu de croire qu'il ne l'a jamais vu.

À rendre **paramétrable**, comme `max_iterations` (exigence du sujet).

### ✅ 5.3 — `agent_swebench.py`

> **Fait.** Un patch soumis par l'agent est gardé tel quel. Sinon, il est
> relu dans le conteneur (`with_container_patch()`) : un agent arrêté par
> une limite livre donc quand même son travail, et des tâches ont été
> réussies ainsi. Un patch vide n'est jamais annoncé comme un succès.

Le squelette existe et gère déjà le plus difficile : `time_start` et
`time_deadline` pris au début de `main()` (même convention que
`agent_mbpp.py`), `install_signal_handlers()` avant le conteneur, et le
`with DockerManager(...)`. `solve(...)` fait le reste.

**Les limites à passer :**

```python
AgentLimits(max_iterations=30, max_input_tokens=300_000, max_output_tokens=10_000)
```

**La gestion du temps.** 900 s au total, mesurées depuis le `Popen` de
la moulinette — donc le démarrage de l'interpréteur, les imports, le
worker de la sandbox et le `docker pull` éventuel sont dedans.

Prévoir une marge de sortie : s'arrêter vers 840 s et renvoyer le patch
partiel vaut mieux que d'être tué à 900 s sans rien livrer. Un patch
imparfait peut passer les tests ; un `SIGKILL` ne passe jamais.

C'est déjà câblé dans `agent_swebench.py` :
`time_deadline = time_start + TIME_LIMIT_SECONDS - SAFETY_MARGIN_SECONDS`
(900 − 60 = 840 s). La marge couvre le démarrage avant `time_start`, la
suppression du conteneur et l'écriture du patch. `time_deadline` est
transmis à la boucle, qui le propage à `MCPClient.task_deadline` : une
requête MCP est alors coupée à l'échéance de la tâche, quelle que soit sa
propre limite `request_timeout_seconds`.

### ✅ 5.4 — `AGENT_SMITH_CONTAINER`

> **Fait, autrement que prévu** : le nom du conteneur n'est pas écrit dans
> `os.environ`, il est donné au serveur seul par `MCPServerSpec.env`
> (`server_environment()`). Les clés d'API ne lui sont pas transmises.

**Problème.** Le serveur MCP doit savoir quel conteneur utiliser, et
c'est l'agent qui l'a créé.

**Choix.** L'agent exporte le nom du conteneur dans l'environnement
avant de démarrer le serveur MCP. Le serveur le lit au démarrage (4.1).

Ordre de démarrage, dans `agent_swebench.py` :
1. `install_signal_handlers()` ;
2. `with DockerManager(...) as docker:` ;
3. `os.environ["AGENT_SMITH_CONTAINER"] = docker.container_name` ;
4. démarrage du client MCP, qui lance le serveur ;
5. `build_tools_namespace()` ;
6. la boucle.

### ✅ 5.5 — `PROVIDERS_AND_MODELS_SWEBENCH`

> **Fait.** Ordre au 2026-12-23 : `gemini-3.5-flash-lite`,
> `laguna-xs-2.1`, `nemotron-3-ultra`, `gemini-3.1-flash-lite`. Il peut
> changer avec les mesures : la liste à jour, avec ses raisons, est dans
> `src/llm/providers.py`. `--model-name` et `--provider-url` désactivent
> la cascade.

Au départ une liste vide avec un TODO, dans `src/llm/providers.py`.

**Critères de choix d'un modèle :**
- il doit encaisser un prompt de ~10 000 jetons sans broncher ;
- les jetons de raisonnement comptent dans le budget (sujet VI.1.2), ce
  qui désavantage les modèles de raisonnement ;
- les quotas gratuits doivent permettre 3 tâches × 30 itérations.

Le sujet demande **5 modèles sur 2 fournisseurs** pour le rapport.

### ✅ 5.6 — La longueur des sorties de la sandbox

**Problème.** Quand un code affiche beaucoup de texte, la sandbox garde le
**début** et coupe la **fin**, au-delà de 4 000 caractères. Or le résultat
de `run_tests()` est à la fin :

```
test_a ... ok
test_b ... ok
...                      <- la sandbox coupait vers ici
FAILED test_c            <- l'agent ne voyait jamais cette ligne
1 failed, 42 passed
```

L'agent ne pouvait donc pas savoir si sa correction marchait.

**Solution.** La limite est devenue un paramètre facultatif de
`SandboxRunner` (`src/sandbox/core.py`) : `max_output_chars`, avec 4 000
par défaut. Rien d'autre ne change dans la sandbox.

| Agent | Limite de la sandbox | Ce que voit le LLM |
|---|---|---|
| MBPP | 4 000 (défaut, comme avant) | 1 000 caractères au plus |
| SWE-bench | 200 000 | 8 000 caractères au plus |

La coupe finale est faite par `PromptManager`, qui retire le **milieu** du
texte : le début et la fin sont conservés.

**À garder** si `SandboxRunner` est modifié : `agent_swebench.py` fournit
ce paramètre et plante au démarrage s'il disparaît.

### ✅ 5.7 — Les rappels en fin d'observation

**Problème.** Sur `sympy-14711`, l'agent a relu les mêmes lignes pendant
30 tours sans rien modifier. Sur d'autres tâches, il avait corrigé le bug
au tour 3 mais continuait à vérifier jusqu'à la limite.

**Solution.** `src/core/reminders.py` ajoute une note à chaque
observation :

| Rappel | Quand |
|---|---|
| Nombre de tours utilisés | toujours |
| « Tu as déjà lu ces lignes / lancé ce code » | en cas de répétition |
| « Fais une correction maintenant » | dès le tour 6 si rien n'est modifié |
| « `run_tests()` n'a pas été lancé » | après une modification |
| « Soumets si les tests passent » | une fois les tests lancés |

MBPP n'est pas concerné : `AgentLoop` n'ajoute rien par défaut.

**Mesure.** Les rappels et les réglages qui ont suivi ont fait passer
Gemini de 13 à 6,6 tours en moyenne. Le détail est dans l'étude
d'ablation, en **6.3**.

#### `reminders.py`, en clair

**L'idée.** Un coach qui tient un carnet. Le modèle oublie ce qu'il a
fait, car ses anciennes observations sont effacées pour économiser des
jetons. Après chaque tour, le coach note ce qui s'est passé et ajoute un
court message. Ce sont des conseils : le modèle peut les ignorer.

**Le carnet** (les variables de `SWEBenchReminders`) :

| Variable | Ce qu'elle retient |
|---|---|
| `edited` | une modification a-t-elle réussi ? |
| `tested` | les tests ont-ils été lancés depuis ? |
| `_codes` | chaque code lancé, et à quel tour |
| `_lines` | chaque ligne lue de chaque fichier, et à quel tour |

**Les fonctions :**

| Fonction | Son rôle |
|---|---|
| `note()` | chef d'orchestre : met le carnet à jour et assemble le message |
| `_repetition()` | « l'a-t-il déjà fait ? » |
| `_advice()` | « que lui manque-t-il ? » : corriger, tester ou soumettre |
| `find_reads()` | trouve les fichiers et les lignes lus par un code |

**`_codes` et `_lines` se complètent.** `_codes` repère n'importe quel
code, mais seulement s'il est identique. `_lines` ne connaît que
`read_file()`, mais repère une relecture écrite autrement :

```python
read_file("a.py", 50, 80)   # tour 2 : lignes 50 à 80 notées
read_file("a.py", 55, 70)   # tour 5 : toutes déjà lues -> avertissement
read_file("a.py", 75, 90)   # tour 6 : 81 à 90 sont nouvelles -> pas de répétition
```

**Quand le carnet est-il effacé ?** Après une modification réussie,
`_codes` et `_lines` sont vidés : le code a changé, donc relire et
relancer les tests redevient utile. Si la modification est refusée, seules
les lectures sont oubliées : le modèle doit relire le fichier, mais
relancer les tests ne lui apprendrait rien.

**Pourquoi `ast` dans `find_reads()` ?** Il faut les arguments de l'appel,
et le modèle peut les écrire de plusieurs façons (`50, 80` ou
`start_line=50, end_line=80`). `ast` lit le code sans l'exécuter et gère
les deux. Pour `edit_file` et `run_tests`, savoir si l'appel est présent
suffit : une recherche de texte fait l'affaire.

**Exemple :**

| Tour | L'agent… | Le message ajouté |
|---|---|---|
| 1 | lit les lignes 50 à 80 | le compteur seul |
| 2 | relit les lignes 55 à 70 | « tu as déjà lu ces lignes (tour 1) » |
| 3 | modifie le fichier | « `run_tests()` n'a pas été lancé » |
| 4 | lance les tests | « si les tests du bug passent, soumets » |

---

## Phase 6 — Mesure et rapport

### ✅ 6.1 — Cible `make run-swebench`

> **Fait**, sous le nom `make eval-swe` : les 6 tâches du pool, ou
> `make eval-swe IDS="sympy__sympy-13480"` pour une seule. Résultats dans
> `evaluations/swebench/<date>/<task_id>/` (structure du sujet, VI.5).

Sur le modèle de la cible MBPP existante : dump, run, validate, en une
commande.

### ✅ 6.2 — Les trois tâches de référence

> **Fait** : les trois réussissent, ainsi que les trois autres du pool.

`sympy__sympy-14711`, `sympy__sympy-13480`, `pydata__xarray-4629`.
Les deux dernières sont déjà dumpées dans `../cache/`, et leurs images
sont téléchargées.

**Pourquoi ces trois.** Le sujet les recommande, et elles couvrent deux
difficultés différentes :

| | sympy-13480 | xarray-4629 |
|---|---|---|
| Énoncé | 430 car. | 2 659 car. |
| Indices | donnent la réponse | **vides** |
| Nature du bug | faute de frappe → `NameError` | aliasing sémantique, **aucun crash** |
| Trouvable par `grep` ? | oui (`cotm`) | **non** |
| Lanceur de tests | `bin/test -C --verbose` | `pytest -rA` |

La première valide la plomberie ; la seconde valide le prompt.

### ⬜ 6.3 — `BENCHMARK_REPORT.md`

> **En cours.** Toutes les mesures sont refaites sur l'agent figé, et leurs
> preuves vont dans `evaluations/swebench/<date>/`. Les chiffres et les
> dossiers cités ci-dessous viennent d'anciennes versions de l'agent :
> `benchmark_artifacts/` n'existe plus que dans l'historique (`38c1992`).

5 modèles × 2 fournisseurs × 3 tâches. Pour chaque exécution :
réussite, nombre d'itérations, jetons d'entrée et de sortie, durée.

#### L'étude d'ablation, en clair

**Le principe.** On change quelque chose dans l'agent, puis on compare
avant et après, avec le **même modèle** et les **mêmes tâches**. On voit
ainsi ce que le changement apporte.

**Ce qu'on compare.** Trois versions de l'agent :

| Version | Ce qui change | Dossiers |
|---|---|---|
| v1 | aucun rappel | `ablation_v1-*` |
| v2 | compteur de tours, alerte de répétition, « lance les tests », « corrige » dès le tour 10, « soumets » dans les 5 derniers tours | `ablation_v2-*` |
| finale | « soumets » dès que les tests ont tourné, « corrige » dès le tour 6, plusieurs appels par réponse, modification et tests ensemble | `benchmark_*` |

Deux rappels à ne pas confondre : « **corrige** », quand l'agent lit sans
rien modifier, et « **soumets** », quand il a fini mais vérifie encore.

**Les résultats** (tâches réussies, puis tours en moyenne) :

| Modèle | v1 | v2 | finale |
|---|---|---|---|
| Gemini 3.5 Flash-Lite | 5/6, 13 | 6/6, 8,8 | 12/12, 6,6 |
| Nemotron 3 Ultra | 5/6, 23 | non mesuré | 12/12, 12,3 |
| Laguna XS 2.1 | non mesuré | 6/6, 10,7 | 11/12, 7,4 |

**Les limites, à écrire dans le rapport :**
- chaque version change plusieurs choses à la fois : on mesure l'effet
  d'un lot, pas celui d'un rappel précis ;
- une seule série pour v1 et v2, deux pour la finale ;
- en v2, nemotron a remplacé Gemini pour les 5 derniers tours de
  scikit-learn.

Pour isoler un rappel, il faudrait relancer la version finale en retirant
seulement celui-là.

#### Deuxième ablation : sans les hints

**La question.** `hints_text` est un champ officiel de la tâche (« Optional
hints about the issue »), et `build_task_prompt()` le donne au modèle. Mais
sur trois tâches, il contient presque la correction : un diff pour
`sympy-18189`, la réponse pour `sympy-13480`, une description pour
`django-11066`. L'agent réussit-il sans cette aide ?

**La mesure.** Gemini, version finale, deux séries sur ces trois tâches, en
retirant **seulement** les hints
(`ablation_sans-hints_gemini-3.5-flash-lite_run1` et `_run2`). Tours,
série 1 / série 2 :

| Tâche | Avec hints | Sans hints |
|---|---|---|
| django-11066 | 4 / 5 | 3 / 4 |
| sympy-13480 | 3 / 5 | 4 / 4 |
| sympy-18189 | 3 / 3 | 14 / 8 |
| **Moyenne** | **3,8** | **6,2** |
| Jetons d'entrée par tâche | 10 300 | 21 400 |
| **Réussite** | **6/6** | **6/6** |

**Ce qu'on en retient.** L'agent n'a pas besoin des hints pour réussir. Ils
lui font surtout gagner du temps sur `sympy-18189`. On les garde, car ils
font partie de l'entrée fournie, et on le dit dans le rapport.

**Les limites :**
- deux séries seulement ;
- dans la série 1 de `sympy-18189`, laguna a remplacé Gemini pour les 3
  derniers tours, dont la correction ;
- `reminders.py` a été simplifié entre les deux mesures (1 message
  différent sur 649 étapes rejouées) ;
- l'ordre des modèles de secours a changé : laguna est passé devant
  nemotron.

---

## Pièges relevés chez d'autres, à éviter

**① `--network none` peut casser `pip install -e .`** Cette commande est
dans l'`eval_script` fourni avec la tâche. Sans réseau, `pip` ne peut pas
télécharger ses outils de construction (mesuré sur `pytest-10051` ; les 6
tâches d'examen passent). Le code Python modifié est quand même testé, car
l'installation éditable pointe vers `/testbed`. Mais du code compilé
(`.pyx`, `.c`) ne serait pas recompilé, et **l'agent ne le verrait pas** :
`run_tests` n'affiche que la sortie des tests. Parade, dans
`DockerManager.start()` : `PIP_NO_BUILD_ISOLATION=0` (pour cette option, 0
veut dire « pas d'isolation »).

**② Docker rootless sur les machines de 42.** Des erreurs `lchown` sur
`docker cp` ou `put_archive`. À tester avant l'examen, pas pendant.

**③ L'environnement conda oublié.** Mesuré ailleurs : avec un prompt
minimal, un agent a lancé ses propres commandes de test au lieu du
`eval_script`, sur le Python de base, et `import django` a échoué.
`CONDA_ACTIVATE` centralisé dans `exec_shell()` protège de cela.

**④ Le serveur MCP qui cherche le conteneur de son client.** Un
étudiant a dû abandonner `docker exec` pour cette raison : son serveur
devait deviner à quel conteneur s'adresser, ce qui cassait le test
d'isolation. Le choix **5.4** l'évite : c'est l'agent qui donne le nom.

**⑤ Le `git diff` sans `add -A`.** Mentionné trois fois dans ce
document parce qu'il est silencieux : le patch part, il est valide, il
ne contient simplement pas le fichier nouveau.

---

## Checklist de fin

Avant de considérer SWE-bench terminé :

- [x] `uv run flake8` et `uv run mypy --strict` passent sur tout `src/`
- [x] Les 9 outils sont implémentés avec les formats de sortie imposés
- [x] Le serveur MCP passe le test d'isolation avec `TESTBED_PATH` seul
- [x] Aucun conteneur orphelin après : fin normale, exception, `SIGTERM`
- [x] Aucun conteneur orphelin après `kill -9`
- [x] `SolutionOutput` contient `system_prompt`, et chaque étape contient
      `llm_output`, `sandbox_input`, `sandbox_output`, `retries`,
      `input_tokens`, `output_tokens`
- [x] Les quatre limites dures sont appliquées et paramétrables
- [x] Aucune clé d'API dans le code source (sujet VI.3)
- [x] 2 tâches sur 3 réussies, plusieurs fois de suite
- [ ] `BENCHMARK_REPORT.md` rempli
- [x] Tests unitaires sans démon Docker (la CI n'en a pas)
