# Bilan : la gestion du temps dans Agent Smith

Ce document suit une tâche de bout en bout et dit, à chaque étape, **ce qui
est limité en temps, par quelle valeur, et pourquoi**. Il sépare ce que le
sujet impose de ce que nous avons choisi.

État vérifié le 30 décembre 2026 (commit `b1ba6da`), MBPP et SWE-bench. Les
valeurs viennent du code, pas de la documentation.

Version en image : [time_limits.svg](../time_limits.svg).

---

## 0. Vocabulaire : ce que chaque nom limite

Deux sortes de limites existent, et les noms de variables disent laquelle :

- une **durée** (`…_timeout_seconds`) : combien de temps peut durer **une
  opération**. Elle repart de zéro à chaque opération ;
- une **échéance** (`…_deadline`) : un **instant absolu** (`time.monotonic()`)
  après lequel plus rien ne doit courir. Elle est partagée par tout ce qui
  s'exécute dans la tâche.

| Nom | Fichier | Ce qu'il limite |
|---|---|---|
| `TIME_LIMIT_SECONDS` | `agent_*.py` | La **tâche entière** (imposé par le sujet) |
| `time_deadline` / `task_deadline` | `agent_*.py`, `core.py`, `client.py` | L'instant de fin de la **tâche** (T0 + limite − marge) |
| `LLM_CALL_TIMEOUT_SECONDS` | `agent_*.py` | **Un appel LLM** |
| `max_execution_time_seconds` | `SandboxConfig` | **Une exécution de code** dans le sandbox de l'agent |
| `remaining_task_seconds` | `SandboxRunner.execute` | Le temps de **tâche** qu'il reste, transmis à chaque exécution |
| `mcp_request_timeout_seconds` | `SandboxRunner` | **Une opération MCP** (connexion ou une requête) |
| `request_timeout_seconds` | `MCPClient` | Idem, côté client MCP |
| `effective_timeout_seconds` | `MCPClient._call` | Le délai réellement attendu : `min(request_timeout_seconds, task_deadline − maintenant)` |
| `step_timeout_seconds` | `run_tests` | **Une étape** : le code, ou un test seul |
| `run_tests_timeout_seconds` | `run_tests` | **Tout le `run_tests`** : le code plus tous les tests |
| `run_tests_deadline` | `run_tests` | L'instant de fin de ce `run_tests` |

---

## 1. Ce que le sujet impose

| Contrainte | MBPP | SWE-bench | Source |
|---|---|---|---|
| Durée totale d'une tâche | **120 s** | **900 s** | VI.1.1 / VI.1.2 |
| Début du chronomètre | juste avant le `Popen` de la moulinette | idem | `moulinette/__main__.py` |
| Sanction | `SIGTERM` sur le groupe de processus, puis `SIGKILL` **10 s** plus tard | idem | `src/core/shutdown.py` |
| Dépassement | tâche échouée, sans reprise | idem | sujet |
| Nettoyage Docker | sans objet | doit pouvoir s'exécuter malgré le signal | sujet |

**Le sujet ne fixe qu'une durée globale par tâche.** Tout le reste est un choix.

- Le chronomètre démarre **avant** nous : `uv`, les imports et la création de la
  sandbox sont déjà dans le budget.
- Les 10 s après `SIGTERM` ne servent pas à résoudre la tâche (déjà perdue) :
  uniquement au nettoyage.

---

## 2. Le trajet d'une tâche MBPP

```
t=0      Popen de la moulinette ───────────────────────  chronomètre du sujet
 │       uv run + imports                (0,15 à 0,7 s)
 ▼
T0       time_start = time.monotonic()                    agent_mbpp.py
 │       deadline = T0 + 120 − 10 = T0 + 110
 │
 │       ① build_clients, ② SandboxRunner (connexion MCP ≤ 20 s, worker ≤ 5 s)
 │
 │       ③ boucle, pour chaque itération (≤ 10) :
 │            ├ reste < 8 s ?  → arrêt
 │            ├ llm_timeout = reste − 3 s
 │            ├ RetryingClient.generate   ≤ llm_timeout, 30 s par appel
 │            └ sandbox.execute           ≤ min(30 s de code, reste)
 │                 └ requête MCP          ≤ min(20 s, reste)
 │                      └ run_tests       ≤ 15 s au total (10 s par étape)
 │
 │       ④ fermeture : worker, client MCP (≤ 5 s), clients HTTP
 │       ⑤ solution.to_file
 ▼
T0+110   deadline
T0+120   limite du sujet (SIGTERM)
T0+130   SIGKILL
```

