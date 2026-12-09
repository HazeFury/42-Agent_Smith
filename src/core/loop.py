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
from src.models.models_private import ExecutionResult, LLMResponse, AgentLimits
from src.models.models_public import SolutionOutput, StepMetrics

logger = get_logger(__name__)

STOP_SEQUENCES = ["<end_code>", "\nObservation:"]
MIN_REMAINING_OUTPUT_TOKENS = 100
# Time an LLM call needs to be worth starting. The floor for one more
# iteration is this plus the sandbox budget, kept in AgentLimits.
MIN_REMAINING_LLM_SECONDS = 5.0
# Deliberately low, so that the estimate of the input tokens is rather high.
CHARS_PER_TOKEN = 3


class LLMClient(Protocol):
    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None
    ) -> LLMResponse: ...


class Sandbox(Protocol):
    def execute(self, code: str) -> ExecutionResult: ...


def estimate_input_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate the input tokens of a call from the length of its messages.

    Args:
        messages: All the messages of the next call.

    Returns:
        The total number of characters divided by CHARS_PER_TOKEN.
    """
    chars = sum(len(message["content"]) for message in messages)
    return chars // CHARS_PER_TOKEN


class AgentLoop:
    def __init__(
        self,
        agent_limits: AgentLimits,
        llm: LLMClient,
        sandbox: Sandbox,
        extractor: CodeExtractor,
        prompt_manager: PromptManager,
    ) -> None:
        self.agent_limits: AgentLimits = agent_limits
        self.llm: LLMClient = llm
        self.sandbox: Sandbox = sandbox
        self.extractor: CodeExtractor = extractor
        self.prompt_manager: PromptManager = prompt_manager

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
        # Kept out of the LLM budget so that the execution following the call
        # still fits before the deadline.
        sandbox_reserve = self.agent_limits.sandbox_timeout_seconds
        min_remaining = sandbox_reserve + MIN_REMAINING_LLM_SECONDS

        for iteration in range(1, self.agent_limits.max_iterations + 1):
            if deadline is not None:
                remaining_time = deadline - time.monotonic()
                if remaining_time < min_remaining:
                    error = str(TaskDeadlineExceededError(
                        f"Time remaining is below the threshold limit "
                        f"of {min_remaining} seconds."
                    ))
                    break
                llm_timeout = remaining_time - sandbox_reserve
            output_tokens_used = sum(step.output_tokens for step in steps)
            output_tokens_remaining = (
                self.agent_limits.max_output_tokens - output_tokens_used)
            if output_tokens_remaining < MIN_REMAINING_OUTPUT_TOKENS:
                error = str(TokenLimitExceededError(
                    f"number of output tokens is below the threshold limit "
                    f"of {MIN_REMAINING_OUTPUT_TOKENS}"
                    ))
                break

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

            total_requests += 1

            try:
                response = self.llm.generate(
                    messages,
                    STOP_SEQUENCES,
                    output_tokens_remaining,
                    task_timeout=llm_timeout
                    )
            except AgentSmithException as err:
                total_requests += err.retries
                logger.error(f"LLM call failed at step {iteration}: {err}")
                error = f"LLM call failed: {err}"
                break

            total_requests += response.retries
            step, exec_result = self._run_step(iteration, response)
            steps.append(step)

            if exec_result is not None and exec_result.is_final_answer:
                success = True
                solution = exec_result.final_answer_value or ""
                break

            messages = messages[:2] + messages[2:][-2:]
            messages.append({"role": "assistant", "content": response.text})
            messages.append(
                {"role": "user", "content": step.sandbox_output}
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
        self, iteration: int, llm_response: LLMResponse
    ) -> tuple[StepMetrics, ExecutionResult | None]:
        """Extract the code of an LLM response and execute it.

        Returns:
            The step metrics, whose ``sandbox_output`` is the observation
            for the LLM (the raw output on a final answer), and the
            execution result (``None`` if nothing was executed).
        """
        code = ""
        exec_result: ExecutionResult | None = None
        try:
            extraction = self.extractor.extract(llm_response.text)
        except CodeExtractionError as err:
            observation = self.prompt_manager.format_extraction_failure(
                err.message
            )
        else:
            code = extraction.code
            exec_result = self.sandbox.execute(code)
            if exec_result.is_final_answer:
                # Nothing is sent back to the LLM: record the raw output.
                observation = exec_result.output
            else:
                observation = self.prompt_manager.format_observation(
                    exec_result.output, extraction.feedback()
                )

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
            retries=llm_response.retries,
        )
        return step, exec_result
