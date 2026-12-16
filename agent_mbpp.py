"""Command line entry point of the MBPP agent.

Usage::

    uv run python -m agent_mbpp --task-file task.json \\
        --output solution.json [--model-name NAME] [--provider-url URL]

The API keys of the provider are read from the environment or from a .env
file. Logs are written to stderr.
"""

import argparse
import os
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
from src.llm.providers import PROVIDERS_AND_MODELS_MBPP, build_clients
from src.llm.retry import RetryingClient
from src.models.models_public import (
    MBPPTaskInput,
    SandboxConfig,
    SolutionOutput,
)
from src.models.models_private import AgentLimits, MCPServerSpec
from src.sandbox import SandboxRunner

TIME_LIMIT_SECONDS = 120
# Ceiling on ONE LLM call, out of the 120 s of the task. Measured on
# evaluations/: 87 calls, median 3.2 s, p99 19.9 s, slowest 20.7 s, so
# 30 s is still ample for a healthy call. It only ever bites on a
# silent provider, and it is what leaves room for three rotations
# instead of one before the task deadline.
LLM_CALL_TIMEOUT_SECONDS = 30.0
# Covers startup (uv, imports) before T0 and the final write of the
# solution: the grader kills the agent at TIME_LIMIT_SECONDS.
SAFETY_MARGIN_SECONDS = 10.0
# Asked for, but not obtained. Measured on gemini-3.5-flash-lite: three
# consecutive calls with the very same prompt gave three different
# answers (283, 291, 294 output tokens).
TEMPERATURE = 0.0
MAX_ITERATIONS = 10
MAX_INPUT_TOKENS = 6000
MAX_OUTPUT_TOKENS = 1500
MCP_SERVER_SCRIPT = Path(__file__).parent / "mcp_tools_mbpp.py"
# Under the sandbox ceiling (30 s) on purpose: a tool that hangs must
# fail here first, so the code gets a tool error and the worker lives on.
# The sandbox timeout would kill the worker instead.
# This is not a bound on run_tests: it has its own limit per test.
MCP_TIMEOUT_SECONDS = 20.0
# Sent in the user prompt: everything here is specific to MBPP.
MBPP_INSTRUCTIONS = '''Store your solution in a string, check it with \
run_tests against ALL the given tests, print the result, and submit only on \
success. In test_list, put the given test imports, then a print of every \
tested call, then all the given asserts:

Thought: Add the two numbers.
```python
solution = r\'\'\'
def add(a, b):
    return a + b
\'\'\'
result = run_tests(solution, [
    "print(add(2, 3))", "print(add(-1, 1))",
    "assert add(2, 3) == 5", "assert add(-1, 1) == 0",
])
print(result)
if '"success": true' in result:
    final_answer(solution)
```<end_code>

If success is false, nothing is submitted. Your function is wrong, not the \
test: copy the given asserts exactly, never edit or drop one. Compare the \
printed values to the expected ones, try a different general rule and send \
one full block again.

A hidden test calls your function on other inputs: never write a condition \
on a test input. The given tests settle what the description leaves unclear, \
but handle every case it states (such as what to return when there is no \
result).

Keep the code short: no docstrings, no comments, no triple double quotes, \
no extra examples.'''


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
        The MBPP instructions, then the description, the function signature
        and the public tests (preceded by their imports).
    """
    tests = "\n".join(task.test_imports + task.test_list)
    return (
        f"{MBPP_INSTRUCTIONS}\n\n"
        f"Task:\n{task.task_definition}\n\n"
        f"Function signature:\n{task.function_definition}\n\n"
        f"Your function must pass these tests:\n{tests}"
    )


def solve(
    task: MBPPTaskInput,
    model_name: str | None,
    provider_url: str | None,
    deadline: float,
) -> SolutionOutput:
    """Run the agent loop on one task.

    A sandbox and an LLM client are created for this run and closed before
    returning, even if the run fails.
    One client per API key of every configured provider; failed calls
    are retried, and the rotation falls back from one provider to the
    next in the order of PROVIDERS_AND_MODELS_MBPP.

    Args:
        task: The task to solve.
        model_name: Model identifier, as expected by the provider.
            None keeps the model configured for each provider.
        provider_url: Base URL of an OpenAI-compatible API. None uses
            every configured provider, with fallback.
        deadline: deadline for the end of a task.

    Returns:
        The solution and the metrics of every step. LLM failures and a
        missing final answer are reported in its ``error`` field.

    Raises:
        SystemExit: If no provider is usable, or if one is named that is
            not a known host. Both are known before the sandbox starts
            and before any call, so the run ends here rather than
            spending its budget to report them later.
    """
    try:
        llm_clients = build_clients(
            provider_url,
            model_name,
            LLM_CALL_TIMEOUT_SECONDS,
            PROVIDERS_AND_MODELS_MBPP,
            TEMPERATURE,
        )
    except AgentSmithException as err:
        sys.exit(str(err))
    sandbox = SandboxRunner(
        config=SandboxConfig(),
        mcp_spec=MCPServerSpec(
            command=sys.executable,
            args=[str(MCP_SERVER_SCRIPT)],
            cwd=str(MCP_SERVER_SCRIPT.parent),
        ),
        mcp_timeout_seconds=MCP_TIMEOUT_SECONDS,
    )
    # Outside the sandbox block: the clients are built before it, so a
    # sandbox that fails to start must not leak their connection pools.
    try:
        with sandbox:
            agent_loop = AgentLoop(
                AgentLimits(
                    max_iterations=MAX_ITERATIONS,
                    max_input_tokens=MAX_INPUT_TOKENS,
                    max_output_tokens=MAX_OUTPUT_TOKENS,
                    ),
                RetryingClient(llm_clients), sandbox,
                CodeExtractor(),
                PromptManager(sandbox.manual),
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


def check_output_path(path: Path) -> None:
    """Fail now if the solution could not be written later.

    Called before the agent runs, because the solution is written only
    once the task is over: an unusable path discovered at that point
    costs the whole run and loses its result.

    ``--output`` is a file named by the caller, as the moulinette reads
    back the very path it passed, so a directory is refused instead of
    being filled with a name of our own.

    Args:
        path: The ``--output`` path, a file to create or overwrite.

    Raises:
        SystemExit: If the path is a directory, or if its parent is
            missing and cannot be created, or is not writable.
    """
    if path.is_dir():
        sys.exit(
            f"--output must be a file, not a directory: {path}\n"
            f"Name the file, for instance "
            f"{path / 'mbpp_solution.json'}."
        )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as err:
        sys.exit(f"--output directory cannot be created: {err}")
    if not os.access(path.parent, os.W_OK):
        sys.exit(f"--output directory is not writable: {path.parent}")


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
    # Left out, every configured provider is used, each with its own
    # model, and the fallback between them stays available. Either
    # option pins the run to a single provider, for debugging and for
    # measuring one model.
    parser.add_argument(
        "--model-name",
        type=str,
        required=False,
        default=None,
        help="use only this model, disabling the provider fallback"
        )
    parser.add_argument(
        "--provider-url",
        type=str,
        required=False,
        default=None,
        help="use only this provider, disabling the provider fallback"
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
        check_output_path(args.output)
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
