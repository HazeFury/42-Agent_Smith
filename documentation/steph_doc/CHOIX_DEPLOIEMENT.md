# Où placer la sandbox et le serveur MCP

Deux questions distinctes, souvent confondues :

1. **Où s'exécute la sandbox** — donc le code écrit par le LLM ?
2. **Où s'exécute le serveur MCP** — donc les outils qui touchent au dépôt ?

Quatre combinaisons sont possibles. Ce document les compare, puis classe les
options selon la sécurité, la cohérence et la simplicité.

**Décision retenue : option ① — sandbox sur l'hôte, serveur MCP sur l'hôte**,
les outils atteignant le dépôt par `docker exec`. Les raisons sont au bas de
ce document.

## Les contraintes non négociables

Quatre exigences du sujet éliminent des options à elles seules.

**① La sandbox doit tourner sur l'hôte, au moins en mode interactif.**
Le sujet (V.2.1) impose `uv run sandbox`, un REPL en ligne de commande. Et
`exam_sandbox.sh` teste la sécurité de la sandbox — blocage des imports, des
builtins, du réseau, des chemins, timeout, mémoire — en la lançant
directement, sans conteneur SWE-bench.

**② La sandbox doit pouvoir se connecter à un serveur MCP inconnu.**
Sujet V.2.4 : *« The system will be tested with an unknown MCP server »*,
désigné par `--mcp-stdio "<commande>"` ou `--mcp-server <URL>`. La sandbox
doit donc se trouver là où cette commande lui est passée.

**③ Le serveur MCP doit savoir lire un dépôt directement accessible.**
Sujet V.4 : *« the moulinette sets the environment variable `TESTBED_PATH` to
the repository root before starting your MCP server »*. C'est la moulinette
qui démarre le processus, à sa façon, sans agent ni conteneur.

**④ La boucle de l'agent reste sur l'hôte.** Elle a besoin des clés API et
d'Internet ; les placer dans un conteneur jetable serait inutile et risqué.

## Qui lance le serveur MCP, et quand

Point qui prête à confusion : ce n'est pas la même partie qui démarre le
serveur selon la situation.

| | Qui démarre le serveur | Où est le dépôt | `TESTBED_PATH` |
|---|---|---|---|
| Test du correcteur | **la moulinette** | un dossier qu'elle fournit, accessible au serveur | ce dossier |
| Mode agent | **notre code** | `/testbed`, dans le conteneur de la tâche | `/testbed` |

Conséquence : **le serveur MCP ne doit jamais supposer qu'un conteneur
existe.** Il reçoit un chemin dans `TESTBED_PATH` et travaille avec.

Aucun conteneur n'est donc nécessaire au test du correcteur, quelle que soit
l'option retenue.

## Les quatre combinaisons

### ① Sandbox hôte + serveur MCP hôte — *retenue*

Les outils atteignent le dépôt par `docker exec`.

**Avantages**

- Architecture identique à MBPP : boucle, sandbox, client MCP et manuel
  dynamique sont déjà écrits et testés.
- La ligne du sujet `uv run sandbox --mcp-stdio "python
  mcp_tools_swebench.py"` fonctionne littéralement.
- Rien à installer dans les images ; aucune dépendance réseau pendant
  l'examen.
- `DockerManager` reste un objet de notre code, débogable sur notre machine.
- Le conteneur peut être créé après le démarrage du serveur : aucun ordre
  contraignant.

**Limites**

- Le code du LLM s'exécute sur l'hôte, retenu par la seule sandbox : pas de
  second mur.
- Les outils doivent fonctionner dans deux mondes (local et Docker), d'où une
  couche d'accès commune.

### ② Sandbox hôte + serveur MCP dans le conteneur

Le serveur est lancé à l'intérieur, par exemple via
`--mcp-stdio "docker exec -i <conteneur> python mcp_tools_swebench.py"`.
Le `docker exec` ne sert qu'à **placer** le serveur au bon endroit : une fois
là, il lit les fichiers directement.

**Avantages**

- **Aucune dualité dans les outils** : le dépôt est directement accessible
  dans les deux situations. Du Python pur (`open`, `pathlib`, `re`), sans
  guillemets à échapper. C'est le seul avantage réel, et il est substantiel.
- Les outils s'exécutent dans le conteneur : un bug d'outil ne touche pas
  l'hôte.

**Limites**

- **9 s et 138 Mo par tâche** (mesuré) pour installer `fastmcp`, et il faut du
  réseau **pendant l'examen**, une fois par tâche.
- Il faut aussi copier `src/` dans le conteneur à chaque tâche.
- `fastmcp` exige Python ≥ 3.10 : impossible dans l'environnement `testbed` de
  sympy (3.9.20). Il faut viser l'environnement de base (3.11.5), où
  l'installation casse déjà une contrainte (`pyopenssl` / `cryptography`).
- Le transport HTTP demanderait de publier un port du conteneur.
- L'ordre de démarrage devient contraignant : conteneur, installation, copie
  du code, serveur, puis client MCP.
- Débogage à l'intérieur d'un conteneur.

### ③ Sandbox dans le conteneur + serveur MCP dans le conteneur

L'option (a) du sujet, poussée au bout.

**Avantages**

- **La meilleure sécurité, de loin.** Le code du LLM est doublement muré : la
  sandbox, puis le conteneur, jeté à la fin de la tâche.
