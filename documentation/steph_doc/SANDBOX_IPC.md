# Bac à sable : `multiprocessing` ou `subprocess` ?

**Décision** : abandonner `multiprocessing` au profit de `subprocess` pour la
communication parent ↔ worker, et remplacer le pickle par du JSON à longueur
préfixée.

**Pourquoi en une phrase** : `multiprocessing` est conçu pour faire coopérer
des processus *de confiance mutuelle* ; or ici l'un des deux processus exécute
par construction du code hostile. Le canal de retour de `multiprocessing`
transporte du pickle, c'est-à-dire des instructions exécutables, et il est lu
par le processus privilégié.

**Ce que ça coûte** : environ 12 ms de démarrage par worker au lieu de 1 ms, et
un protocole d'échange à écrire à la main. Ces deux prix sont détaillés en
section 4 ; ils sont réels et assumés.

Document rédigé pour l'équipe et la soutenance. Mesures faites le 30 novembre
2026 sur la machine de développement, Python 3.13, Linux.

---

## 1. Ce qu'est un pickle, et pourquoi c'est le cœur du problème

`pickle` est le format de sérialisation natif de Python : il transforme un
objet en octets et inversement.

Le point décisif : **un pickle n'est pas une donnée, c'est un programme.** Le
format est une suite d'instructions pour une petite machine virtuelle qui
reconstruit l'objet. Parmi ces instructions figurent « importe tel module » et
« appelle tel objet avec tels arguments ».

Donc `pickle.loads(octets)` ne *lit* pas des octets : il **exécute** les
instructions qu'ils contiennent. La documentation CPython le signale par un
avertissement explicite — ne jamais désérialiser un pickle provenant d'une
source non fiable.

| | JSON | pickle |
| --- | --- | --- |
| Nature | données inertes | instructions exécutables |
| Pire cas sur une entrée malveillante | erreur de parsing | exécution de code arbitraire |
| Peut reconstruire n'importe quel objet | non | oui, en important et en appelant |
| Lisible dans un log, débogable | oui | non |

---

## 2. Les problèmes posés par `multiprocessing`

### 2.1 Le canal de retour est du mauvais côté de la frontière de confiance

`multiprocessing.Pipe` sérialise avec pickle : `conn.send()` pickle,
`conn.recv()` dépickle.

Dans `src/sandbox/core.py`, le parent exécute :

```python
response = self._parent_conn.recv()   # ligne 288
```

Le processus **parent** — celui qui n'a aucune restriction, qui détient les
clés d'API et le client LLM — désérialise un message fabriqué du côté où
tourne le code non fiable.

Le principe d'un bac à sable est que l'information remonte du dangereux vers le
sûr **sous forme de données inertes**. Ici le canal de retour est capable de
porter des instructions. Le verrou est posé du mauvais côté de la porte.

Et le code du LLM tourne dans le même processus que l'objet `Connection` : ce
qui partage votre espace mémoire n'est pas isolé de vous.

### 2.2 `fork` commence par copier tous les secrets dans l'espace non fiable

```python
self._mp_context = multiprocessing.get_context("fork")   # ligne 163
```

`fork` ne démarre pas un processus neuf : il **duplique le processus parent**.
L'enfant hérite de sa mémoire et de ses descripteurs de fichiers ouverts.
Concrètement, le code du LLM démarre dans un processus qui contient déjà :

- les variables d'environnement, donc les clés d'API ;
- le client LLM et ses objets, connexions comprises ;
- tous les descripteurs ouverts par le parent.

Un bac à sable qui commence par recopier les secrets du programme dans
l'espace non fiable part avec un handicap structurel, quels que soient les
verrous ajoutés ensuite.

### 2.3 `terminate()` ne tue que l'enfant direct

À l'expiration du délai, `src/sandbox/core.py` appelle `terminate()` puis
`kill()` sur le worker. Ces appels visent **un seul PID**. Un processus lancé
par le code du LLM survit à son parent et continue de consommer du CPU et de la
mémoire pendant tout le reste du benchmark.

Il manque un groupe de processus (`start_new_session=True`) et un
`os.killpg()`, que `multiprocessing` n'expose pas.

### 2.4 `fork` dans un programme qui utilise des threads ou `asyncio`

