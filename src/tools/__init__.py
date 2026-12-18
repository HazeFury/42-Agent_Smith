"""Package des outils métiers appelés par les serveurs MCP.

Ce dossier regroupe ce qui s'exécute hors de la sandbox, sur l'hôte, dans le
processus du serveur MCP :
- process.py        : run_subprocess(), point unique où une commande externe
                      devient un CommandResult (délai, sortie partielle,
                      code 124).
- docker_manager.py : Cycle de vie d'un conteneur SWE-bench et exécution de
                      commandes à l'intérieur (exec_shell, exec_argv, copy_in).
- local_runner.py   : Même interface que DockerManager, mais sur l'hôte, pour
                      le test des outils en isolation par la moulinette.
- mbpp_tools.py     : Outil run_tests du benchmark MBPP.
- swebench_tools/   : Les neuf outils obligatoires du benchmark SWE-bench.
"""
