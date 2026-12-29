"""Command line entry point of the SWE-bench agent.

Usage (after ``uv run``):
    python -m agent_swebench --task-file task.json --output solution.json

The options --model-name and --provider-url choose one model or one provider.
The API keys are read from the environment or from a .env file. The logs go to
stderr.
"""

import os
import sys
import tempfile
import time
from pathlib import Path

from dotenv import load_dotenv

from src.core.agent_cli import check_output_path, load_task, parse_args
from src.core.exceptions import AgentSmithException
from src.core.extraction import CodeExtractor
from src.core.logger import get_logger
from src.core.loop import AgentLoop
from src.core.prompt import PromptManager
from src.core.reminders import SWEBenchReminders
from src.core.shutdown import (
    ShutdownRequested,
    exit_code_for,
    install_signal_handlers,
)
from src.llm.providers import PROVIDERS_AND_MODELS_SWEBENCH, build_clients
from src.llm.retry import RetryingClient
from src.models.models_private import AgentLimits, MCPServerSpec
from src.models.models_public import (
    SandboxConfig,
    SolutionOutput,
    SWEBenchTaskInput,
)
from src.sandbox import SandboxRunner
from src.tools.docker_manager import DockerManager
from src.tools.swebench_tools.execution_tools import (
    RUN_TESTS_TIMEOUT_SECONDS,
    get_patch,
)

logger = get_logger(__name__)

TIME_LIMIT_SECONDS = 900
SAFETY_MARGIN_SECONDS = 60.0
LLM_CALL_TIMEOUT_SECONDS = 90.0
TEMPERATURE = 0.0
MAX_ITERATIONS = 30
MAX_INPUT_TOKENS = 300_000
MAX_OUTPUT_TOKENS = 10_000
# One call of 9,839 tokens once ended a task too early. The longest useful call
# took 2,474 tokens.
MAX_OUTPUT_TOKENS_PER_CALL = 4_000
# Observations cost the most tokens: only the last ones are sent in full.
FULL_EXCHANGES = 3
MAX_OBSERVATION_CHARS = 8000
# If nothing was edited at this step, the agent is told to try an edit.
EDIT_REMINDER_STEP = 6
# High on purpose. The sandbox cuts the end of a long output, where the test
# errors are. PromptManager cuts the middle instead.
MAX_SANDBOX_OUTPUT_CHARS = 200_000
EMPTY_OUTPUT_HINT = (
    "(nothing was printed, so this reply is wasted: tools return their "
    "result, always write print(tool(...)))"
)
MCP_SERVER_SCRIPT = Path(__file__).parent / "mcp_tools_swebench.py"
# Longer than run_tests, so that run_tests always ends by itself first.
MCP_REQUEST_TIMEOUT_SECONDS = RUN_TESTS_TIMEOUT_SECONDS + 30.0
# The MCP client only gives a few safe variables to the server. Docker may need
# these ones too.
DOCKER_ENV_VARS = (
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "XDG_RUNTIME_DIR",
)
PATCH_START = "diff --git "

# The example is invented: it must never come from a real task.
SWEBENCH_INSTRUCTIONS = """Fix the issue given by the user in the \
repository located in /testbed. Your code does not run in the repository: \
only the functions of the manual can reach it. Never use open(), and never \
import os or the packages of the repository.

Method. Replies are scarce: put every call you can already write in the same \
block.
1. Locate the faulty code: several searches in one block.
2. Read the code around it: read_file, 150 lines at most per block, over \
several places if needed.
3. Fix the root cause in the library code with the smallest change, and call \
run_tests() in the same block, after the edit.
4. If the tests of the issue pass, the fix is checked: submit in the next \
reply, without any other check. If they fail, correct the fix.

Tools print nothing by themselves: a call without print() shows you nothing \
and wastes a reply.

Example of a whole task, one reply at a time. The observations are sent to \
you: never write them yourself.

Thought: I look for the function named in the issue.
```python
print(search_code("def gap", "*.py"))
print(search_code("gap(", "pkg/mod.py"))
```<end_code>

Observation:
/testbed/pkg/mod.py:41 def gap(a, b):
/testbed/pkg/mod.py:41 def gap(a, b):

Thought: gap is at pkg/mod.py:41, I read it.
```python
print(read_file("/testbed/pkg/mod.py", 35, 60))
```<end_code>

Observation:
[...]
41: def gap(a, b):
42:     return a + b
[...]

Thought: The sign is wrong at line 42, I fix it and run the tests.
```python
print(edit_file("/testbed/pkg/mod.py", \'\'\'    return a + b
\'\'\', \'\'\'    return a - b
\'\'\'))
print(run_tests())
```<end_code>

Observation:
Edited /testbed/pkg/mod.py.
[...]
12 passed

Thought: The tests pass, I submit.
```python
final_answer(get_patch())
```<end_code>

Rules:
- Always write print(tool(...)), run_tests() included.
- old_str must be copied exactly from the file, without the line numbers, \
and appear only once in it.
- Do not edit the tests: they are restored before grading.
- Do not write a script to reproduce the issue: run_tests() already checks it.
- Tests may fail for reasons unrelated to the issue: do not fix those.
- Do not look for the solution online or in the git history.
- You have 30 replies and 10000 output tokens in total: be brief, and never \
rewrite a whole file. Old outputs are removed from the conversation, so note \
the useful paths and line numbers in your Thought.

Only your first code block is executed. To quote code in your Thought, write \
it between single backticks, never in a block: the only block of your reply \
is the code to execute."""