`fork` ne duplique que le thread appelant, mais copie l'état de tous les
verrous détenus par les autres. CPython documente cette combinaison comme
instable et peut émettre un `DeprecationWarning`. Or la boucle agentique est
déjà asynchrone et le client MCP le sera aussi : c'est exactement la
configuration à éviter.

### 2.5 Les verrous du sujet ne sont pas appliqués

`SandboxConfig` est bien transmise au worker, mais dans
`_worker_entrypoint()` (ligne 89) le paramètre `config` **n'est utilisé nulle
part dans le corps de la fonction**. Il est reçu puis ignoré.

| Verrou exigé (sujet § V.2, `exam_sandbox.sh`) | `src/sandbox/` |
| --- | --- |
| Allowlist d'imports | non appliquée |
| `__builtins__` assaini (`eval`, `exec`, `compile`) | non — `exec` sert à lancer le code |
| Restriction du système de fichiers | non appliquée |
| Limite mémoire | non appliquée |
| Coupure réseau | non appliquée |
| Analyse statique préalable | absente |
| Timeout d'exécution | **appliqué** |

Ce point n'est pas imputable à `multiprocessing` : c'est un travail non fait,
qui resterait à faire avec n'importe quel transport. Il est listé ici parce
qu'il change l'évaluation du coût de migration — il n'y a pas de verrou
existant à réécrire, il y a des verrous à écrire.

### 2.6 Le timeout perd l'information utile

`poll(timeout)` interrompt seulement **l'attente du parent**. Le parent tue
ensuite le worker et le relance, donc :

- la sortie partielle produite avant le dépassement est perdue ;
- le namespace est détruit, alors que le sujet demande qu'il persiste entre les
  étapes ;
- le modèle reçoit un message d'erreur sans aucune trace de ce qu'il avait
  affiché, ce qui l'empêche de corriger une boucle infinie.

### 2.7 MCP devient structurellement impossible

Le sujet impose que le bac à sable **possède** le client MCP et que la durée
des appels d'outils **ne compte pas** dans le timeout d'exécution. Avec ce
design :

