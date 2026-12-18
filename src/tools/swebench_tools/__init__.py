"""Package des neuf outils obligatoires de SWE-bench (sujet V.5).

Le découpage suit les trois familles du sujet :
- common.py          : Socle partagé par tous les outils, troncature des
                       observations et exclusions de recherche.
- paths.py           : Traduction entre le /testbed du prompt et la racine
                       réelle du dépôt, dans les deux sens, et refus de tout
                       chemin qui sort du dépôt.
- file_tools.py      : V.5.1, read_file, edit_file et list_files.
- search_tools.py    : V.5.2, search_code, recherche de définition et
                       recherche de références.
- execution_tools.py : V.5.3, run_tests, get_patch et run_command.
"""
