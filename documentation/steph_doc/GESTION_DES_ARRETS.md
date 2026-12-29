# Bilan : Ctrl+C, `sys.exit()` et arrêt de l'agent

**En une phrase :** on n'ignore jamais une demande d'arrêt, et on range avant
de partir.

---

## 1. Ce que demande le sujet

- **Section V.2.2** : `KeyboardInterrupt` et `SystemExit` ne doivent pas être
  ignorées en silence par la sandbox. Elles doivent atteindre la boucle de
  l'agent, pour un arrêt propre.
- **Dépassement du temps** : la moulinette envoie `SIGTERM`, puis `SIGKILL`.
  Le conteneur Docker doit pouvoir être supprimé malgré tout.

| Mot | Sens |
|---|---|
| `SystemExit` | Exception levée par `sys.exit()` : le code demande l'arrêt |
| `KeyboardInterrupt` | Exception levée par défaut sur un Ctrl+C |
| `SIGINT` | Signal envoyé par Ctrl+C |
| `SIGTERM` | Signal « arrête-toi », que le programme peut intercepter |
| `SIGKILL` | Arrêt immédiat, impossible à intercepter |

---

## 2. Cas 1 : le code du LLM demande l'arrêt

**Pourquoi le ferait-il ?** Surtout par habitude : beaucoup de scripts Python
finissent par `sys.exit(main())`. Certains outils, comme `unittest.main()`,
l'appellent aussi d'eux-mêmes.

**Problème.** Ce code tourne dans un processus séparé, le *worker* de la
sandbox. L'agent recevait une simple erreur et continuait.

**Solution.**

1. Le worker envoie à l'agent un message `CONTROL_FLOW`.
2. `execute()` lève la même exception côté agent (`src/sandbox/core.py`).
3. La boucle s'arrête et note la raison (`src/core/loop.py`).
4. Le fichier de solution est quand même écrit, avec ses métriques.

**Exception : `run_tests` (MBPP).** Un `sys.exit()` dans le code testé donne
seulement un résultat en échec : il ne doit pas arrêter le serveur MCP.

**Limite.** Le LLM ne voulait souvent pas arrêter tout l'agent. Si la réponse
finale n'était pas encore donnée, la tâche est perdue. Nous suivons ici le
sujet.

---

## 3. Cas 2 : l'arrêt vient de l'extérieur

C'est un Ctrl+C, ou la moulinette qui coupe l'agent trop lent.

**Problème.** Par défaut, `SIGTERM` tue Python sur place, sans nettoyage. Le
conteneur Docker continue alors de tourner seul.

**Solution** (`src/core/shutdown.py`).

1. Le signal est transformé en exception, `ShutdownRequested`.
2. Python sort par le chemin normal : le conteneur est supprimé en quittant
   le bloc `with DockerManager(...)`.
3. Les Ctrl+C et `SIGTERM` suivants sont ignorés, pour ne pas couper le
   nettoyage.

**Limites.**

- Si le signal arrive pendant la résolution, la solution n'est pas écrite.
  Pour l'éviter, l'agent vise une fin avant la limite : 10 s de marge pour
  MBPP, 60 s pour SWE-bench.
- `SIGKILL` arrive 10 s après `SIGTERM`, même si le nettoyage n'est pas fini.
  C'est alors le cas 3 qui prend le relais.

---

## 4. Cas 3 : l'agent est tué par `kill -9`

**Problème.** `kill -9` envoie `SIGKILL` : l'agent meurt sur le coup, sans
pouvoir exécuter une ligne de plus. Il ne peut donc pas supprimer son
conteneur.

Le conteneur ne s'arrêtait pas non plus tout seul. Un conteneur vit tant que
sa commande principale tourne, et la nôtre était `tail -f /dev/null`, qui
attend pour toujours. Il restait donc allumé, sans propriétaire : c'est un
**conteneur orphelin**.

**Idée.** Puisque l'agent mort ne peut plus rien faire, le conteneur doit
s'arrêter de lui-même quand l'agent disparaît. C'est comme un appel
téléphonique : si la ligne coupe, le conteneur comprend qu'il n'y a plus
personne, et il s'éteint.

**Solution** (`src/tools/docker_manager.py`). Le conteneur est lancé ainsi :

```bash
docker run --rm --interactive --name <nom> <image> cat
```

| Élément | Rôle |
|---|---|
| `--interactive` | Ouvre la ligne : l'entrée du conteneur est reliée à l'agent |
| `cat` | Attend tant que la ligne est ouverte, s'arrête dès qu'elle coupe |
| `--rm` | Supprime le conteneur dès qu'il s'arrête |

Ce qui se passe après un `kill -9` :

1. L'agent meurt.
2. Linux ferme tout ce que l'agent avait ouvert, dont la ligne.
3. `cat` n'a plus rien à lire : il se termine, donc le conteneur s'arrête.
4. Docker supprime le conteneur, grâce à `--rm`.

Aucune de ces étapes n'a besoin de l'agent. C'est pour cela que la solution
résiste à `kill -9`.

**Pourquoi pas `--detach` ?** Cette option lance le conteneur et coupe le lien
avec lui. Il n'y aurait plus de ligne, donc plus rien pour le prévenir.

**Et le cas 2 ?** Il ne change pas : quand l'agent peut encore agir, `stop()`
supprime le conteneur avec `docker rm --force`.

**Vérifié** avec `agent_swebench.py` et une image SWE-bench : après un
`kill -9`, le conteneur a disparu en 0,15 s. Pour le refaire, lancer l'agent
sur une tâche, puis dans un autre terminal :

```bash
docker ps                          # le conteneur agent_smith_... tourne
pkill -9 -f -- "-m agent_swebench"
docker ps -a                       # il n'y est plus
```

**Limite.** Le conteneur dépend du processus `docker run`. Si on tue ce
processus pendant une tâche, le conteneur s'arrête aussi et la tâche échoue.

---

## 5. Problème annexe : la réponse en retard

Si une exécution était interrompue, la réponse du worker arrivait trop tard et
était prise pour celle de l'exécution suivante. Désormais, un worker qui doit
encore une réponse est redémarré. Ses variables sont perdues.

---

## 6. Résumé

| Situation | Agents | REPL (`uv run sandbox`) |
|---|---|---|
| `SystemExit` levée par le code | Boucle arrêtée, solution écrite | Session fermée, avec le code demandé |
| `KeyboardInterrupt` levée par le code | Boucle arrêtée, solution écrite | Message affiché, la session continue |
| Ctrl+C | Nettoyage, code 130 | Pendant la saisie : ligne annulée. Pendant une exécution : arrêt, code 130 |
| `SIGTERM` | Nettoyage, code 143 | Nettoyage, code 143 |
| `SIGKILL` (`kill -9`) | Mort immédiate, le conteneur s'arrête tout seul | Mort immédiate |

Les codes 130 et 143 valent 128 + le numéro du signal (`SIGINT` = 2,
`SIGTERM` = 15).

**Tests :** `tests/test_shutdown.py`, `tests/test_docker_manager.py`,
`tests/test_loop.py`,
`tests/test_sandbox_security.py`, `tests/test_sandbox_core.py`,
`tests/test_sandbox_cli.py`, `tests/test_mbpp_tools.py`.
