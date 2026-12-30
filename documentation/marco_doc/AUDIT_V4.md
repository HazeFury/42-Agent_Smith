# Audit V4 : dernier contrôle avant la soutenance

Date : 30 décembre 2026. Version auditée : branche `audit_v4`, commit `a23149a`.

## Verdict

**Le code est prêt. Le dépôt ne l'est pas encore.**

Avec la vraie moulinette, l'agent réussit 22 tâches MBPP sur 25 et les 6 tâches
SWE-bench du pool d'examen. Il reste deux points à régler avant de présenter :

1. **`main` est très en retard** : dans la dernière version connue sur ce PC, il
   n'y a ni les serveurs MCP, ni le rapport de benchmark.
2. **La moulinette ne démarre pas sur ce PC** : elle plante avec Python 3.10 et
   3.11, les seules versions installées.

Les deux se règlent en quelques commandes (section 1).

---

## 1. À faire avant la soutenance

### Bloquant

**1. Mettre le projet sur `main`.** Le correcteur clone le dépôt et ne note que
ce qu'il y trouve. Il manque à `origin/main` 171 commits de `audit_v4`, et à
`origin/dev` 8 commits (Ruff et les trois dernières protections de la sandbox).

- Ces chiffres viennent de la dernière synchronisation de ce PC : je n'ai pas
  pu contacter GitHub. À vérifier avec `git fetch`.
- Après le merge, refaire un clone dans un dossier vide, puis `uv sync` et
  `make test`.

**2. Faire tourner la moulinette avec Python 3.12.** Sinon, toutes ses commandes
s'arrêtent sur `type object 'ResourceTracker' has no attribute '__del__'`. Le bug
est dans la moulinette, pas dans notre code. Avec 3.12 et 3.13, elle fonctionne :

```bash
cd moulinette
uv sync --python 3.12
```

À faire sur le PC de la soutenance, et à tester avant le jour J.

### Important

**3. Sortir `moulinette/` du dépôt après les tests.** Git l'ignore, mais pas
flake8 ni mypy : tant que le dossier est là, `make lint-strict` échoue (250 erreurs
flake8, toutes dans la moulinette). Sa place prévue est `../moulinette`.

**4. Corriger le `.env`.**

| Problème | Effet | Correction |
|---|---|---|
| `GROCK_API_KEYS` | Groq n'est jamais utilisé, alors que les deux clés sont valides | `GROQ_API_KEYS` |
| Une espace après `=` pour `COHERE_API_KEYS` et `NVIDIA_API_KEYS` | Notre agent les lit bien. Mais un script qui fait `source .env` ne les charge pas, et peut afficher la clé dans une erreur | Enlever l'espace |
| `GEMINI_API_KEY1` | Variable ignorée | L'ajouter à `GEMINI_API_KEYS`, séparée par une virgule |

Aujourd'hui, si Gemini tombe pendant MBPP, il ne reste que NVIDIA. Avec Groq, il y
aurait deux secours.

**5. Ne pas commiter `EVAL_SHEET.md`.** Il n'est pas suivi par Git pour l'instant.
La grille de correction n'a rien à faire dans le rendu.

**6. Préparer les comptes.** La grille demande de montrer que chaque compte est
gratuit et de créer de nouvelles clés en direct. Je n'ai pas pu vérifier que les
comptes sont bien en offre gratuite.

---

## 2. Résultats des tests réels

Tests faits sur un clone propre, avec la moulinette fournie et ses limites de
temps.

### MBPP : 22/25

25 tâches tirées au hasard dans le jeu de test.

| | Moyenne | Limite |
|---|---:|---:|
| Itérations | 1,4 | 10 |
| Tokens en entrée | 1 169 | 6 000 |
| Tokens en sortie | 318 | 1 500 |

La tâche la plus longue a pris 49 s, pour une limite de 120 s.

Les trois échecs viennent surtout des énoncés :

| Tâche | Raison |
|---|---|
| 310 | Le test caché attend que les espaces soient supprimés, l'énoncé ne le dit pas. L'agent se croit bon |
| 260 | Le modèle teste des nombres énormes : le code dépasse 10 s à chaque essai, et il refait la même erreur |
| 415 | Le test attend `(-4, -6)`, un ordre que rien n'explique |

