"""Command line entry point of the MBPP agent.

Usage::

    uv run python -m agent_mbpp --task-file task.json \\
        --output solution.json [--model-name NAME] [--provider-url URL]

The API keys of the provider are read from the environment or from a .env
file. Logs are written to stderr.
"""

import argparse
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from pydantic import ValidationError

from src.core.exceptions import AgentSmithException, TaskValidationError
from src.core.extraction import CodeExtractor
from src.core.logger import get_logger
from src.core.loop import AgentLoop
from src.core.prompt import PromptManager
from src.core.shutdown import (
    ShutdownRequested,
    exit_code_for,
    install_signal_handlers,
)
from src.llm.api_keys import load_api_keys
from src.llm.openai_compatible import OpenAICompatibleClient
from src.llm.retry import RetryingClient
from src.models.models_public import (
    MBPPTaskInput,
    SandboxConfig,
    SolutionOutput,
)
from src.models.models_private import AgentLimits
from src.sandbox import SandboxRunner

TIME_LIMIT_SECONDS = 120
SANDBOX_TIMEOUT_SECONDS = 5
# Covers startup (uv, imports) before T0 and the final write of the
# solution: the grader kills the agent at TIME_LIMIT_SECONDS.
SAFETY_MARGIN_SECONDS = 10.0
MAX_ITERATIONS = 10
MAX_INPUT_TOKENS = 6000
MAX_OUTPUT_TOKENS = 1500
MODEL_NAME_DEFAULT = "gemini-3.5-flash-lite"
PROVIDER_URL_DEFAULT = "https://generativelanguage.googleapis.com/" \
                       "v1beta/openai"


def load_task(path: Path) -> MBPPTaskInput:
    """Read and validate an MBPP task file.

    Args:
        path: JSON file of the task.

    Returns:
        The validated task.

    Raises:
        TaskValidationError: If the file cannot be read, is not UTF-8 or
            does not match MBPPTaskInput.
    """
    try:
        content = path.read_text(encoding="utf-8")
        return MBPPTaskInput.model_validate_json(content)
    except (OSError, UnicodeDecodeError, ValidationError) as err:
        raise TaskValidationError(f"Cannot load task {path}: {err}") from err


def build_task_prompt(task: MBPPTaskInput) -> str:
    """Build the user prompt of an MBPP task.

    Args:
        task: The task to solve.

    Returns:
        The description, the function signature, the public tests (preceded
        by their imports) and the instruction to call final_answer.
    """
    tests = "\n".join(task.test_imports + task.test_list)
    return (
        f"{task.task_definition}\n\n"
        f"Function signature:\n{task.function_definition}\n\n"
        f"Your function must pass these tests:\n{tests}\n\n"
        "Submit it with final_answer."
    )


def solve(
    task: MBPPTaskInput, model_name: str, provider_url: str, deadline: float
) -> SolutionOutput:
    """Run the agent loop on one task.

    A sandbox and an LLM client are created for this run and closed before
    returning, even if the run fails.
    One client per API key; failed calls are retried.

    Args:
        task: The task to solve.
        model_name: Model identifier, as expected by the provider.
        provider_url: Base URL of an OpenAI-compatible API.
        deadline: deadline for the end of a task.

    Returns:
        The solution and the metrics of every step. LLM failures and a
        missing final answer are reported in its ``error`` field.

    Raises:
        AgentSmithException: If the provider is unknown or has no API key.
    """
    try:
        api_keys = load_api_keys(provider_url)
    except AgentSmithException as err:
        sys.exit(str(err))
    sandbox = SandboxRunner(
        config=SandboxConfig(
            max_execution_time_seconds=SANDBOX_TIMEOUT_SECONDS
            )
        )
    with sandbox:
        llm_clients = [OpenAICompatibleClient(
            model_name=model_name,
            base_url=provider_url,
            api_key=key
            ) for key in api_keys]

        try:
            agent_loop = AgentLoop(
                AgentLimits(
                    max_iterations=MAX_ITERATIONS,
                    max_input_tokens=MAX_INPUT_TOKENS,
                    max_output_tokens=MAX_OUTPUT_TOKENS
                    ),
                RetryingClient(llm_clients), sandbox,
                CodeExtractor(),
                PromptManager(),
                )

            completed_task = agent_loop.run(
                task_id=str(task.task_id),
                benchmark="mbpp",
                user_prompt=build_task_prompt(task),
                deadline=deadline
                )

            return completed_task

        finally:
            for llm_client in llm_clients:
                llm_client.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse the command line of agent_mbpp.

    Args:
        argv: Arguments to parse; ``sys.argv[1:]`` if None.

    Returns:
        The namespace with ``task_file``, ``output``, ``model_name`` and
        ``provider_url``.

    Raises:
        SystemExit: On ``--help`` or on invalid or missing arguments.
    """
    parser = argparse.ArgumentParser(prog="agent_mbpp")
    parser.add_argument("--task-file", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--model-name",
        type=str,
        required=False,
        default=MODEL_NAME_DEFAULT
        )
    parser.add_argument(
        "--provider-url",
        type=str,
        required=False,
        default=PROVIDER_URL_DEFAULT
        )
    return parser.parse_args(argv)


def main() -> int:
    """Solve the task given on the command line and write the solution.

    Returns:
        The process exit code: 0 once the solution file is written, even if
        the task was not solved; 1 on an error that prevented writing it;
        128 + signal number after SIGTERM or SIGINT.

    Raises:
        SystemExit: Raised by argparse on ``--help`` or invalid arguments.
    """
    time_start = time.monotonic()
    time_deadline = time_start + TIME_LIMIT_SECONDS - SAFETY_MARGIN_SECONDS

    # Arret propre, avant toute ressource a liberer : SIGTERM et SIGINT
    # deviennent des SystemExit, donc les blocs finally et les __exit__
    # des gestionnaires de contexte s'executent.
    install_signal_handlers()
    logger = get_logger(__name__)

    try:
        args = parse_args()
        load_dotenv()
        task = load_task(args.task_file)
        solution = solve(
            task=task,
            model_name=args.model_name,
            provider_url=args.provider_url,
            deadline=time_deadline
            )
        solution.to_file(args.output)
        time_remaining = time_deadline - time.monotonic()
        logger.info(f"success={solution.success}, "
                    f"iterations number={solution.iterations}, "
                    f"time remaining={time_remaining}")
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
