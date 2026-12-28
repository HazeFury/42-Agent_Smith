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
- `SIGKILL` arrive 10 s après `SIGTERM`. Si le nettoyage n'est pas fini, le
  conteneur peut rester.

---

## 4. Problème annexe : la réponse en retard

Si une exécution était interrompue, la réponse du worker arrivait trop tard et
était prise pour celle de l'exécution suivante. Désormais, un worker qui doit
encore une réponse est redémarré. Ses variables sont perdues.

---

## 5. Résumé

| Situation | Agents | REPL (`uv run sandbox`) |
|---|---|---|
| `SystemExit` levée par le code | Boucle arrêtée, solution écrite | Session fermée, avec le code demandé |
| `KeyboardInterrupt` levée par le code | Boucle arrêtée, solution écrite | Message affiché, la session continue |
| Ctrl+C | Nettoyage, code 130 | Pendant la saisie : ligne annulée. Pendant une exécution : arrêt, code 130 |
| `SIGTERM` | Nettoyage, code 143 | Nettoyage, code 143 |

Les codes 130 et 143 valent 128 + le numéro du signal (`SIGINT` = 2,
`SIGTERM` = 15).

**Tests :** `tests/test_shutdown.py`, `tests/test_loop.py`,
`tests/test_sandbox_security.py`, `tests/test_sandbox_core.py`,
`tests/test_sandbox_cli.py`, `tests/test_mbpp_tools.py`.
