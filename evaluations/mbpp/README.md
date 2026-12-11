# Résultats d'évaluation

- `all_results.csv` : une ligne par tâche notée par la moulinette, toutes les séries ci-dessous.
  Instantané construit le 2026-12-11 : les séries suivantes n'y sont pas ajoutées.
- `2026...-<commit>/` : séries de `scripts/eval_mbpp.sh` (`-dirty` : code non commité).
- `experiment-cap600/` : essai d'un plafond de 600 tokens par appel (non retenu).
  `base/` est le commit 6b7ea5e, `cap/` ce même commit avec le plafond.
- `archive.tar.gz` : essais manuels de `make run` (version du code et verdict absents)
  et deux séries sans mesure (agent en erreur, nom de modèle erroné).

Pour les statistiques : filtrer sur `variant`, `commit` et `model_args`.
Les séries n'utilisent pas toutes les mêmes tâches : ne pas comparer leurs taux bruts.
La série 092406 contient des échecs de quota, utiles seulement pour la fiabilité des fournisseurs.