En ajoutant les 95/100 du README, on est à environ 94 % de réussite par tâche. Cela
donne **environ 96 % de chances d'avoir au moins 4/5** à l'examen.

### SWE-bench : 6/6

| Tâche | Itérations | Tokens entrée | Tokens sortie | Temps |
|---|---:|---:|---:|---:|
| `django-11066` | 2 | 6 256 | 208 | 99 s |
| `xarray-4629` | 6 | 21 029 | 765 | 15 s |
| `scikit-learn-13439` | 5 | 18 856 | 663 | 20 s |
| `sympy-13480` | 3 | 7 437 | 290 | 14 s |
| `sympy-14711` | 3 | 12 231 | 467 | 12 s |
| `sympy-18189` | 2 | 5 979 | 250 | 32 s |

Moyenne : 3,5 itérations et environ 12 000 tokens en entrée, pour des limites de 30
et 300 000. Django est lent parce qu'un appel à Gemini n'a pas répondu. L'agent a
attendu 90 s, puis réessayé avec une autre clé.

### Si Gemini tombe en panne

Avec une clé Gemini invalide, NVIDIA prend le relais : 5/5 sur MBPP et 1/1 sur
SWE-bench. C'est plus lent (jusqu'à 55 s sur MBPP), mais dans les limites.

### Arrêt brutal pendant une tâche SWE-bench

| Signal | Conteneur supprimé | Code de sortie |
|---|---|---:|
| Ctrl+C | Oui | 130 |
| SIGTERM | Oui | 143 |
| `kill -9` | Oui, en moins d'une seconde | 137 |

### Qualité du code

1 003 tests passent. flake8, `mypy --strict` et Ruff ne signalent rien.

---

## 3. La grille, question par question

| Question | État | Remarque |
|---|---|---|
| Clés API et offre gratuite | ✅ / à prouver | Aucune clé dans le code ni dans l'historique Git (hors `evaluations/`). Offre gratuite à montrer en direct |
| Lancement des examens | ⚠️ | Dépend des points 1 et 2. Les scripts `exams/` ne sont pas fournis, je ne les ai donc pas lancés |
| Commandes CLI | ✅ | Les deux agents et `sandbox` marchent. Un petit bug, voir section 4 |
| Modèles Pydantic | ✅ | Mêmes champs, types et champs obligatoires que la moulinette |
| Sécurité de la sandbox | ✅ | Tous les cas de la grille sont bloqués, et les imports autorisés marchent |
| MCP | ✅ | stdio et HTTP testés avec un serveur inconnu (`add`, `multiply`, `echo`) : outils et manuel s'adaptent. Les 9 outils SWE-bench répondent |
| Limites et retours au LLM | ✅ | Timeout avec sortie partielle, mémoire, sortie coupée, code absent ou mal fermé |
| Résultats MBPP | ✅ | 22/25 |
| Excellence MBPP | 4 à 5 étoiles | 5 si on fait 5/5 |
| Métriques | ✅ | Les totaux sont égaux à la somme des étapes |
| 4 modifications en direct | ✅ | Testées, voir section 5 |
| Anti-triche | ✅ | Pas de réseau dans le conteneur, pas d'import de la moulinette ni de librairie interdite |
| Rapport de benchmark | ✅ | Toutes les parties demandées sont là |
| Profondeur du rapport | 4 à 5 étoiles | 10 modèles, 7 tâches, 3 ablations, graphiques, coûts |
| Nettoyage Docker | ✅ | Aucun conteneur orphelin |
| Résultats SWE-bench | ✅ | 6/6 |
| Excellence SWE-bench | 5 étoiles visées | 3,5 itérations en moyenne, il en faut moins de 7 |

---

## 4. Petits défauts trouvés

Aucun n'est bloquant.

