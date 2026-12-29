"""Tests for the agent loop, with a fake LLM and a fake sandbox."""

import signal
import time
from typing import Any

import pytest

from src.core.exceptions import (
    AgentSmithException,
    MaxIterationsReachedError,
    TaskDeadlineExceededError,
    TokenLimitExceededError,
)
from src.core.extraction import CodeExtractor
from src.core.loop import AgentLoop, trim_history
from src.core.prompt import PromptManager
from src.core.shutdown import ShutdownRequested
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
        self.current_request_attempts = 1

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

    def __init__(self, results: list[ExecutionResult | BaseException]) -> None:
        self.results = list(results)
        self.executed: list[str] = []
        self.remaining_task_seconds: list[float | None] = []

    def execute(
        self, code: str, remaining_task_seconds: float | None = None
    ) -> ExecutionResult:
        self.executed.append(code)
        self.remaining_task_seconds.append(remaining_task_seconds)
        result = self.results.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


def final(value: str) -> ExecutionResult:
    return ExecutionResult(is_final_answer=True, final_answer_value=value)


def run(
    llm: FakeLLM,
    sandbox: FakeSandbox,
    max_iterations: int = 10,
    max_output_tokens: int = 1500,
    max_input_tokens: int = 6000,
    deadline: float | None = None,
    max_output_tokens_per_call: int | None = None,
) -> SolutionOutput:
    limits = AgentLimits(
        max_iterations=max_iterations,
        max_input_tokens=max_input_tokens,
        max_output_tokens=max_output_tokens,
        max_output_tokens_per_call=max_output_tokens_per_call,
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
        "system",
        "user",
        "assistant",
        "user",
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
    assert output.error.startswith(f"[{MaxIterationsReachedError.__name__}]")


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
    limits = AgentLimits(
        max_input_tokens=6000,
        max_output_tokens=1500,
    )
    loop = AgentLoop(limits, llm, sandbox, CodeExtractor(), PromptManager())

    output = loop.run("1", "mbpp", "task")

    assert output.iterations == output.total_requests == 10
    assert output.error is not None and "maximum of 10" in output.error
    assert output.error.startswith(f"[{MaxIterationsReachedError.__name__}]")


def test_one_call_cannot_use_the_whole_output_budget() -> None:
    """The cap applies until less than that is left for the task."""
    llm = FakeLLM([CODE, CODE])
    sandbox = FakeSandbox([ExecutionResult(output="1"), final("done")])

    run(llm, sandbox, max_output_tokens=208, max_output_tokens_per_call=105)

    assert llm.max_tokens == [105, 103]


def test_output_budget_caps_max_tokens() -> None:
    llm = FakeLLM([CODE] * 5)
    sandbox = FakeSandbox([ExecutionResult()] * 5)

    output = run(llm, sandbox, max_output_tokens=208)

    # 100 tokens are kept in reserve. The third call would only have 98 tokens,
    # below the minimum of 100.
    assert llm.max_tokens == [108, 103]
    assert output.success is False
    assert output.iterations == output.total_requests == 2
    assert output.total_output_tokens == 10
    assert output.error is not None and "output tokens" in output.error
    assert output.error.startswith(f"[{TokenLimitExceededError.__name__}]")


def test_the_reserve_is_never_asked_for() -> None:
    """150 left, 100 of them in reserve: the 50 usable are below the floor."""
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([])

    output = run(llm, sandbox, max_output_tokens=150)

    assert llm.max_tokens == []
    assert output.error is not None and "output tokens" in output.error


class OvershootingLLM(FakeLLM):
    """Bill 75 tokens more than the max_tokens it was given."""

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        super().generate(messages, stop_sequences, max_tokens, task_timeout)
        assert max_tokens is not None
        return LLMResponse(
            text=CODE,
            input_tokens=10,
            output_tokens=max_tokens + 75,
            request_time_ms=1.0,
        )


def test_a_provider_billing_over_max_tokens_stays_within_the_limit() -> None:
    llm = OvershootingLLM([CODE] * 5)
    sandbox = FakeSandbox([ExecutionResult()] * 5)

    output = run(llm, sandbox, max_output_tokens=1500)

    assert output.total_output_tokens <= 1500


def test_exhausted_output_budget_makes_no_llm_call() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([])

    output = run(llm, sandbox, max_output_tokens=50)

    assert llm.max_tokens == []
    assert output.success is False
    assert output.iterations == output.total_requests == 0
    assert output.error is not None and "output tokens" in output.error
    assert output.error.startswith(f"[{TokenLimitExceededError.__name__}]")


def test_exhausted_input_budget_makes_no_llm_call() -> None:
    """The estimated prompt alone is over the input budget: no LLM call."""
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([])

    output = run(llm, sandbox, max_input_tokens=1)

    assert llm.histories == []
    assert output.success is False
    assert output.iterations == output.total_requests == 0
    assert output.error is not None
    assert output.error.startswith(f"[{TokenLimitExceededError.__name__}]")
    assert "Not enough input tokens left" in output.error


class DenseInputLLM(FakeLLM):
    """Bill the input at the densest ratio measured on real MBPP runs."""

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        super().generate(messages, stop_sequences, max_tokens, task_timeout)
        chars = sum(len(message["content"]) for message in messages)
        return LLMResponse(
            text=CODE,
            input_tokens=round(chars / 2.57),
            output_tokens=5,
            request_time_ms=1.0,
        )


@pytest.mark.parametrize("output_chars", range(200, 2001, 100))
def test_a_dense_input_stays_within_the_limit(output_chars: int) -> None:
    """The last call must not start if it can end above the limit."""
    llm = DenseInputLLM([CODE] * 10)
    sandbox = FakeSandbox([ExecutionResult(output="7" * output_chars)] * 10)

    output = run(llm, sandbox, max_input_tokens=3000)

    assert output.iterations > 1
    assert output.total_input_tokens <= 3000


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
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert fourth_call[:2] == first_call
    assert [m["content"] for m in fourth_call[2:]] == [
        replies[1],
        "Observation:\ntwo",
        replies[2],
        "Observation:\nthree",
    ]


def test_passed_deadline_makes_no_llm_call() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([])

    output = run(llm, sandbox, deadline=time.monotonic() - 1)

    assert llm.max_tokens == []
    assert output.success is False
    assert output.iterations == output.total_requests == 0
    assert output.error is not None and "Time remaining" in output.error
    assert output.error.startswith(f"[{TaskDeadlineExceededError.__name__}]")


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


def test_llm_budget_withholds_only_the_sandbox_floor() -> None:
    """The LLM gets the remaining time minus the sandbox floor, not a share."""
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    run(llm, sandbox, deadline=time.monotonic() + 60)

    first = llm.task_timeouts[0]
    assert first is not None and 56.0 < first <= 57.0


def test_sandbox_is_given_the_time_the_deadline_really_leaves() -> None:
    """Not a fixed reserve: what is left once the LLM has answered."""
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    run(llm, sandbox, deadline=time.monotonic() + 60)

    granted = sandbox.remaining_task_seconds[0]
    assert granted is not None and 59.0 < granted <= 60.0


def test_sandbox_gets_no_budget_without_a_deadline() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    run(llm, sandbox)

    assert sandbox.remaining_task_seconds == [None]


def test_deadline_floor_is_the_sum_of_the_two_floors() -> None:
    """7 s left is below the floor of 5 s of LLM plus 3 s of sandbox."""
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([])

    output = run(llm, sandbox, deadline=time.monotonic() + 7)

    assert llm.task_timeouts == []
    assert output.iterations == output.total_requests == 0
    assert output.error is not None
    assert output.error.startswith(f"[{TaskDeadlineExceededError.__name__}]")


def test_no_deadline_sends_no_timeout() -> None:
    llm = FakeLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    run(llm, sandbox)

    assert llm.task_timeouts == [None]


class RetriedLLM(FakeLLM):
    """A fake LLM whose calls each took three attempts."""

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        self.current_request_attempts = 3
        return super().generate(messages)


def test_attempts_of_a_step_are_recorded_as_retries() -> None:
    llm = RetriedLLM([CODE])
    sandbox = FakeSandbox([final("done")])

    output = run(llm, sandbox)

    assert output.steps[0].retries == 2
    assert output.total_requests == 3
    assert output.iterations == 1


def test_attempts_of_a_failed_call_are_counted() -> None:
    llm = RetriedLLM([AgentSmithException("boom")])

    output = run(llm, FakeSandbox([]))

    assert output.total_requests == 3
    assert output.iterations == 0


def test_old_exchanges_can_be_kept_without_their_observation() -> None:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "t"},
    ]
    for n in range(1, 5):
        messages += [
            {"role": "assistant", "content": f"thought {n}"},
            {"role": "user", "content": f"Observation:\n{n}\nend"},
        ]
        messages = trim_history(messages, 2, keep_old_exchanges=True)

    removed = (
        "Observation:\n[old output removed, 2 line(s): "
        "call the tool again if you need it]"
    )
    assert [m["content"] for m in messages[2:]] == [
        "thought 1",
        removed,
        "thought 2",
        removed,
        "thought 3",
        "Observation:\n3\nend",
        "thought 4",
        "Observation:\n4\nend",
    ]