def build_task_prompt(task: SWEBenchTaskInput) -> str:
    """Build the user prompt: the issue, then its hints if there are any."""
    prompt = f"Issue:\n{task.problem_statement}"
    if task.hints_text.strip():
        prompt += f"\n\nHints:\n{task.hints_text}"
    return prompt


def server_environment(
    container_name: str, eval_script_file: Path
) -> dict[str, str]:
    """Build the environment variables of the MCP server.

    The API keys are left out, because the server does not need them.

    Args:
        container_name: Running container used by the tools.
        eval_script_file: File on the host that holds the eval_script.

    Returns:
        The variables for the server and for the Docker client.
    """
    environment = {
        name: os.environ[name]
        for name in DOCKER_ENV_VARS
        if name in os.environ
    }
    environment["AGENT_SMITH_CONTAINER"] = container_name
    environment["AGENT_SMITH_EVAL_SCRIPT"] = str(eval_script_file)
    return environment


def with_container_patch(
    solution: SolutionOutput, docker: DockerManager
) -> SolutionOutput:
    """Use the diff of the container if the agent submitted no patch.

    A run can hit a limit after a good fix, but before final_answer(). Its work
    is then read from the container.

    Args:
        solution: Result of the agent loop.
        docker: The running container of the task.

    Returns:
        The solution, with a patch if there is one. If nothing was changed,
        ``success`` is False. If the patch cannot be read, the solution stays
        the same.
    """
    if solution.solution.startswith(PATCH_START):
        return solution
    try:
        patch = get_patch(docker)
    except AgentSmithException as err:
        logger.error(f"Could not read the patch of the container: {err}")
        return solution
    if not patch.startswith(PATCH_START):
        return solution.model_copy(
            update={
                "solution": "",
                "success": False,
                "error": solution.error
                or "The agent submitted an empty patch.",
            }
        )
    return solution.model_copy(update={"solution": patch})


def solve(
    task: SWEBenchTaskInput,
    docker: DockerManager,
    model_name: str | None,
    provider_url: str | None,
    deadline: float,
) -> SolutionOutput:
    """Run the agent loop on one task, in its running container.

    Args:
        task: The task to solve.
        docker: The running container of the task.
        model_name: The only model to use. None uses the model of each
            provider.
        provider_url: The only provider to use. None uses all of them, with
            fallback.
        deadline: Time, from time.monotonic(), at which the loop must stop.

    Returns:
        The patch and the metrics of every step. An LLM error or a missing
        final answer is reported in its ``error`` field.

    Raises:
        AgentSmithException: If no provider can be used, or if the MCP server
            cannot be reached.
    """
    llm_clients = build_clients(
        provider_url,
        model_name,
        LLM_CALL_TIMEOUT_SECONDS,
        PROVIDERS_AND_MODELS_SWEBENCH,
        TEMPERATURE,
    )
    try:
        with tempfile.TemporaryDirectory(prefix="agent_smith_") as tmp_dir:
            eval_script_file = Path(tmp_dir) / "eval.sh"
            eval_script_file.write_text(task.eval_script, encoding="utf-8")
            # The generated code needs no directory: it runs on the host, and
            # /testbed only exists in the container.
            with SandboxRunner(
                config=SandboxConfig(allowed_directories=[]),
                mcp_spec=MCPServerSpec(
                    command=sys.executable,
                    args=[str(MCP_SERVER_SCRIPT)],
                    cwd=str(MCP_SERVER_SCRIPT.parent),
                    env=server_environment(
                        docker.container_name, eval_script_file
                    ),
                ),
                mcp_request_timeout_seconds=MCP_REQUEST_TIMEOUT_SECONDS,
                max_output_chars=MAX_SANDBOX_OUTPUT_CHARS,
            ) as sandbox:
                agent_loop = AgentLoop(
                    AgentLimits(
                        max_iterations=MAX_ITERATIONS,
                        max_input_tokens=MAX_INPUT_TOKENS,
                        max_output_tokens=MAX_OUTPUT_TOKENS,
                        max_output_tokens_per_call=MAX_OUTPUT_TOKENS_PER_CALL,
                        full_exchanges=FULL_EXCHANGES,
                        keep_old_exchanges=True,
                    ),
                    RetryingClient(llm_clients),
                    sandbox,
                    CodeExtractor(),
                    PromptManager(
                        sandbox.manual,
                        MAX_OBSERVATION_CHARS,
                        EMPTY_OUTPUT_HINT,
                        SWEBENCH_INSTRUCTIONS,
                    ),
                    SWEBenchReminders(MAX_ITERATIONS, EDIT_REMINDER_STEP),
                )
                solution = agent_loop.run(
                    task_id=task.instance_id,
                    benchmark="swebench",
                    user_prompt=build_task_prompt(task),
                    deadline=deadline,
                )
        return with_container_patch(solution, docker)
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

    # Before the container starts: after a signal, it must still be removed.
    install_signal_handlers()

    try:
        args = parse_args("agent_swebench")
        load_dotenv()
        task = load_task(args.task_file, SWEBenchTaskInput)
        check_output_path(args.output)
        logger.info(f"Task loaded: {task.instance_id} ({task.docker_image})")

        with DockerManager(task.docker_image, task.instance_id) as docker:
            logger.info(f"Container ready: {docker.container_name}")
            solution = solve(
                task=task,
                docker=docker,
                model_name=args.model_name,
                provider_url=args.provider_url,
                deadline=time_deadline,
            )
            # The loop only measures itself: add the start-up time.
            solution.total_time_seconds = time.monotonic() - time_start
            # Written first, because removing the container can be slow.
            solution.to_file(args.output)
        logger.info(
            f"success={solution.success}, "
            f"iterations number={solution.iterations}, "
            f"time remaining={time_deadline - time.monotonic():.1f}"
        )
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