- Outils en Python pur, sans dualité.
- Explicitement autorisée par le sujet.

**Limites**

- Elle **ne supprime pas** le besoin d'une sandbox sur l'hôte (contrainte ①) :
  deux modes de déploiement à maintenir et à tester.
- Le sujet exige des **variables persistantes entre les tours**. Notre sandbox
  garde un worker vivant et lui parle par un `Pipe` de `multiprocessing` ; ce
  mécanisme ne traverse pas la paroi d'un conteneur. Il faudrait un canal
  entièrement nouveau entre la boucle (hôte) et la sandbox (conteneur).
- Tout le coût d'installation de l'option ②, augmenté de notre propre code.
- La contrainte ② devient tordue : comment connecter une sandbox enfermée dans
  un conteneur à un serveur MCP inconnu nommé sur la ligne de commande de
  l'hôte ?

### ④ Sandbox dans le conteneur + serveur MCP sur l'hôte — *à écarter*

Le code du LLM serait dans le conteneur, mais ses appels d'outils sortiraient
vers l'hôte, qui devrait **rentrer à nouveau** dans le conteneur pour toucher
`/testbed`. Un aller-retour inutile à travers la paroi, qui cumule les
inconvénients des deux côtés. Et la sandbox, privée de réseau comme l'exige le
sujet, ne pourrait de toute façon pas joindre un serveur HTTP sur l'hôte.

## Classement

### Sécurité

| Rang | Option | Raison |
|---|---|---|
| 1 | ③ | Code du LLM dans un conteneur jetable **en plus** de la sandbox : deux murs. |
| 2 | ② | Code du LLM sur l'hôte, mais les outils s'exécutent dans le conteneur. |
| 3 | ① | Code du LLM et outils sur l'hôte ; seul rempart, la sandbox. |
| — | ④ | Le mur existe mais ne protège plus rien d'utile. |

Nuance : en ① comme en ②, toute commande shell composée à partir des choix du
LLM (`run_command`, `search_code`) finit **dans le conteneur** via
`docker exec`. L'écart réel entre ① et ② est donc mince ; celui entre ③ et les
autres est substantiel.

### Cohérence

| Rang | Option | Raison |
|---|---|---|
| 1 | ① | Même architecture que MBPP ; la ligne de commande du sujet marche telle quelle ; un seul mode de déploiement de la sandbox. |
| 2 | ② | La sandbox ne bouge pas ; seul le lancement du serveur change de forme. |
| 3 | ③ | Deux modes de sandbox, un canal IPC à réinventer, la persistance des variables à reconstruire. |

### Simplicité

| Rang | Option | Coût réel |
|---|---|---|
| 1 | ① | Une couche d'accès commune et un `LocalRunner` d'environ 25 lignes, écrits et testés une fois. |
| 2 | ② | Installation et copie du code à chaque tâche, dépendance PyPI, port HTTP, ordre de démarrage, débogage distant. |
| 3 | ③ | Tout ce qui précède, plus un protocole de communication à écrire. |

## Décision

**Option ①.** Première en cohérence, première en simplicité, troisième en
sécurité — mais sur un critère où l'écart avec la deuxième est faible, les
commandes issues du LLM atterrissant de toute façon dans le conteneur.

Son seul coût réel, la dualité des outils, se ramène à **une seule méthode**
partagée : `exec(command, workdir, timeout) -> CommandResult`, que
`DockerManager` possède déjà et qu'un `LocalRunner` implémente en une
vingtaine de lignes. Les sept outils de la section V.5 n'ont alors qu'un seul
corps, et le choix se fait en une ligne au démarrage du serveur :

```python
testbed = os.environ["TESTBED_PATH"]                  # toujours present
container = os.environ.get("AGENT_SMITH_CONTAINER")   # mode agent seulement

runner = DockerManager(...) if container else LocalRunner(testbed)
```

Pas de conteneur nommé : on est dans le test du correcteur, lecture locale.
C'est le seul embranchement de toute l'affaire, et il est au démarrage, pas
dans les outils.

Bénéfice décisif : **le code que le correcteur valide est littéralement celui
que l'agent exécute.** Avec deux implémentations séparées, on pourrait passer
le test isolé et échouer en production — ou l'inverse — à cause d'une
différence de format de sortie, et ne s'en apercevoir qu'en lisant un journal
à la trentième itération.

### Conditions de révision

- Si la dualité s'avère plus coûteuse que prévu à l'usage, **l'option ②** est
  le repli : c'est la seule qui l'élimine vraiment.
- **L'option ③** reste la plus sûre et le sujet l'autorise, mais elle demande
  de réécrire le transport de la sandbox pour un gain de sécurité que la
  sandbox est précisément censée fournir seule.

### Mesures à l'appui

Relevées le 16 décembre 2026 sur les images `sympy__sympy-13480` et
`pydata__xarray-4629` :

| Image | env `testbed` | env de base | `pip install fastmcp` dans `testbed` |
|---|---|---|---|
| sympy-13480 | 3.9.20 | 3.11.5 | impossible (exige ≥ 3.10) |
| xarray-4629 | 3.10.15 | 3.11.5 | 7 s |

Installation dans l'environnement de base de sympy : 9 s, environ 60 paquets,
138 Mo, avec un conflit `pyopenssl 23.2.0` / `cryptography 51.0.1`.