### 2.1 Table des limites

| # | Quoi | Valeur | Origine | Pourquoi |
|---|---|---|---|---|
| 1 | Durée de la tâche | 120 s | **Sujet** | |
| 2 | Marge de sécurité | 10 s | Choix | Démarrage avant T0, fermeture, écriture du fichier |
| 3 | Échéance interne | T0 + 110 s | Choix | C'est un **instant** : rien ne peut le suspendre |
| 4 | Plancher LLM | 5 s | Choix | En dessous, un appel n'aboutit pas |
| 5 | Plancher sandbox | 3 s | Choix | En dessous, un `run_tests` ne finit pas |
| 6 | Seuil d'arrêt de la boucle | 8 s | Choix | 4 + 5 |
| 7 | Temps laissé au LLM | reste − 3 s | Choix | Le LLM ne mange pas tout le budget |
| 8 | Plafond d'un appel LLM | 30 s | Choix, **mesuré** | 87 appels : médiane 3,2 s, p99 19,9 s, max 20,7 s |
| 9 | Retry | au moins 4 tentatives, ou 2 par clé ; attente 1, 2, 4, 8 s | Choix | On n'attend que si **toutes** les clés ont échoué. Le tout reste dans la ligne 7 |
| 10 | Exécution de code (`max_execution_time_seconds`) | 30 s, puis 1 s de plus avant de tuer le worker (`TIMEOUT_GRACE_SECONDS`) | Choix (défaut de `SandboxConfig`) | Ne compte que le code qui tourne, pas les outils |
| 11 | Démarrage du worker | 5 s | Choix | Un démarrage sain prend moins d'une seconde |
| 12 | Opération MCP (`MCP_REQUEST_TIMEOUT_SECONDS`) | `RUN_TESTS_TIMEOUT_SECONDS + 5` = 20 s, **et jamais au-delà de l'échéance** | Choix | Borne un outil bloqué. Calculée à partir de la ligne 14 : les deux ne peuvent plus diverger |
| 13 | `run_tests` : une étape (`STEP_TIMEOUT_SECONDS`) | 10 s | Choix | Un test qui boucle est signalé sans tuer la tâche |
| 14 | `run_tests` : total (`RUN_TESTS_TIMEOUT_SECONDS`) | 15 s | Choix | Reste sous les 20 s du MCP : `run_tests` s'arrête de lui-même |
| 15 | Fermeture du client MCP | 5 s | Choix | |

### 2.2 Qui borne quoi

1. **L'échéance de la tâche** (ligne 3). Consultée par la boucle avant chaque
   itération, par le retry avant chaque tentative, par la sandbox à chaque
   `poll`, et par le client MCP à chaque requête (`task_deadline`).
2. **Le plafond de code sandbox** (ligne 10). Compteur de 30 s qui ne descend
   que pendant l'exécution du code de l'agent, pas pendant un outil.
3. **Les limites d'outil** (lignes 12 à 14), qui bornent ce que le compteur 2
   ne voit pas.

Côté client MCP, le délai réellement attendu pour une requête est
`effective_timeout_seconds = min(request_timeout_seconds, task_deadline −
maintenant)`.

Dans `execute()`, la plus serrée des deux premières gagne. Le message renvoyé
au LLM dit laquelle a joué : « sandbox timeout » (code trop lent) ou « the task
ran out of time » (pas la faute du code).

À 30 s, le worker arrête le code **lui-même** : ce qui était affiché et les
variables sont gardés. S'il n'y arrive pas (un long calcul en C, par exemple),
le processus principal le tue 1 s plus tard et en relance un : la sortie et les
variables sont alors perdues.

---

## 3. Cohérence des marges (MBPP)

- **Planchers** : `8 = 5 + 3`, et `llm_timeout = reste − 3 ≥ 5` dès que la boucle
  démarre. Chaque plancher est retiré une seule fois.
