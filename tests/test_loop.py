"""Tests for the agent loop, with a fake LLM and a fake sandbox."""

import time
from typing import Any

from src.core.exceptions import AgentSmithException
from src.core.extraction import CodeExtractor
from src.core.loop import AgentLoop
from src.core.prompt import PromptManager
from src.models.models_private import (
    AgentLimits,
    ExecutionResult,
    LLMResponse,
)
from src.models.models_public import SolutionOutput

CODE = "```python\nprint(1)\n```"


class FakeLLM:
    """Return the scripted replies in order and record each call."""

    def __init__(self, replies: list[str | Exception]) -> None:
        self.replies = list(replies)
        self.histories: list[list[dict[str, Any]]] = []
        self.stop_sequences: list[list[str] | None] = []
        self.max_tokens: list[int | None] = []
        self.task_timeouts: list[float | None] = []

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        self.histories.append(list(messages))
        self.stop_sequences.append(stop_sequences)
        self.max_tokens.append(max_tokens)
        self.task_timeouts.append(task_timeout)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return LLMResponse(
            text=reply, input_tokens=10, output_tokens=5, request_time_ms=1.0
        )


class FakeSandbox:
    """Return the scripted results in order and record the code."""

    def __init__(self, results: list[ExecutionResult]) -> None:
        self.results = list(results)
        self.executed: list[str] = []

    def execute(self, code: str) -> ExecutionResult:
        self.executed.append(code)
        return self.results.pop(0)


def final(value: str) -> ExecutionResult:
    return ExecutionResult(is_final_answer=True, final_answer_value=value)


def run(
    llm: FakeLLM,
    sandbox: FakeSandbox,
    max_iterations: int = 10,
    max_output_tokens: int = 1500,
    deadline: float | None = None,
) -> SolutionOutput:
    limits = AgentLimits(
        max_iterations=max_iterations,
        max_input_tokens=6000,
        max_output_tokens=max_output_tokens,
    )
    loop = AgentLoop(limits, llm, sandbox, CodeExtractor(), PromptManager())
    return loop.run("1", "mbpp", "task", deadline)


def test_stops_on_final_answer() -> None:
    llm = FakeLLM([CODE, CODE])
    sandbox = FakeSandbox([ExecutionResult(output="1"), final("done")])

    output = run(llm, sandbox)

    assert output.success is True
    assert output.solution == "done"
    assert output.error is None
    assert [step.step for step in output.steps] == [1, 2]
    assert output.iterations == output.total_requests == 2
    assert output.total_input_tokens == 20
    assert output.total_output_tokens == 10
    assert output.steps[-1].sandbox_output == ""


def test_observation_is_sent_back_to_the_llm() -> None:
    llm = FakeLLM([CODE, CODE])
    sandbox = FakeSandbox([ExecutionResult(output="42"), final("done")])

    run(llm, sandbox)

    assert [m["role"] for m in llm.histories[1]] == [
        "system", "user", "assistant", "user"
    ]
    assert llm.histories[1][2]["content"] == CODE
    assert llm.histories[1][3]["content"] == "Observation:\n42"


def test_response_without_code_uses_an_iteration() -> None:
    llm = FakeLLM(["no code here", CODE])
    sandbox = FakeSandbox([final("done")])

    output = run(llm, sandbox)

    assert output.success is True
    assert output.iterations == 2
    assert len(sandbox.executed) == 1
    assert output.steps[0].sandbox_input == ""
    assert "No executable code" in llm.histories[1][-1]["content"]


def test_stops_at_max_iterations() -> None:
    llm = FakeLLM([CODE] * 3)
    sandbox = FakeSandbox([ExecutionResult()] * 3)

    output = run(llm, sandbox, max_iterations=3)

    assert output.success is False
    assert output.iterations == 3
    assert output.error is not None and "maximum of 3" in output.error


def test_llm_failure_keeps_previous_steps() -> None:
    llm = FakeLLM([CODE, AgentSmithException("boom")])
    sandbox = FakeSandbox([ExecutionResult(output="1")])

    output = run(llm, sandbox)

    assert output.success is False
    assert output.iterations == 1
    assert output.total_requests == 2
    assert output.error is not None and "boom" in output.error


