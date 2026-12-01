# Alternatives à `multiprocessing` avec `fork`

Comment créer le processus qui exécute le code écrit par le LLM ?

## 1. En bref

- La sandbox utilise aujourd'hui `multiprocessing` avec `fork`
  (`src/sandbox/core.py`).
- `fork` est rapide et simple, mais il **copie le processus parent**, secrets
  compris.
- **Recommandation : passer à `spawn`.** Le code existant reste en grande
  partie utilisable et le worker ne reçoit plus la mémoire du parent.
- **Aucune de ces méthodes ne sécurise à elle seule la sandbox.** Les
  restrictions exigées par le sujet restent à écrire.
- Aucun changement dans la boucle agentique : elle appelle `execute(code)` et
  lit un `ExecutionResult`.

## 2. Le vocabulaire

| Terme | Signification |
| :--- | :--- |
| **Parent** | Le processus de l'agent : boucle, client LLM, clés d'API |
| **Worker** | Le processus qui exécute le code généré |
| **Pipe** | Le « tuyau » par lequel parent et worker échangent des messages |
| **Hériter** | Recevoir automatiquement quelque chose du parent |
| **`pickle`** | Conversion d'un objet Python en octets pour l'envoyer à un autre processus |

## 3. Le point de départ : `fork`, la photocopie

Le worker est une copie du parent au moment de sa création.

```
PARENT : api_key, client HTTP, historique
   │ fork
   ▼
WORKER : api_key, client HTTP, historique
```

**Avantages**

- Démarrage quasi instantané.
- Les fonctions (dont les outils) sont disponibles dans le worker sans
  conversion.
- Code court.

**Limites**

- Le worker reçoit les clés d'API, les variables d'environnement, les objets
  en mémoire et les gestionnaires de signaux.
- Le worker est recréé après un timeout ou un crash : il copie alors le parent
  tel qu'il est à ce moment-là, client HTTP compris. Créer la sandbox en premier
  ne protège que le premier worker, et seulement de ce qui n'existe pas encore.
- `fork` ne copie qu'un thread. Si le parent en a plusieurs (client MCP dans un
  thread dédié), le worker peut se bloquer.
- Un outil copié qui utilise une connexion ouverte par le parent ne fonctionne
  pas pour autant : la connexion doit rester dans le parent.
- N'existe pas sous Windows.

## 4. Les alternatives

### 4.1 `spawn`, la page blanche

Un nouvel interpréteur Python démarre et ne reçoit que ce qu'on lui transmet.

```
PARENT : api_key, client HTTP, historique
   │ spawn : config + pipe
   ▼
WORKER : config + pipe
```

**Avantages**

- La mémoire du parent n'est pas copiée.
- Pas de connexions du client LLM partagées.
- Pas de blocage dû aux threads du parent.
- Les gestionnaires de signaux ne sont pas hérités.
- Chaque démarrage, même après un timeout, part du même état.

**Limites**

- Les **variables d'environnement sont toujours transmises** : il faut les
  effacer dans le worker.
- Le module principal est **réimporté** dans le worker : un `load_dotenv()`
  placé au niveau du module y recharge les clés.
- Tout ce qui est transmis doit être compatible avec `pickle`.
- Le point d'entrée doit être protégé par `if __name__ == "__main__":`.
- Démarrage plus lent.

**Changements à prévoir**

```python
# src/sandbox/core.py
self._mp_context = multiprocessing.get_context("spawn")

# au début de _worker_entrypoint
os.environ.clear()

# src/main.py : load_dotenv() passe du niveau module à la fonction principale
```

### 4.2 `forkserver`, le modèle vierge

Un petit processus serveur, lancé dans un interpréteur neuf, crée les workers en
se copiant lui-même.

```
PARENT ──demande──► SERVEUR (vierge) ──fork──► WORKER
```

**Avantages**

- Les workers ne copient pas la mémoire du parent.
- Le serveur ne porte pas les threads du parent.
- Démarrage rapide si les modules du worker sont préchargés dans le serveur
  (`set_forkserver_preload`).

**Limites**

- Le serveur reçoit les variables d'environnement présentes à son démarrage : il
  faut toujours les effacer.
- Tout ce qui est préchargé dans le serveur est copié dans les workers. Précharger
  un module qui lit les clés les redonne aux workers.
- Le module principal peut être réimporté, et les arguments passent par
  `pickle`, comme avec `spawn`.
- Une pièce de plus à comprendre et à déboguer.
- Réservé à Unix.

### 4.3 `subprocess` avec `python -I`, le recrutement externe

On lance soi-même un programme Python séparé, en choisissant exactement son
environnement.

```python
subprocess.Popen(
    [sys.executable, "-I", WORKER_PATH],
    env={"PATH": os.environ.get("PATH", "")},  # aucune clé d'API
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
)
```

L'option `-I` (mode isolé) ignore les variables `PYTHON*` et les paquets
installés pour l'utilisateur, et n'ajoute pas le dossier du script ou le dossier
courant aux chemins d'import. **Elle n'efface pas l'environnement** : c'est le
rôle de `env=`.

**Avantages**

