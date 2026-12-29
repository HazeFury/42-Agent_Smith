"""The agent loop: Thought, Code, Observation.

The LLM client, the extractor, the sandbox and the prompts are given to the
loop, which never creates them. The tests can then use fake ones.
"""

import time
from typing import Any, Protocol

from src.core.exceptions import (
    AgentSmithException,
    CodeExtractionError,
    MaxIterationsReachedError,
    TaskDeadlineExceededError,
    TokenLimitExceededError,
)
from src.core.extraction import CodeExtractor
from src.core.logger import get_logger
from src.core.prompt import PromptManager
from src.core.shutdown import ShutdownRequested
from src.models.models_private import AgentLimits, ExecutionResult, LLMResponse
from src.models.models_public import SolutionOutput, StepMetrics

logger = get_logger(__name__)

STOP_SEQUENCES = ["<end_code>", "\nObservation:"]
MIN_REMAINING_OUTPUT_TOKENS = 100
# Kept in reserve: a provider may write more tokens than max_tokens.
OUTPUT_TOKENS_SAFETY_MARGIN = 100
# With less time than this, a new step cannot succeed.
MIN_REMAINING_LLM_SECONDS = 5.0
MIN_REMAINING_SANDBOX_SECONDS = 3.0
# Low on purpose: it is safer to expect too many input tokens than too few. The
# lowest value measured on 96 calls is 2.57.
CHARS_PER_TOKEN = 2.25


class LLMClient(Protocol):
    """What the loop needs from an LLM client."""

    current_request_attempts: int

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        """Send the messages and return the answer of the LLM."""


class Sandbox(Protocol):
    """What the loop needs from a sandbox."""

    def execute(
        self, code: str, remaining_task_seconds: float | None = None
    ) -> ExecutionResult:
        """Run the code and return its result."""


class Reminders(Protocol):
    """What the loop needs to add a note to an observation."""

    def note(self, step: int, code: str, output: str) -> str:
        """Return the note to add after a step."""


