# Architecture SWE-bench : qui appartient à qui

Choix retenu (sujet V.4, option **b**) : la sandbox tourne **sur l'hôte**, et
les outils du serveur MCP font le pont vers le conteneur Docker avec
`docker exec`.

## Pourquoi l'option (a) a été écartée

Le sujet (section V.4) accepte deux approches, à condition que les contraintes
de sécurité de la sandbox soient appliquées dans les deux cas :

- **(a)** la sandbox est déployée *dans* le conteneur Docker ;
- **(b)** la sandbox tourne sur l'hôte, avec des outils MCP qui font le pont
  vers Docker. **C'est le choix retenu.**

| | (a) sandbox dans le conteneur | (b) sandbox sur l'hôte |
|---|---|---|
| Qui touche au repo | le code du LLM, directement | seulement les outils MCP |
| Sécurité de l'hôte | meilleure : un mur de plus autour de la machine | repose sur les restrictions de la sandbox |
| Contenu des images | il faut y installer Python, la sandbox et `fastmcp` | rien à installer |
| Code déjà écrit | peu réutilisable tel quel | sandbox, client MCP et `DockerManager` existent |
| Communication | un canal à créer entre l'agent (hôte) et la sandbox (conteneur) | le client MCP existant suffit |

Raisons de l'écarter :

1. **Installation dans chaque image.** Chaque tâche a sa propre image. Il
   faudrait y installer notre code et ses dépendances, sans garantie que la
   version de Python de l'image le permette (risque non vérifié, à tester
   image par image).
2. **Un canal de plus à construire.** La boucle de l'agent reste sur l'hôte,
   car elle a besoin des clés API et d'Internet. Il faudrait donc relier
   l'agent à une sandbox qui se trouve de l'autre côté de la paroi du
   conteneur.
3. **Réutilisation du travail existant.** L'agent MBPP fonctionne déjà avec
   une sandbox sur l'hôte et un serveur MCP. L'option (b) prolonge cette
   architecture : seuls le serveur MCP SWE-bench et le câblage Docker restent
   à écrire.

Ce que l'on perd avec (b) : le mur de sécurité supplémentaire du conteneur
autour du code du LLM. Ici, ce code s'exécute sur l'hôte et n'est retenu que
par la sandbox (imports autorisés, pas de réseau, dossiers limités, mémoire
limitée), que le sujet impose de toute façon dans les deux cas.

## Schéma

![Architecture SWE-bench : les trois zones et le trajet d'un appel d'outil](swebench_architecture.svg)

Les flèches numérotées suivent le trajet d'un appel d'outil, de la boucle de
l'agent jusqu'au dépôt, puis le retour en pointillés.

## Qui possède quoi

| Élément | Zone | Appartient à | Arrêté par |
|---|---|---|---|
| Boucle, `DockerManager`, client MCP | 1 | programme principal | lui-même |
| Sandbox (worker) et serveur MCP | 1 | programme principal (processus enfants) | lui, ou `killpg` |
| Client Docker | 2 | le système (un simple programme) | s'arrête seul après chaque commande |
| Démon Docker | 3 | le système | indépendant du programme |
| **Conteneur** | 3 | **le démon** | **uniquement `docker rm`** |

## Les trois idées à retenir

1. **Le serveur MCP est la seule porte** entre le code du LLM et le conteneur.
2. **Le client Docker transmet, le démon exécute, le conteneur subit** : les
   ordres `run`, `exec` et `rm` *visent* le conteneur.
3. **Le conteneur est hors de la zone 1** : si le programme est tué, il
   survit. C'est pourquoi `DockerManager.stop()` doit s'exécuter dans un
   `finally` avant la fin (le sujet exige ce nettoyage, section V.4 et VI.1).


## Le trajet complet, raconté

Le récit suit une tâche réelle, `sympy__sympy-13480`, de bout en bout. Les
chiffres cités sont ceux mesurés sur cette tâche.

### Avant le premier mot : la mise en place

La moulinette lance le programme et déclenche son chronomètre : **900
secondes**, pas une de plus. Tout ce qui suit est prélevé sur ce budget, y
compris le démarrage de l'interpréteur Python — c'est pourquoi
`agent_swebench.py` relève `T0` avant même d'importer le projet.

