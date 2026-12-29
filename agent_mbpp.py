"""Command line entry point of the MBPP agent.

Usage:
    uv run python -m agent_mbpp --task-file task.json --output solution.json

The options --model-name and --provider-url choose one model or one provider.
The API keys are read from the environment or from a .env file. The logs go to
stderr.
"""

import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from src.core.agent_cli import check_output_path, load_task, parse_args
from src.core.exceptions import AgentSmithException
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
from src.tools.mbpp_tools import RUN_TESTS_TIMEOUT_SECONDS

TIME_LIMIT_SECONDS = 120
# Limit for one LLM call. The slowest of 87 measured calls took 21 s, so 30 s
# is enough, and it leaves time to try other providers.
LLM_CALL_TIMEOUT_SECONDS = 30.0
# The grader kills the agent at TIME_LIMIT_SECONDS: keep some time to start the
# agent and to write the solution.
SAFETY_MARGIN_SECONDS = 10.0
TEMPERATURE = 0.0
MAX_ITERATIONS = 10
MAX_INPUT_TOKENS = 6000
MAX_OUTPUT_TOKENS = 1500
MCP_SERVER_SCRIPT = Path(__file__).parent / "mcp_tools_mbpp.py"
# Longer than run_tests, so that run_tests always ends by itself first.
MCP_REQUEST_TIMEOUT_SECONDS = RUN_TESTS_TIMEOUT_SECONDS + 5.0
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

Observation:
{"success": true, "output": "4/4 tests passed.\\nPASS: [...]"}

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


def build_task_prompt(task: MBPPTaskInput) -> str:
    """Build the user prompt of an MBPP task.

    Args:
        task: The task to solve.

    Returns:
        The description, the function signature, and the public tests with
        their imports.
    """
    tests = "\n".join(task.test_imports + task.test_list)
    return (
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

    The providers are tried in the order of PROVIDERS_AND_MODELS_MBPP. The
    sandbox and the LLM clients are always closed at the end, even after an
    error.

    Args:
        task: The task to solve.
        model_name: The only model to use. None uses the model of each
            provider.
        provider_url: The only provider to use. None uses all of them, with
            fallback.
        deadline: Time, from time.monotonic(), at which the loop must stop.

    Returns:
        The solution and the metrics of every step. An LLM error or a missing
        final answer is reported in its ``error`` field.

    Raises:
        SystemExit: If no provider can be used.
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
        mcp_request_timeout_seconds=MCP_REQUEST_TIMEOUT_SECONDS,
    )
    # If the sandbox does not start, the LLM clients must still be closed.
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
                PromptManager(
                    sandbox.manual, instructions=MBPP_INSTRUCTIONS
                ),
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


def main() -> int:
    """Solve the task given on the command line and write the solution.

    Returns:
        The exit code: 0 if the solution file is written, even for an unsolved
        task; 1 if an error prevented it; 128 + the signal number after SIGTERM
        or SIGINT.

    Raises:
        SystemExit: On ``--help`` or invalid arguments.
    """
    time_start = time.monotonic()
    time_deadline = time_start + TIME_LIMIT_SECONDS - SAFETY_MARGIN_SECONDS

    # First of all: after a signal, the cleanup code must still run.
    install_signal_handlers()
    logger = get_logger(__name__)

    try:
        args = parse_args("agent_mbpp")
        load_dotenv()
        task = load_task(args.task_file, MBPPTaskInput)
        check_output_path(args.output)
        solution = solve(
            task=task,
            model_name=args.model_name,
            provider_url=args.provider_url,
            deadline=time_deadline
            )
        # The loop only measures itself: add the start-up time.
        solution.total_time_seconds = time.monotonic() - time_start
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
        logger.warning("Execution interrupted by user or system.")
        return 130

    except Exception:
        logger.exception("Unexpected unhandled crash occurred.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