**1. Le REPL échoue sur `1, 2`.** Un tuple sans parenthèses affiche
`TypeError: <lambda>() takes 1 positional argument but 2 were given`. Un correcteur
peut tomber dessus. Dans `src/sandbox/cli.py`, il manque une paire de parenthèses
autour de l'expression (`_DISPLAY_OPEN` et `_DISPLAY_CLOSE`).

**2. `edit_file` ne signale pas les erreurs de lint.** Le sujet (V.1) demande un
retour si une modification crée « a syntax error or lint violation ». La syntaxe est
vérifiée, le lint non : ajouter une variable inexistante passe sans avertissement. La
grille ne teste pas ce point.

**3. Une ligne du rapport de benchmark ne tombe pas juste.** Pour
`gemini-3-flash-preview`, on lit 5 réussites et 10 arrêts sur 14 runs, soit 15. Les
moyennes semblent exclure le run `django-11066`, pourtant marqué réussi.
Explication probable : le quota l'a coupé après une bonne correction. Il faut une
phrase dans le rapport, ou au moins savoir l'expliquer. J'ai recalculé le reste
des moyennes, et tout est juste.

**4. `documentation/FINAL_STRUCTURE.md` est périmé.** Il cite 13 fichiers de code
ou de test qui n'existent pas, et parle de 5 modèles. À supprimer ou à refaire : le
README décrit déjà la bonne structure.

**5. `AUDIT_FINAL_MARCO.md` est périmé.** Il dit encore que la sandbox est
contournable par `string.Formatter`, ce qui est corrigé.

**6. `SandboxRunner.reset()` ne sert qu'aux tests.** C'est le seul code presque
inutile que j'ai trouvé. Le code mort du premier audit a bien été supprimé.

---

## 5. Préparer la soutenance

### Les 4 modifications en direct

Je les ai faites ensemble : la tâche est résolue et tout apparaît dans
`solution.json`.

| Modification | Où |
|---|---|
| Marqueur dans le prompt | Début de `SYSTEM_PROMPT`, dans `src/core/prompt.py` |
| `print('SANDBOX_MARKER_42')` | `_execute_code_in_worker`, juste avant `exec(...)`, dans `src/sandbox/core.py` |
| `# CORRECTOR_CHECK` | `_run_step`, à la ligne `code = extraction.code`, dans `src/core/loop.py` |
| `correction-model-42` | `_run_step`, champ `model_name` de `StepMetrics`, dans `src/core/loop.py` |

Entraînez-vous chacun une fois, puis `git checkout .` pour annuler.

### Questions probables

- **« La sandbox est-elle étanche ? »** Non, pas totalement. Le code généré partage
  le même processus Python que ses protections. On bloque les contournements connus,
  avec trois couches. Une vraie isolation demanderait le système (seccomp).
- **« Ces fichiers contiennent `api_key =` ? »** Le `grep` de la grille trouve
  `self.api_key = api_key` dans `src/llm/openai_compatible.py`. C'est une variable,
  pas une clé.
- **« Pourquoi ces modèles ? »** Voir la section 6 du rapport de benchmark.
- **« Que montre l'ablation ? »** Le score bouge peu, mais les indices de la tâche
  font gagner des itérations.

### Le jour J

1. Lancer `moulinette_eval warmup` à l'avance. Le téléchargement des 6 images a pris
   3 min 40 s ici. Sans cela, il compte dans les 900 s de la tâche.
2. Vérifier les clés : `uv run python -m scripts.check_keys`.
3. Garder du quota Gemini : éviter les grosses séries de tests le jour même.

---

## 6. Ce que je n'ai pas vérifié

- **Les scripts `exams/*.sh`** : ils ne sont pas sur ce PC. J'ai refait leurs étapes
  avec la moulinette, d'après le sujet et la grille.
- **Le dossier `evaluations/`** : je ne l'ai pas ouvert, comme demandé. La grille
  prévoit de comparer un `solution.json` au rapport : faites ce contrôle vous-mêmes
  sur un ou deux fichiers.
- **GitHub** : pas d'accès réseau au dépôt, donc l'état réel de `main` est à
  confirmer.
- **Vos comptes** : l'offre gratuite est à vérifier dans chaque tableau de bord.
