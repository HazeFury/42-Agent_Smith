"""Application agent_swebench entry point for Agent Smith."""

import sys
import time

# T0 : instant de demarrage du processus. La moulinette demarre son
# chronometre juste avant son Popen (moulinette/moulinette/__main__.py,
# run_agent), donc le budget de 900 s couvre aussi le demarrage de
# l'interpreteur, les imports du projet, le worker du bac a sable et le
# demarrage du conteneur Docker, qui n'est pas negligeable ici.
# TODO: le transmettre a AgentLoop.run() quand la boucle gerera le
# budget temps.
T0 = time.monotonic()


def main() -> int:
    """Execute agent_swebench entry point and return process exit code."""
    # Imports du projet volontairement differes dans la fonction : ils
    # doivent avoir lieu APRES T0, sinon leurs ~100 ms echappent a la
    # mesure. Les remonter en tete de fichier faussera le budget et
    # declenchera un E402. Ne pas les deplacer.
    from dotenv import load_dotenv

    from src.core.agent_cli import check_output_path, load_task, parse_args
    from src.core.exceptions import AgentSmithException
    from src.core.logger import get_logger
    from src.models.models_public import SWEBenchTaskInput
    from src.core.shutdown import (
        ShutdownRequested,
        exit_code_for,
        install_signal_handlers,
    )
    from src.tools.docker_manager import DockerManager

    # Arret propre, AVANT de demarrer le conteneur : le killpg de la
    # moulinette n'atteint pas un conteneur Docker, gere par le demon.
    # Cette ligne transforme le signal en exception pour que le code de
    # nettoyage (with / finally) puisse s'executer.
    install_signal_handlers()
    logger = get_logger(__name__)

    try:
        args = parse_args("agent_swebench")
        load_dotenv()
        task = load_task(args.task_file, SWEBenchTaskInput)
        check_output_path(args.output)
        logger.info(f"Task loaded: {task.instance_id} ({task.docker_image})")

        # Le conteneur est supprime a la sortie du with, quelle qu'en soit
        # la raison (fin normale, erreur, SIGTERM converti en exception).
        with DockerManager(task.docker_image, task.instance_id) as docker:
            logger.info(f"Container ready: {docker.container_name}")

            # solution = solve(
            #     task=task,
            #     model_name=args.model_name,
            #     provider_url=args.provider_url,
            #     deadline=time_deadline,
            # )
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