Le programme lit `task.json` et y trouve l'issue GitHub, le nom d'une image
Docker et un script d'évaluation. Il installe ses gestionnaires de signaux :
à partir de maintenant, un `SIGTERM` de la moulinette deviendra une exception
Python, et non une mort sèche — c'est la seule façon de garantir que le
conteneur sera supprimé.

Puis `DockerManager.start()` entre en scène. Il vérifie que l'image est sur
le disque, et démarre un conteneur nommé `agent_smith_sympy__sympy-13480_<pid>`
avec `tail -f /dev/null`, une commande qui ne fait rien mais ne se termine
jamais : c'est elle qui maintient le conteneur allumé. Opération mesurée à
**0,2 seconde** quand l'image est déjà là — et à plusieurs minutes si elle
manque, ce qui condamnerait presque sûrement la tâche.

Le serveur MCP démarre à son tour dans son propre processus, la sandbox lance
son worker, et le manuel des outils est généré à partir des schémas que le
serveur MCP déclare. L'agent est prêt. Il n'a encore rien dit au modèle.

### Le premier envoi

La boucle construit deux messages. Le premier est le prompt système : les
règles du jeu, le manuel des outils, le format de réponse attendu
(`Thought`, puis un unique bloc de code). Le second est l'énoncé — ici, une
issue de 430 caractères qui rapporte un `NameError: name 'cotm' is not
defined` à la ligne 590 d'un fichier de sympy.

Environ mille jetons partent vers l'API. Le compteur d'itérations passe à 1 ;
il en reste 29.

### Tour 1 — chercher

Le modèle répond deux phrases de réflexion, puis du code Python :

```python
print(search_code("cotm", "*.py"))
```

Ce code n'est pas exécuté là où il a été écrit. L'extracteur le sort de la
réponse, la boucle le remet à la sandbox, qui le fait tourner dans son worker
isolé. Quand le worker rencontre `search_code`, il n'exécute rien lui-même :
il envoie un message JSON au processus parent, qui le relaie au serveur MCP,
qui lance `docker exec`. Le client Docker transmet au démon, le démon exécute
le `grep` dans le conteneur, et la réponse refait le chemin en sens inverse —
quatre frontières de processus à l'aller, quatre au retour, pour une seule
ligne de code.

L'observation qui revient est courte et décisive :

```
/testbed/sympy/functions/elementary/hyperbolic.py:590:     if cotm is S.ComplexInfinity:
/testbed/sympy/functions/elementary/trigonometric.py:1307:    cotm = cot(m)
```

Un fichier *lit* `cotm`, un autre l'*assigne*. Le symbole n'existe donc pas
là où il est utilisé.

### Tour 2 — lire

Le modèle demande le contexte :

```python
print(read_file("/testbed/sympy/functions/elementary/hyperbolic.py", 585, 595))
```

L'outil répond au format `cat -n`, indentation préservée au caractère près —
détail qui n'en est pas un : si les espaces étaient abîmés, l'édition du tour
suivant produirait un fichier Python invalide.

```
   589	                    cothm = coth(m)
   590	                    if cotm is S.ComplexInfinity:
```

La ligne 589 crée `cothm`, la ligne 590 lit `cotm`. Un `h` manquant.

### Tour 3 — corriger

```python
print(edit_file(
    "/testbed/sympy/functions/elementary/hyperbolic.py",
    "if cotm is S.ComplexInfinity:",
    "if cothm is S.ComplexInfinity:",
))
```

L'outil compte d'abord les occurrences de la chaîne recherchée. Il en trouve
exactement une, et remplace. S'il en avait trouvé zéro ou trois, il aurait
refusé et expliqué pourquoi — mieux vaut un refus clair qu'une modification
à trois endroits dont le modèle n'aurait pas conscience.

Le fichier est modifié **dans le conteneur**. Sur l'hôte, rien n'a bougé.

### Tour 4 — vérifier

```python
print(run_tests())
```