- les outils passent par `tools_namespace`, donc par pickle — un client MCP
  réel (sockets, boucle d'événements) n'est pas picklable ;
- pendant l'exécution, le parent est bloqué dans `poll(timeout)` : il ne peut
  pas servir une demande d'outil venant de l'enfant. Les deux s'attendent
  mutuellement, c'est un interblocage.

---

## 3. Pourquoi `subprocess` répond à ces points

| | `multiprocessing` (fork) | `subprocess` (`python -I`) |
| --- | --- | --- |
| État initial de l'enfant | copie du parent | interpréteur neuf |
| Variables d'environnement | héritées | fixées explicitement via `env=` |
| Descripteurs de fichiers | hérités | choisis un par un |
| Format du canal | pickle | JSON à longueur préfixée |
| Pire cas sur message malveillant | exécution de code | erreur de parsing |
| Groupe de processus | non | `start_new_session=True` + `killpg` |
| Chemins d'import implicites | actifs | coupés par `-I` |
| Objets non sérialisables | impossibles à passer | sans objet : on passe des appels |

Les quatre gains décisifs :

1. **L'enfant ne sait rien.** Il démarre sur un interpréteur vide, avec un
   environnement purgé. Les clés d'API ne sont jamais présentes dans son espace
   mémoire. `-I` coupe en plus `PYTHONPATH` et le répertoire courant comme
   sources d'import, ce qui ferme la pose d'un faux module.
2. **Le canal ne transporte que des données.** Un message malformé produit au
   pire une exception de parsing côté parent. La frontière de confiance est
   remise dans le bon sens.
3. **La destruction est complète.** L'enfant est seul dans sa session ; à
   l'échéance dure, `os.killpg()` emporte ses descendants.
4. **Le RPC d'outils devient possible.** Le worker demande un appel d'outil par
   message, le parent l'exécute et répond ; la minuterie du worker est mise en
   pause pendant ce temps, conformément au sujet.

À quoi s'ajoutent les sept verrous, écrits en bibliothèque standard
uniquement : analyse AST préalable, `__builtins__` par allowlist, `__import__`
filtré, `open` restreint aux `allowed_directories` après résolution canonique
(`realpath`, donc les liens symboliques ne contournent rien),
`RLIMIT_AS`/`RLIMIT_DATA`, réseau coupé, et un timeout à deux niveaux (signal
souple qui préserve la sortie partielle et le namespace, puis échéance dure qui
tue le groupe).

---

## 4. Les difficultés créées par ce choix

Cette section est le vrai contenu du débat. `subprocess` n'est pas gratuit.

### 4.1 Le démarrage est douze fois plus lent

Aller-retour complet, création du worker incluse, médiane sur 15 essais :

| Transport | Médiane | Minimum |
| --- | --- | --- |
| `fork` + `Pipe` (pickle) | **1,0 ms** | 0,6 ms |
| `subprocess` `python -I` + JSON | **12,6 ms** | 11,8 ms |

`fork` est rapide parce qu'il ne fait presque rien : la copie de mémoire est
paresseuse et l'interpréteur est déjà chargé. `subprocess` paie un démarrage
d'interpréteur complet.

En valeur absolue cela reste négligeable : sur MBPP, un worker par tâche fait
environ 6 secondes sur l'ensemble du benchmark, face à un budget de 120 s par
tâche. Mais c'est bien un facteur 12, et il faut l'assumer plutôt que le
cacher. C'est aussi la raison pour laquelle le worker est **persistant** : on
paie ce démarrage une fois par tâche, pas une fois par itération.

### 4.2 Il faut écrire son propre protocole

`multiprocessing` donne `send()` et `recv()` qui marchent du premier coup. Avec
`subprocess` on hérite d'un flux d'octets sans structure, et il faut traiter
soi-même :

- le cadrage des messages (ici : 4 octets de longueur en gros-boutien, puis le
  JSON) ;
- la lecture partielle — un `read()` peut rendre moins d'octets que demandé ;
- une taille maximale de trame, sans laquelle un worker bavard ferait exploser
  la mémoire du parent ;
- les échéances de lecture, pour ne pas attendre indéfiniment un worker mort.

C'est `protocol.py`, 138 lignes. Du code simple mais à tester sérieusement :
une erreur de cadrage désynchronise le canal et se diagnostique mal.

### 4.3 Les objets ne traversent plus

Avec `fork`, injecter des outils dans le namespace du worker se fait par
affectation : les objets sont déjà là. Avec `subprocess`, **rien ne traverse**.

Il faut donc remplacer chaque outil par un objet mandataire côté worker, qui
émet un message « appelle tel outil avec tels arguments » et attend la réponse.
Mécaniquement, cela impose :

- de ne passer que des arguments sérialisables en JSON — les outils MCP
  respectent cette contrainte, mais c'est une limite réelle du design ;
- de générer dynamiquement les signatures des outils depuis les schémas du
  serveur MCP pour construire le manuel du modèle ;
- de gérer les erreurs d'outil comme des messages, pas comme des exceptions
  Python qui remonteraient naturellement.

### 4.4 Rendre le projet importable depuis un interpréteur isolé

`-I` coupe les chemins d'import implicites — c'est précisément ce qu'on veut
contre le code du LLM, mais le worker lui-même doit pouvoir importer ses
propres modules. Il faut donc rétablir explicitement la racine du projet dans
`sys.path` au démarrage du worker, avant tout import, et uniquement celle-là.

Conséquence annexe : tout module importé par le worker doit rester léger. C'est
la raison pour laquelle la règle d'allowlist vit dans un fichier sans
dépendance — voir la note en tête de `src/core/allowlist.py`.

### 4.5 L'hygiène des descripteurs de fichiers

Le canal de protocole et la sortie standard du code du LLM partagent le même
descripteur 1 si l'on n'y prend pas garde : un simple `print()` dans le code du
modèle injecterait du texte au milieu des trames et casserait le canal.

Le worker doit donc, au démarrage, dupliquer le descripteur 1 vers un canal
privé réservé au protocole, puis rediriger le descripteur 1 vers le descripteur
2. C'est correct mais contre-intuitif, et c'est le genre de détail qu'un
relecteur ne devine pas.

### 4.6 Le cycle de vie des processus est à gérer à la main

`multiprocessing` offre `daemon=True`, `join()`, `is_alive()` et nettoie à la
sortie. Avec `subprocess` il faut écrire :

- la création de session et la destruction par groupe ;
- un délai de grâce entre `SIGTERM` et `SIGKILL` ;
- la récupération des processus zombies ;
- la détection d'un worker mort en cours de lecture, et son redémarrage avec un
  message explicite pour le modèle ;
- un verrou, parce que deux `execute()` concurrents sur le même worker
  corrompraient le canal.

### 4.7 Le timeout à deux niveaux est plus subtil

Le signal souple (`SIGALRM`) interrompt le code du LLM à l'intérieur du worker,
récupère la sortie partielle et **préserve le namespace**. L'échéance dure côté
parent n'intervient que si le worker ne répond plus du tout. Il faut en plus
mettre la minuterie en pause pendant les appels d'outils.

C'est bien meilleur pour le modèle, qui reçoit une observation exploitable au
lieu du silence. Mais il y a deux horloges à tenir cohérentes, et un signal
peut tomber à un endroit arbitraire du code — y compris dans le gestionnaire
d'un autre signal.

### 4.8 Le débogage est moins direct

Le worker est un autre interpréteur : pas de point d'arrêt partagé, pas de
traceback qui remonte tout seul. Les traces doivent être transformées en texte
dans l'enfant puis transportées comme données. Les tests sont plus lents aussi,
puisqu'ils lancent de vrais processus — la suite complète prend environ 25
secondes.

### 4.9 Plus de code à maintenir

| | Lignes |
| --- | --- |
| `src/sandbox/core.py` (transport seul, aucun verrou) | 375 |
| `proposition_beta/sandbox/` (transport + 7 verrous + MCP + CLI) | 2 738 |

La comparaison brute est trompeuse : l'essentiel de l'écart finance les verrous
et MCP, absents de la version actuelle. La part imputable au seul changement de
transport est `protocol.py` (138 lignes) plus la gestion du cycle de vie dans
`core.py` et le code de démarrage de `worker.py` — de l'ordre de 300 à 400
lignes supplémentaires. C'est le prix honnête de la migration.

### 4.10 Dépendance au POSIX

`SIGALRM`, `setrlimit`, `killpg` et `start_new_session` sont des mécanismes
POSIX. Le bac à sable ne fonctionnera pas sous Windows. Le sujet cible Linux et
`exam_sandbox.sh` aussi, donc c'est sans conséquence ici, mais c'est un choix
qui ferme une porte.

---

## 5. Ce que cette solution ne prétend pas être

Honnêteté intellectuelle, utile pour la soutenance : un bac à sable écrit en
bibliothèque standard **n'est pas une prison**. Le sujet interdisant les
dépendances externes, on ne peut utiliser ni `seccomp`, ni espaces de noms, ni
conteneur.

Ce qui tient réellement :

- la frontière de processus, avec un environnement purgé ;
- les limites du noyau (`setrlimit`), que le code du LLM ne peut pas relever ;
- l'absence de réseau ;
- la destruction par groupe de processus.

Ce qui relève de la défense en profondeur, pas d'une garantie :

- l'analyse AST et les `__builtins__` assainis. Ce sont des filtres sur le code
  Python, dans le même processus que ce code. Ils arrêtent l'accidentel et le
  classique, et ils donnent au modèle un message d'erreur utile, mais on ne
  peut pas prouver leur exhaustivité.

La conclusion opérationnelle est que la sécurité repose sur **ce qui est hors
du processus**, et que les filtres internes sont une couche de confort et de
pédagogie. C'est exactement l'inverse de la version actuelle, où tout le poids
reposerait sur des filtres internes qui ne sont pas encore écrits.

---

## 6. Verdict

`multiprocessing` optimise le **partage** entre processus : mémoire copiée,
objets transmis, canal capable de reconstruire n'importe quoi. Un bac à sable
exige la **séparation**. Les deux objectifs sont directement opposés, et aucune
quantité de verrous ajoutés par-dessus ne corrige le choix du transport.

L'architecture retenue dans `src/sandbox/core.py` — worker persistant piloté
par messages, namespace préservé entre les étapes, récupération après crash —
est la bonne et elle est conservée telle quelle. Seul le transport change.

Le prix à payer est de 12 ms par démarrage de worker, un protocole de 138
lignes et un cycle de vie de processus à écrire soi-même. Face à l'inversion de
la frontière de confiance et à l'impossibilité d'implémenter MCP conformément
au sujet, l'arbitrage ne paraît pas douteux.