def test_stop_sequences_are_sent_to_the_llm() -> None:
    llm = FakeLLM([CODE, CODE])
    sandbox = FakeSandbox([ExecutionResult(output="1"), final("done")])

    run(llm, sandbox)

    expected = ["<end_code>", "\nObservation:"]
    assert llm.stop_sequences == [expected, expected]


def test_warning_is_added_to_the_observation() -> None:
    llm = FakeLLM([CODE + "\n" + CODE, CODE])
    sandbox = FakeSandbox([ExecutionResult(output="1"), final("done")])

    run(llm, sandbox)

    observation = llm.histories[1][-1]["content"]
    assert observation.startswith("Observation:\n1")
    assert "only your first code block" in observation
    assert len(sandbox.executed) == 2


def test_default_limit_is_ten_iterations() -> None:
    llm = FakeLLM([CODE] * 11)
    sandbox = FakeSandbox([ExecutionResult()] * 11)
    limits = AgentLimits(max_input_tokens=6000, max_output_tokens=1500)
    loop = AgentLoop(limits, llm, sandbox, CodeExtractor(), PromptManager())

    output = loop.run("1", "mbpp", "task")

    assert output.iterations == output.total_requests == 10
    assert output.error is not None and "maximum of 10" in output.error


def test_output_budget_caps_max_tokens() -> None:
    llm = FakeLLM([CODE] * 5)
    sandbox = FakeSandbox([ExecutionResult()] * 5)

    output = run(llm, sandbox, max_output_tokens=108)

    # 108 then 103 tokens remain; 98 is below the minimum of 100.
    assert llm.max_tokens == [108, 103]
    assert output.success is False
    assert output.iterations == output.total_requests == 2
    assert output.total_output_tokens == 10
    assert output.error is not None and "output tokens" in output.error


def test_exhausted_output_budget_makes_no_llm_call() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([])

    output = run(llm, sandbox, max_output_tokens=50)

    assert llm.max_tokens == []
    assert output.success is False
    assert output.iterations == output.total_requests == 0
    assert output.error is not None and "output tokens" in output.error


def test_history_keeps_only_the_last_two_exchanges() -> None:
    replies = [f"```python\nprint({n})\n```" for n in (1, 2, 3, 4)]
    llm = FakeLLM(list(replies))
    sandbox = FakeSandbox(
        [
            ExecutionResult(output="one"),
            ExecutionResult(output="two"),
            ExecutionResult(output="three"),
            final("done"),
        ]
    )

    run(llm, sandbox)

    first_call, fourth_call = llm.histories[0], llm.histories[3]
    assert [m["role"] for m in fourth_call] == [
        "system", "user", "assistant", "user", "assistant", "user"
    ]
    assert fourth_call[:2] == first_call
    assert [m["content"] for m in fourth_call[2:]] == [
        replies[1], "Observation:\ntwo",
        replies[2], "Observation:\nthree",
    ]


def test_passed_deadline_makes_no_llm_call() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([])

    output = run(llm, sandbox, deadline=time.monotonic() - 1)

    assert llm.max_tokens == []
    assert output.success is False
    assert output.iterations == output.total_requests == 0
    assert output.error is not None and "Time remaining" in output.error


def test_distant_deadline_does_not_stop_the_loop() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    output = run(llm, sandbox, deadline=time.monotonic() + 60)

    assert output.success is True


def test_remaining_time_is_sent_to_the_llm() -> None:
    llm = FakeLLM([CODE, CODE])
    sandbox = FakeSandbox([ExecutionResult(output="1"), final("done")])

    run(llm, sandbox, deadline=time.monotonic() + 60)

    first, second = llm.task_timeouts
    assert first is not None and second is not None
    assert 0 < second <= first <= 60


def test_no_deadline_sends_no_timeout() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    run(llm, sandbox)

    assert llm.task_timeouts == [None]


class RetriedLLM(FakeLLM):
    """A fake LLM whose successful calls needed two retries."""

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        response = super().generate(messages)
        response.retries = 2
        return response


def test_retries_of_a_step_are_recorded() -> None:
    llm = RetriedLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    output = run(llm, sandbox)

    assert output.steps[0].retries == 2
    assert output.total_requests == 3
    assert output.iterations == 1


def test_retries_of_a_failed_call_are_counted() -> None:
    llm = FakeLLM([AgentSmithException("boom", retries=3)])

    output = run(llm, FakeSandbox([]))

    assert output.total_requests == 4
    assert output.iterations == 0