C'est le tour le plus coûteux, et celui où une erreur de conception se paie
cher. L'outil écrit le `eval_script` de `task.json` dans un fichier, le copie
dans le conteneur avec `docker cp`, et le lance.

Le script active conda, applique les tests de référence — en restaurant
d'abord le fichier de tests, ce qui rend toute tentative de tricher sur les
tests sans effet — puis exécute la suite. Il crache **9 007 lignes**, soit
environ **119 000 jetons** : 40 % du budget total de la tâche, en un seul
appel.

L'outil n'en renvoie que la portion encadrée par `>>>>> Start Test Output` et
`>>>>> End Test Output` : **74 lignes, environ 1 000 jetons**. Un facteur 117.
C'est cette troncature, et elle seule, qui rend la tâche faisable.

Ce qui remonte au modèle tient en une ligne :

```
================== tests finished: 45 passed, in 3.31 seconds ==================
```

### Tour 5 — livrer

```python
final_answer(get_patch())
```

`get_patch()` fait un `git add -A` — sans quoi un fichier nouvellement créé
resterait invisible — puis `git -c core.fileMode=false diff HEAD`. Il renvoie
un diff unifié de sept lignes.

`final_answer`, lui, n'est pas un outil MCP. C'est une fonction que la
sandbox injecte elle-même dans l'espace de noms, et elle ne retourne jamais :
elle lève un `FinalAnswerSignal`, qui hérite de `BaseException` précisément
pour qu'un `except Exception` écrit par le modèle ne puisse pas l'avaler.

Le signal remonte du worker vers la sandbox, qui le traduit en un
`ExecutionResult` portant `is_final_answer=True` et le patch. La boucle voit
le drapeau et s'arrête. Cinq itérations sur trente ; le reste du budget n'est
pas dépensé.

### La sortie

Un `SolutionOutput` est écrit en JSON : le patch, le nombre d'itérations, les
jetons consommés à l'entrée et à la sortie, la durée totale, et surtout le
journal complet — pour chaque tour, le prompt envoyé, la réponse brute du
modèle, le code remis à la sandbox et l'observation obtenue. Le sujet exige
cette traçabilité (section VI.4.1) : elle permet de vérifier que la tâche a
été résolue par exploration réelle, et non par un correctif mémorisé.

### Le nettoyage, qui n'est pas optionnel

En quittant le bloc `with`, `DockerManager.stop()` exécute
`docker rm --force`. Le conteneur disparaît, et avec lui tout processus qui
aurait survécu à l'intérieur.

Cette ligne compte plus qu'il n'y paraît. Le conteneur appartient au démon
Docker, pas au programme : si l'agent meurt sans la jouer, le conteneur
continue de tourner, consomme plusieurs gigaoctets, et peut faire échouer les
tâches suivantes. C'est la raison d'être du `SIGTERM` converti en exception
au tout début : il ouvre la dernière fenêtre où ce nettoyage est encore
possible.

### L'épilogue

La moulinette relit le `solution.json`, applique le patch dans un conteneur
neuf, relance les tests de référence, et vérifie que les compteurs tiennent
dans les limites : 30 itérations, 300 000 jetons d'entrée, 10 000 de sortie,
900 secondes.

Cinq itérations, un diff d'une ligne utile, et une tâche résolue.

> **État actuel du code.** La couche MCP est écrite et testée :
> `src/mcp/client.py` (transports stdio et HTTP, interface synchrone
> au-dessus de `fastmcp`), `src/mcp/bridge.py` (`build_tools_namespace`,
> qui transforme les outils distants en fonctions Python appelables dans la
> sandbox) et `src/mcp/dynamic_manual.py` (`build_manual`, qui génère le
> manuel injecté dans le prompt à partir des schémas déclarés par le
> serveur). Le serveur MBPP, `mcp_tools_mbpp.py`, fonctionne sur cette base.
>
> Ce qui reste à écrire est **`mcp_tools_swebench.py`** : le serveur qui
> expose les outils de la section V.5 et s'appuie sur `DockerManager` pour
> atteindre le conteneur. Le schéma ci-dessus décrit donc l'architecture
> telle qu'elle est câblée, avec une seule case encore vide.
