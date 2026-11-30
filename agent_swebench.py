"""Application agent_swebench entry point for Agent Smith."""

import sys
import time

# T0 : instant de demarrage du processus. La moulinette demarre son
# chronometre juste avant son Popen (moulinette/moulinette/__main__.py,
# run_agent), donc le budget de 900 s couvre aussi le demarrage de
# l'interpreteur, les imports du projet, le worker du bac a sable et le
# demarrage du conteneur Docker, qui n'est pas negligeable ici.
# A transmettre tel quel a AgentLoop.run(started_at=T0), qui l'exige : le
# parametre n'a pas de valeur par defaut, precisement pour qu'un oubli soit
# une erreur de typage et non une mesure optimiste muette.
T0 = time.monotonic()


def main() -> int:
    """Execute agent_swebench entry point and return process exit code."""
    # Imports du projet volontairement differes dans la fonction : ils
    # doivent avoir lieu APRES T0, sinon leurs ~100 ms echappent a la
    # mesure. Les remonter en tete de fichier faussera le budget et
    # declenchera un E402. Ne pas les deplacer.
    from src.core.exceptions import AgentSmithException
    from src.core.logger import get_logger
    from src.core.shutdown import (
        ShutdownRequested,
        exit_code_for,
        install_signal_handlers,
    )

    # Phase 1 de l'arret propre, AVANT de demarrer le conteneur : c'est le
    # point critique de ce benchmark. Un conteneur Docker appartient au
    # demon, pas au groupe de processus ; le killpg de la moulinette ne
    # l'atteint pas et rien ne lui signale notre mort. Sans cette ligne il
    # survit en orphelin et peut faire echouer les taches suivantes.
    install_signal_handlers()
    logger = get_logger(__name__)

    try:
        #         Parser les arguments CLI (via argparse) :
        # --task-file <chemin>
        # --output <chemin> (destination de solution.json)
        # --model-name <nom>
        # --provider-url <url>
        # Charger la tâche SWEBenchTaskInput
        # Appeler l'agent correspondant SWEBenchAgent en lui transmettant T0
        #  jusqu'à AgentLoop.run(started_at=T0), sous
        #  `async with async_shutdown_guard():`
        #  et sauvegarder le SolutionOutput dans le fichier demandé.
        logger.info("Main function launched!")
        return 0

    except ShutdownRequested as stop:
        # Place avant les autres clauses pour la lisibilite : derivant de
        # SystemExit, elle ne serait de toute facon pas captee par
        # `except Exception`. L'arret du conteneur a deja eu lieu dans le
        # finally traverse par la propagation.
        logger.warning(f"Shutting down: {stop}")
        return exit_code_for(stop.signum)

    except AgentSmithException as err:
        logger.error(f"Handled agent error: {err}")
        return 1

    except (KeyboardInterrupt):
        # Filet de securite : un SIGINT recu avant install_signal_handlers()
        # arrive encore sous cette forme.
        logger.warning("Execution interrupted by user or system.")
        return 130

    except Exception:
        logger.exception("Unexpected unhandled crash occurred.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