- **Marge et planchers** : la marge de 10 s est retirée avant l'échéance, les
  planchers s'appliquent à l'échéance, sans double compte. Au pire la boucle
  cesse de lancer du travail à T0 + 102 s.
- **Retry sous échéance** : les tentatives ne peuvent pas déborder la fenêtre
  donnée par la boucle.
- **Appel LLM** : 30 s × 3 rotations = 90 s, tient dans 110 s.
- **Outil** : une requête MCP est coupée à `effective_timeout_seconds`, soit
  `min(20 s, échéance − maintenant)`.
  Le pire cas ancien (outil lancé à 3 s de l'échéance, fin à T0 + 127 s) n'existe
  plus : l'outil se termine au plus tard à l'échéance.
- **`run_tests`** : 15 s au total < 20 s du MCP, et la limite du client est
  calculée à partir des 15 s (`RUN_TESTS_TIMEOUT_SECONDS + 5`). `run_tests`
  s'arrête donc toujours le premier et se nettoie lui-même.
  Si la limite du client était plus basse, le client abandonnerait mais le
  serveur continuerait `run_tests` (fonction synchrone, non interruptible)
  jusqu'à sa fin naturelle, sans que son résultat serve. Le worker est un
  `daemon` et le serveur stdio est arrêté à la fermeture du client, ce qui
  limite les orphelins ; ce cas n'a pas été testé.
- **Cas du `task_deadline`** : si la tâche a moins de 20 s à vivre, le client
  abandonne plus tôt que prévu et `run_tests` peut continuer côté serveur.
  Le risque reste dans la marge de 10 s.
- **Fermeture** : au pire environ 6,5 s, sous les 10 s laissées après `SIGTERM`.
  Les 10 s de marge (avant 120 s) et les 10 s de grâce (après) sont deux
  fenêtres distinctes, de même valeur par coïncidence.
- **Mesure réelle** : sur les 263 solutions MBPP présentes dans `evaluations/`
  le 30 décembre, la plus longue fait 63,2 s. Une mesure plus ancienne, sur
  438 solutions, donnait 106,1 s au maximum. Aucune ne dépasse 110 s.

---

## 4. SWE-bench

La boucle est la même que pour MBPP (`src/core/loop.py`) : échéance, planchers
de 5 s et 3 s, retry et limite de 30 s pour le code. Seules ces valeurs changent.

| # | Quoi | Valeur | Origine | Pourquoi |
|---|---|---|---|---|
| 1 | Durée de la tâche | 900 s | **Sujet** | `TIME_LIMIT_SECONDS` |
| 2 | Marge de sécurité | 60 s | Choix | Récupérer le patch, écrire le fichier, supprimer le conteneur |
| 3 | Échéance (`time_deadline`) | T0 + 840 s | Choix | Transmise à la boucle par `solve()` |
| 4 | Plafond d'un appel LLM | 90 s | Choix | Le contexte est bien plus long que pour MBPP |
| 5 | Opération MCP | `RUN_TESTS_TIMEOUT_SECONDS + 30` = 330 s, **et jamais au-delà de l'échéance** | Choix | L'outil s'arrête toujours le premier |
| 6 | `run_tests` | 300 s | Choix | Les tests d'un gros projet durent plusieurs minutes |
| 7 | `run_command` | 100 s | Choix | Une commande bloquée ne fait que perdre du temps |
| 8 | Commande limitée à T dans le conteneur | T, +5 s avant `SIGKILL` (`SIGKILL_GRACE_SECONDS`), +15 s pour le client Docker (`DOCKER_CLIENT_GRACE_SECONDS`) | Choix | Au pire T + 20 s |
| 9 | Autres commandes Docker | 120 s | Choix | Lecture, recherche, `git diff`… |
| 10 | `docker pull` | 1 800 s | Choix | Arrête un téléchargement sans fin quand on lance l'agent à la main |
| 11 | `docker rm` (nettoyage) | 8 s | Choix | Sous les 10 s laissées après `SIGTERM` |

- **Ordre des limites** : `run_tests` 300 s, au pire 320 s avec Docker, puis
  330 s pour le MCP. L'outil finit donc avant le client, et le LLM reçoit la
  sortie des tests.
- **Où s'applique la limite** : `timeout -k` tourne **dans** le conteneur. Tuer
  seulement le client Docker de l'hôte laisserait la vraie commande tourner.
- **Ordre de fin** : patch récupéré, fichier écrit, **puis** conteneur supprimé,
  car cette suppression peut être lente.
- **Mesure réelle** : sur les 231 solutions SWE-bench présentes dans
  `evaluations/` le 30 décembre, la plus longue fait 718,8 s, sous les 840 s.

### Ce que l'échéance ne borne pas

- **`docker pull`** : au premier lancement, le téléchargement compte dans les
  900 s. D'où l'intérêt de télécharger les images avant (`warmup`).
- **La récupération du patch**, après la boucle : jusqu'à 120 s par commande
  Docker, donc plus que la marge de 60 s dans le pire cas théorique.

---

## 5. Corrections faites

| Sujet | Correction |
|---|---|
| P1 : l'échéance ne bornait pas un appel d'outil | `MCPClient.task_deadline` : chaque requête attend `effective_timeout_seconds = min(request_timeout_seconds, échéance − maintenant)`. `SandboxRunner.execute` lui transmet l'échéance de la tâche. |
| P2 : `run_tests` (10 s par étape) contre MCP (20 s) | `run_tests` a un budget total (`run_tests_timeout_seconds`, 15 s), passé à chaque `execute`. |
| Lien entre les 15 s et les 20 s | Constantes partagées `STEP_TIMEOUT_SECONDS` et `RUN_TESTS_TIMEOUT_SECONDS` dans `mbpp_tools.py` ; `MCP_REQUEST_TIMEOUT_SECONDS = RUN_TESTS_TIMEOUT_SECONDS + 5` dans `agent_mbpp.py`. |
| Noms ambigus | `timeout_seconds` / `deadline` / `total_seconds` renommés selon ce qu'ils limitent (section 0). |
| Bug trouvé en route | `SANDBOX_TIMEOUT_TEXT` valait « hit the timeout » alors que le message réel est « hit the sandbox timeout » : la branche `TIMEOUT` de `run_tests` ne se déclenchait jamais. Corrigé. |
| SWE : nettoyage | `docker rm --force` limité à 8 s (`CLEANUP_TIMEOUT_SECONDS`). |
| SWE : échéance | Marge de 60 s et échéance calculées dans `main()`. |
| Cosmétique : convention de T0 | `agent_swebench.py` prend T0 au début de `main()`, comme `agent_mbpp.py`. |
| Cosmétique : `eval_mbpp.sh` | Commentaire qui lie `TIME_LIMIT` à `TIME_LIMIT_SECONDS`. |

Tests ajoutés : une requête MCP coupée par l'échéance de la tâche
(`test_task_deadline_cuts_a_request_before_the_request_timeout`), et
`run_tests` arrêté par son budget total.

## 6. Ce qui reste volontairement non traité

- **P3, `httpx`** : `timeout=30` est par phase, pas au total. Mesuré sur 438
  solutions, cela ne s'est jamais produit. Le `SIGALRM` apporterait de la
  complexité et des interactions avec les signaux d'arrêt pour un risque
  théorique.
- **Points mineurs** : pour MBPP, la fermeture passe avant l'écriture du fichier ; une
  attente de retry peut laisser un appel à quelques ms de l'échéance ; un
  respawn après timeout de code peut dépasser l'échéance de quelques secondes.
  Tous restent dans la marge de 10 s.
- **`docker pull` et récupération du patch** : voir la fin de la section 4.

## 7. Imposé et choisi

| Imposé par le sujet | Choisi par nous |
|---|---|
| 120 s (MBPP) et 900 s (SWE) par tâche | Tout le reste |
| `SIGTERM` puis `SIGKILL` à 10 s | Conversion du signal en exception (`shutdown.py`) |
| Nettoyage du conteneur possible | Marges de 10 s (MBPP) et 60 s (SWE), échéance en instant, planchers, plafonds LLM / code / MCP / `run_tests`, `timeout -k` Docker |

Seuls le plafond LLM de MBPP (87 appels), le délai d'un worker et le comportement de
`timeout -k` reposent sur une mesure (relevée dans la version précédente de ce
document, non refaite ici). Les autres valeurs sont des choix non mesurés.
