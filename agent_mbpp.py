"""Application agent_mbpp entry point for Agent Smith."""

import sys
import time

# T0 : instant de demarrage du processus. La moulinette demarre son
# chronometre juste avant son Popen (moulinette/moulinette/__main__.py,
# run_agent), donc le budget de 120 s couvre aussi le demarrage de
# l'interpreteur, les imports du projet, le worker du bac a sable et le
# conteneur Docker.
# TODO: le transmettre a AgentLoop.run() quand la boucle gerera le
# budget temps.
T0 = time.monotonic()


def main() -> int:
    """Execute agent_mbpp entry point and return process exit code."""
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

    # Arret propre, avant toute ressource a liberer : SIGTERM et SIGINT
    # deviennent des SystemExit, donc les blocs finally et les __exit__
    # des gestionnaires de contexte s'executent.
    install_signal_handlers()
    logger = get_logger(__name__)

    try:
        #         Parser les arguments CLI (via argparse) :
        # --task-file <chemin>
        # --output <chemin> (destination de solution.json)
        # --model-name <nom>
        # --provider-url <url>
        # Charger la tâche MBPPTaskInput
        # Appeler l'agent correspondant MBPPAgent en lui transmettant T0
        #  et sauvegarder le SolutionOutput dans le fichier demandé.

        logger.info("agent_mbpp launched!")
        return 0

    except ShutdownRequested as stop:
        logger.warning(f"Shutting down: {stop}")
        return exit_code_for(stop.signum)

    except AgentSmithException as err:
        logger.error(f"Handled agent error: {err}")
        return 1

    except KeyboardInterrupt:
        # Filet de securite : une KeyboardInterrupt levee par du code (et non
        # par le signal, converti en ShutdownRequested) sort proprement.
        logger.warning("Execution interrupted by user or system.")
        return 130

    except Exception:
        logger.exception("Unexpected unhandled crash occurred.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
