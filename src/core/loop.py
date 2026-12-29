"""Agent loop: Thought -> Code -> Observation.

The loop only coordinates collaborators that it receives from the outside
(dependency injection): an LLM client, a code extractor, a sandbox and a
prompt manager. It never creates them, so tests can replace them with fakes.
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
from src.models.models_private import ExecutionResult, LLMResponse, AgentLimits
from src.models.models_public import SolutionOutput, StepMetrics

logger = get_logger(__name__)

STOP_SEQUENCES = ["<end_code>", "\nObservation:"]
MIN_REMAINING_OUTPUT_TOKENS = 100
# A provider may bill more than the max_tokens it was given: 8 to 75 more
# were measured on Gemini, and the benchmark fails any task above its
# limit. This much of the output budget is never asked for.
OUTPUT_TOKENS_SAFETY_MARGIN = 100
# Floors, not allocations: below them an iteration cannot produce
# anything, so it is not started. They are the only thing the deadline
# gate needs, because the sandbox is handed the time that is actually
# left when its turn comes, rather than a share reserved in advance.
MIN_REMAINING_LLM_SECONDS = 5.0
MIN_REMAINING_SANDBOX_SECONDS = 3.0
# Deliberately low, so that the estimate of the input tokens is rather high:
# too low an estimate starts a call that ends above the limit. Measured on
# 96 MBPP calls: 3.6 on a first call, but down to 2.57 once the history is
# full of code and digits.
CHARS_PER_TOKEN = 2.25


class LLMClient(Protocol):
    current_request_attempts: int

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None
    ) -> LLMResponse: ...


class Sandbox(Protocol):
    def execute(
        self, code: str, remaining_task_seconds: float | None = None
    ) -> ExecutionResult: ...


class Reminders(Protocol):
    def note(self, step: int, code: str, output: str) -> str: ...


def estimate_input_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate the input tokens of a call from the length of its messages.

    Args:
        messages: All the messages of the next call.

    Returns:
        The total number of characters divided by CHARS_PER_TOKEN.
    """
    chars = sum(len(message["content"]) for message in messages)
    return int(chars / CHARS_PER_TOKEN)


def trim_history(
    messages: list[dict[str, Any]],
    full_exchanges: int,
    keep_old_exchanges: bool,
) -> list[dict[str, Any]]:
    """Bound the history, called after each new exchange.

    Only one exchange leaves the window per call, so the observations
    already replaced are never touched again.

    Args:
        messages: System prompt, task, then (assistant, user) pairs.
        full_exchanges: Number of last exchanges kept in full.
        keep_old_exchanges: Keep what the LLM wrote in the older ones and
            replace their observation by one line, rather than drop them.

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
    return messages[:index] + [removed] + messages[index + 1:]


class AgentLoop:
    def __init__(
        self,
        agent_limits: AgentLimits,
        llm: LLMClient,
        sandbox: Sandbox,
        extractor: CodeExtractor,
        prompt_manager: PromptManager,
        reminders: Reminders | None = None,
    ) -> None:
        self.agent_limits: AgentLimits = agent_limits
        self.llm: LLMClient = llm
        self.sandbox: Sandbox = sandbox
        self.extractor: CodeExtractor = extractor
        self.prompt_manager: PromptManager = prompt_manager
        # Optional note at the end of each observation; None adds nothing.
        self.reminders: Reminders | None = reminders

    def run(
        self, task_id: str,
        benchmark: str,
        user_prompt: str,
        deadline: float | None = None
    ) -> SolutionOutput:
        """Iterate until final_answer() is called or a limit is reached.

        Each iteration asks the LLM for code, executes it in the sandbox and
        sends the observation back to the LLM. A response without any code
        also uses up an iteration: the LLM is told how to fix it.

        Args:
            task_id: MBPP task_id or SWE-bench instance_id.
            benchmark: "mbpp" or "swebench".
            user_prompt: Task statement.
            deadline: deadline for the end of the task

        Returns:
            The solution and the metrics of every step. A handled failure
            (LLM error, no final answer) is reported in the ``error`` field
            instead of being raised.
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
            MIN_REMAINING_LLM_SECONDS + MIN_REMAINING_SANDBOX_SECONDS)

        for iteration in range(1, self.agent_limits.max_iterations + 1):
            if deadline is not None:
                remaining_time = deadline - time.monotonic()
                if remaining_time < min_remaining:
                    error = str(TaskDeadlineExceededError(
                        f"Time remaining is below the threshold limit "
                        f"of {min_remaining} seconds."
                    ))
                    break
                # Only the sandbox floor is withheld, so that the call
                # cannot eat the whole budget and leave the execution
                # that follows it with nothing.
                llm_timeout = remaining_time - MIN_REMAINING_SANDBOX_SECONDS
            output_tokens_used = sum(step.output_tokens for step in steps)
            output_tokens_remaining = (
                self.agent_limits.max_output_tokens - output_tokens_used
                - OUTPUT_TOKENS_SAFETY_MARGIN)
            if output_tokens_remaining < MIN_REMAINING_OUTPUT_TOKENS:
                error = str(TokenLimitExceededError(
                    f"number of output tokens is below the threshold limit "
                    f"of {MIN_REMAINING_OUTPUT_TOKENS}, after keeping "
                    f"{OUTPUT_TOKENS_SAFETY_MARGIN} in reserve"
                    ))
                break
            # One runaway answer must not cost the whole task: below its
            # own cap, the next iterations can still recover.
            call_max_tokens = output_tokens_remaining
            if self.agent_limits.max_output_tokens_per_call is not None:
                call_max_tokens = min(
                    call_max_tokens,
                    self.agent_limits.max_output_tokens_per_call,
                )

            input_tokens_used = sum(step.input_tokens for step in steps)
            input_tokens_estimate = estimate_input_tokens(messages)
            if (input_tokens_used + input_tokens_estimate
                    > self.agent_limits.max_input_tokens):
                error = str(TokenLimitExceededError(
                    f"Not enough input tokens left: {input_tokens_used} used, "
                    f"about {input_tokens_estimate} needed, limit "
                    f"{self.agent_limits.max_input_tokens}."
                ))
                break

            try:
                response = self.llm.generate(
                    messages,
                    STOP_SEQUENCES,
                    call_max_tokens,
                    task_timeout=llm_timeout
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
            messages.append(
                {"role": "user", "content": step.sandbox_output}
            )
            messages = trim_history(
                messages,
                self.agent_limits.full_exchanges,
                self.agent_limits.keep_old_exchanges,
            )
        else:
            error = str(MaxIterationsReachedError(
                f"Reached the maximum of {self.agent_limits.max_iterations} "
                "iterations without a final answer."
            ))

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
        """Extract the code of an LLM response and execute it.

        Args:
            iteration: 1-indexed step number.
            llm_response: The response to extract the code from.
            request_attempts: Attempts it took to obtain this response.
            deadline: Deadline for the end of the task, narrowing this
                execution. The time left is read here rather than passed
                in by the caller, because only this point, once the LLM
                has answered, knows how much of it is really left.

        Returns:
            The step metrics, whose ``sandbox_output`` is the observation
            for the LLM (the raw output on a final answer), the
            execution result (``None`` if nothing was executed), and why
            the loop must stop if the code raised SystemExit or
            KeyboardInterrupt (``None`` otherwise).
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
                # Nothing is sent back to the LLM: record the raw output.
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
            # The public contract counts the retries, not the calls:
            # 0 means the first attempt answered.
            retries=max(request_attempts - 1, 0),
        )
        return step, exec_result, interruption