def estimate_input_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate the input tokens of a call from its number of characters.

    Args:
        messages: All the messages of the next call.

    Returns:
        The number of characters divided by CHARS_PER_TOKEN.
    """
    chars = sum(len(message["content"]) for message in messages)
    return int(chars / CHARS_PER_TOKEN)


def trim_history(
    messages: list[dict[str, Any]],
    full_exchanges: int,
    keep_old_exchanges: bool,
) -> list[dict[str, Any]]:
    """Shorten the history after a new exchange.

    Args:
        messages: System prompt, task, then (assistant, user) pairs.
        full_exchanges: Number of recent exchanges kept in full.
        keep_old_exchanges: True replaces each old observation by one line.
            False removes the old exchanges.

    Returns:
        The messages of the next call.
    """
    window = 2 * full_exchanges
    if len(messages) - 2 <= window:
        return messages
    if not keep_old_exchanges:
        return messages[:2] + messages[-window:]
    index = len(messages) - window - 1
    lines = len(messages[index]["content"].splitlines()) - 1
    removed = {
        "role": "user",
        "content": (
            f"Observation:\n[old output removed, {lines} line(s): "
            f"call the tool again if you need it]"
        ),
    }
    return messages[:index] + [removed] + messages[index + 1 :]


class AgentLoop:
    """Ask the LLM for code, run it, send back the result, and repeat."""

    def __init__(
        self,
        agent_limits: AgentLimits,
        llm: LLMClient,
        sandbox: Sandbox,
        extractor: CodeExtractor,
        prompt_manager: PromptManager,
        reminders: Reminders | None = None,
    ) -> None:
        """Store the limits and the parts of the loop.

        Args:
            agent_limits: Limits of the task.
            llm: Client that calls the LLM.
            sandbox: Sandbox that runs the code.
            extractor: Finds the code in the LLM output.
            prompt_manager: Builds the messages.
            reminders: Adds a note to each observation. None adds nothing.
        """
        self.agent_limits: AgentLimits = agent_limits
        self.llm: LLMClient = llm
        self.sandbox: Sandbox = sandbox
        self.extractor: CodeExtractor = extractor
        self.prompt_manager: PromptManager = prompt_manager
        self.reminders: Reminders | None = reminders

    def run(
        self,
        task_id: str,
        benchmark: str,
        user_prompt: str,
        deadline: float | None = None,
    ) -> SolutionOutput:
        """Run the loop until final_answer() is called or a limit is reached.

        An answer without valid code also uses one iteration: the LLM is told
        how to fix it.

        Args:
            task_id: Identifier of the task.
            benchmark: "mbpp" or "swebench".
            user_prompt: Description of the task.
            deadline: Time, from time.monotonic(), at which the loop must stop.
                None sets no time limit.

        Returns:
            The solution and the metrics of every step. An LLM error or a
            missing final answer is reported in its ``error`` field.
        """
        start_time = time.monotonic()
        system_prompt = self.prompt_manager.build_system_prompt()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        steps: list[StepMetrics] = []
        total_requests = 0
        solution = ""
        success = False
        error: str | None = None
        remaining_time: float | None = None
        llm_timeout: float | None = None
        min_remaining = (
            MIN_REMAINING_LLM_SECONDS + MIN_REMAINING_SANDBOX_SECONDS
        )

        for iteration in range(1, self.agent_limits.max_iterations + 1):
            if deadline is not None:
                remaining_time = deadline - time.monotonic()
                if remaining_time < min_remaining:
                    error = str(
                        TaskDeadlineExceededError(
                            f"Time remaining is below the threshold limit "
                            f"of {min_remaining} seconds."
                        )
                    )
                    break
                # Keep some time for the sandbox, which runs after this call.
                llm_timeout = remaining_time - MIN_REMAINING_SANDBOX_SECONDS
            output_tokens_used = sum(step.output_tokens for step in steps)
            output_tokens_remaining = (
                self.agent_limits.max_output_tokens
                - output_tokens_used
                - OUTPUT_TOKENS_SAFETY_MARGIN
            )
            if output_tokens_remaining < MIN_REMAINING_OUTPUT_TOKENS:
                error = str(
                    TokenLimitExceededError(
                        f"number of output tokens is below the threshold limit"
                        f" of {MIN_REMAINING_OUTPUT_TOKENS}, after keeping "
                        f"{OUTPUT_TOKENS_SAFETY_MARGIN} in reserve"
                    )
                )
                break
            # One very long answer must not use all the tokens of the task.
            call_max_tokens = output_tokens_remaining
            if self.agent_limits.max_output_tokens_per_call is not None:
                call_max_tokens = min(
                    call_max_tokens,
                    self.agent_limits.max_output_tokens_per_call,
                )

            input_tokens_used = sum(step.input_tokens for step in steps)
            input_tokens_estimate = estimate_input_tokens(messages)
            if (
                input_tokens_used + input_tokens_estimate
                > self.agent_limits.max_input_tokens
            ):
                error = str(
                    TokenLimitExceededError(
                        f"Not enough input tokens left: {input_tokens_used} "
                        f"used, about {input_tokens_estimate} needed, limit "
                        f"{self.agent_limits.max_input_tokens}."
                    )
                )
                break

            try:
                response = self.llm.generate(
                    messages,
                    STOP_SEQUENCES,
                    call_max_tokens,
                    task_timeout=llm_timeout,
                )
            except AgentSmithException as err:
                logger.error(f"LLM call failed at step {iteration}: {err}")
                error = f"LLM call failed: {err}"
                break
            finally:
                request_attempts = self.llm.current_request_attempts
                total_requests += request_attempts

            step, exec_result, interruption = self._run_step(
                iteration, response, request_attempts, deadline
            )
            steps.append(step)

            if interruption is not None:
                logger.warning(interruption)
                error = interruption
                break

            if exec_result is not None and exec_result.is_final_answer:
                success = True
                solution = exec_result.final_answer_value or ""
                break

            messages.append({"role": "assistant", "content": response.text})
            messages.append({"role": "user", "content": step.sandbox_output})
            messages = trim_history(
                messages,
                self.agent_limits.full_exchanges,
                self.agent_limits.keep_old_exchanges,
            )
        else:
            error = str(
                MaxIterationsReachedError(
                    "Reached the maximum of "
                    f"{self.agent_limits.max_iterations} "
                    "iterations without a final answer."
                )
            )

        return SolutionOutput(
            task_id=task_id,
            benchmark=benchmark,
            success=success,
            solution=solution,
            iterations=len(steps),
            total_requests=total_requests,
            total_input_tokens=sum(step.input_tokens for step in steps),
            total_output_tokens=sum(step.output_tokens for step in steps),
            total_time_seconds=time.monotonic() - start_time,
            steps=steps,
            system_prompt=system_prompt,
            error=error,
        )

    def _run_step(
        self,
        iteration: int,
        llm_response: LLMResponse,
        request_attempts: int,
        deadline: float | None = None,
    ) -> tuple[StepMetrics, ExecutionResult | None, str | None]:
        """Extract the code of an LLM answer and run it.

        Args:
            iteration: Step number, counted from 1.
            llm_response: The answer of the LLM.
            request_attempts: Number of attempts needed to get this answer.
            deadline: Time at which the loop must stop. None sets no time
                limit.

        Returns:
            The metrics of the step, the result of the execution (None if
            nothing was run), and the reason to stop the loop (None to
            continue).
        """
        code = ""
        exec_result: ExecutionResult | None = None
        interruption: str | None = None
        try:
            extraction = self.extractor.extract(llm_response.text)
        except CodeExtractionError as err:
            observation = self.prompt_manager.format_extraction_failure(
                err.message
            )
        else:
            code = extraction.code
            remaining_task_seconds = (
                deadline - time.monotonic() if deadline is not None else None
            )
            try:
                exec_result = self.sandbox.execute(
                    code, remaining_task_seconds=remaining_task_seconds
                )
            except ShutdownRequested:
                raise  # SIGTERM or Ctrl+C, not the generated code
            except (SystemExit, KeyboardInterrupt) as exc:
                interruption = (
                    f"The sandboxed code raised {type(exc).__name__}: "
                    "the agent stops here."
                )
            if exec_result is None:
                observation = interruption or ""
            elif exec_result.is_final_answer:
                # The LLM will not read this output: keep it in full.
                observation = exec_result.output
            else:
                observation = self.prompt_manager.format_observation(
                    exec_result.output, extraction.feedback()
                )

        if self.reminders is not None and not (
            exec_result is not None and exec_result.is_final_answer
        ):
            note = self.reminders.note(
                iteration, code, exec_result.output if exec_result else ""
            )
            observation = f"{observation}\n{note}"

        step = StepMetrics(
            step=iteration,
            input_tokens=llm_response.input_tokens,
            output_tokens=llm_response.output_tokens,
            request_time_ms=llm_response.request_time_ms,
            api_url=llm_response.api_url,
            model_name=llm_response.model_name,
            llm_output=llm_response.text,
            sandbox_input=code,
            sandbox_output=observation,
            # Retries, not calls: 0 means that the first call worked.
            retries=max(request_attempts - 1, 0),
        )
        return step, exec_result, interruption