def test_reminders_follow_the_observation_but_not_the_answer() -> None:
    class Notes:
        def note(self, step: int, code: str, output: str) -> str:
            return f"[{step} {code.strip()} {output}]"

    llm = FakeLLM(["```python\nprint(1)\n```", "no code", "```python\nx\n```"])
    sandbox = FakeSandbox([ExecutionResult(output="one"), final("done")])
    limits = AgentLimits(max_input_tokens=6000, max_output_tokens=1500)
    loop = AgentLoop(
        limits, llm, sandbox, CodeExtractor(), PromptManager(), Notes()
    )

    steps = loop.run("1", "swebench", "task").steps

    assert steps[0].sandbox_output == "Observation:\none\n[1 print(1) one]"
    assert steps[1].sandbox_output.endswith("\n[2  ]")
    assert steps[2].sandbox_output == ""


@pytest.mark.parametrize("exc", [SystemExit(0), KeyboardInterrupt()])
def test_exit_in_the_generated_code_stops_the_loop(exc: BaseException) -> None:
    """The run ends properly: the solution and its metrics are returned."""
    llm = FakeLLM([CODE, CODE])

    output = run(llm, FakeSandbox([exc]))

    assert output.success is False
    assert type(exc).__name__ in (output.error or "")
    assert output.iterations == 1
    assert output.total_input_tokens == 10
    assert output.steps[0].sandbox_input == "print(1)\n"


def test_shutdown_signal_is_not_taken_for_the_generated_code() -> None:
    """SIGTERM during an execution must still stop the whole agent."""
    sandbox = FakeSandbox([ShutdownRequested(signal.SIGTERM)])

    with pytest.raises(ShutdownRequested):
        run(FakeLLM([CODE]), sandbox)
