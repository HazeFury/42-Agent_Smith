"""Command line entry point of the MBPP agent.

Usage::

    uv run python -m agent_mbpp --task-file task.json \\
        --output solution.json [--model-name NAME] [--provider-url URL]

The API keys of the provider are read from the environment or from a .env
file. Logs are written to stderr.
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
# Limit for each MCP request. It must stay above the total budget of
# run_tests (RUN_TESTS_TIMEOUT_SECONDS), so that run_tests ends by itself and
# the server is not left running it after the client has given up.
# A request is also cut at the task deadline (MCPClient.task_deadline).
MCP_REQUEST_TIMEOUT_SECONDS = RUN_TESTS_TIMEOUT_SECONDS + 5.0
# Added to the system prompt: rules common to all the MBPP tasks.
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
        The description, the function signature and the public tests
        (preceded by their imports).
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
        mcp_request_timeout_seconds=MCP_REQUEST_TIMEOUT_SECONDS,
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
        # The loop only times itself: count the start-up too, since the
        # subject asks for the time "from agent start to finish".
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
        # Filet de securite : une KeyboardInterrupt levee par du code (et non
        # par le signal, converti en ShutdownRequested) sort proprement.
        logger.warning("Execution interrupted by user or system.")
        return 130

    except Exception:
        logger.exception("Unexpected unhandled crash occurred.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