- Ni la mémoire ni les secrets de l'environnement ne sont transmis : on part
  d'une liste vide et on ajoute le nécessaire.
- Le module principal du parent n'est pas réimporté.
- Contrôle précis des modules chargés dans le worker.

**Limites**

- Il faut écrire le protocole d'échange, par exemple un message JSON par ligne.
- La sortie du code exécuté ne doit pas se mélanger aux messages du protocole.
- Le code actuel de communication est à remplacer.
- Démarrage plus lent que `fork`.

Le dossier `proposition_beta/` (branche `proposition_beta`) explore cette
approche.

### 4.4 Le conteneur Docker, la pièce fermée à clé

Le worker tourne dans un conteneur. C'est le système qui impose les limites, par
exemple : pas de réseau (`--network none`), mémoire plafonnée (`--memory`),
disque en lecture seule (`--read-only`), utilisateur sans privilèges (`--user`).

**Avantages**

- Isolation nettement plus forte : contourner une restriction Python ne suffit
  pas pour sortir du conteneur.
- Réseau, fichiers et mémoire sont contrôlés par le système.

**Limites**

- Mise en place et communication plus complexes.
- Démarrage plus lent (non mesuré ici) et dépendance à Docker.
- Les exigences du sujet sur la sandbox (allowlist d'imports, de dossiers,
  builtins restreints) restent à implémenter.

C'est une **couche supplémentaire**, pas un remplacement.

### 4.5 À écarter : `exec` dans le parent ou dans un thread

Le code généré partagerait la mémoire de l'agent, et Python ne permet pas
d'arrêter de force un thread pris dans une boucle infinie. Le timeout et la
limite mémoire exigés deviendraient très difficiles à garantir.

## 5. Le bilan

| Critère | `fork` | `spawn` | `forkserver` | `subprocess -I` |
| :--- | :---: | :---: | :---: | :---: |
| Mémoire du parent copiée | Oui | Non | Non | Non |
| Environnement transmis | Tout | Tout | Celui du serveur | Choisi par `env=` |
| Risque lié aux threads du parent | Oui | Non | Non | Non |
| Gestionnaires de signaux hérités | Oui | Non | Non | Non |
| Module principal réimporté | Non | Oui | Possible | Non |
| `pickle` nécessaire pour le démarrage | Non | Oui | Oui | Non |
| Protocole à écrire | Faible | Faible | Faible | Complet |
| Effort depuis le code actuel | Aucun | Petit | Petit à moyen | Important |

### Temps de démarrage mesurés

Médiane de 20 démarrages sur la machine de développement, Python 3.13.1, worker
important `src.sandbox.core`.

| Méthode | Temps par worker |
| :--- | ---: |
| `fork` | environ 1 ms |
| `forkserver` avec préchargement | environ 5 ms |
| `forkserver` sans préchargement | environ 59 ms |
| `subprocess -I`, mêmes imports | environ 71 ms |
| `spawn` | environ 74 ms |
| `subprocess -I`, sans aucun import du projet | environ 7 ms |

Même dix démarrages en `spawn` coûtent moins d'une seconde sur les 120 s
accordées à une tâche MBPP. Ces valeurs dépendent de la machine, et le sujet
impose Python 3.10 : elles sont à revérifier avec cette version.

## 6. Ce qu'aucune méthode ne fait à notre place

| Exigence du sujet | Où l'implémenter |
| :--- | :--- |
| Imports autorisés | Analyse `ast` et `__import__` filtré |
| Builtins restreints | Dictionnaire `__builtins__` réduit |
| Fichiers limités | `open` contrôlé, chemins résolus avec `realpath` |
| Aucun réseau | Imports réseau refusés, `socket` neutralisé |
| Limite mémoire | `resource.setrlimit` dans le worker |
| Timeout | Surveillance par le parent (déjà en place) |

Les restrictions écrites en Python peuvent être contournées, par exemple en
explorant les classes avec `().__class__.__base__.__subclasses__()`. Chaque
protection doit avoir un **test d'attaque** qui vérifie le refus.

### Les outils MCP

Quelle que soit la méthode, la solution recommandée est de garder la connexion
dans le parent et de relayer les appels par le pipe :

```
worker : TOOL_CALL(nom, arguments)  ──►  parent : appelle le serveur MCP
worker : reprend l'exécution        ◄──  parent : TOOL_RESULT
```

Le temps passé dans l'outil ne doit pas compter dans le timeout de la sandbox.

## 7. Que choisir ?

| Priorité | Choix |
| :--- | :--- |
| Changer le moins de code | `spawn` |
| Redémarrages les plus rapides sans copier le parent | `forkserver` avec préchargement |
| Maîtriser précisément ce que reçoit le worker | `subprocess -I` |
| Isolation la plus forte | L'un des précédents, dans un conteneur |

**Recommandation : `spawn`**, avec l'environnement effacé dans le worker,
`load_dotenv()` sorti du niveau module et les outils MCP relayés par le pipe.

`fork` reste autorisé par le sujet. Le conserver demande de neutraliser tout ce
qui est hérité, sans pouvoir effacer proprement les secrets de la mémoire.
