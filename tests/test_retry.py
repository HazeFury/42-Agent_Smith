"""Tests for the retries and the key rotation, with fake clients."""

from typing import Any

import pytest

from src.core.exceptions import (
    AgentSmithException,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
)
from src.llm.retry import MAX_ATTEMPTS, RetryingClient
from src.models.models_private import LLMResponse

OK = LLMResponse(
    text="ok", input_tokens=1, output_tokens=1, request_time_ms=1.0
)
MESSAGES = [{"role": "user", "content": "hi"}]


class FakeClient:
    """Raise or return the scripted replies in order."""

    def __init__(self, *replies: LLMResponse | Exception) -> None:
        self.replies = list(replies)
        self.calls = 0

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        self.calls += 1
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the waits instead of sleeping."""
    waits: list[float] = []
    monkeypatch.setattr("time.sleep", waits.append)
    return waits


def test_temporary_error_waits_longer_each_time(
    sleeps: list[float],
) -> None:
    down = LLMTemporaryBreakdownError("503")
    client = FakeClient(down, down, OK)

    assert RetryingClient([client]).generate(MESSAGES) == OK
    assert sleeps == [1, 2]


def test_quota_error_does_not_inflate_the_breakdown_wait(
    sleeps: list[float],
) -> None:
    """A rotation costs no wait, so the next breakdown starts back at 1 s."""
    first = FakeClient(LLMQuotaExhaustedError("429"))
    second = FakeClient(LLMTemporaryBreakdownError("503"), OK)

    assert RetryingClient([first, second]).generate(MESSAGES) == OK
    assert (first.calls, second.calls) == (1, 2)
    # The breakdown is the first one, even though it is the second attempt.
    assert sleeps == [1]


def test_breakdown_does_not_inflate_the_quota_wait(
    sleeps: list[float],
) -> None:
    """Each kind of error backs off on its own count."""
    client = FakeClient(
        LLMTemporaryBreakdownError("503"), LLMQuotaExhaustedError("429"), OK
    )

    assert RetryingClient([client]).generate(MESSAGES) == OK
    assert sleeps == [1, 1]


def test_quota_error_switches_key_without_waiting(
    sleeps: list[float],
) -> None:
    first = FakeClient(LLMQuotaExhaustedError("429"))
    second = FakeClient(OK, OK)
    retrying = RetryingClient([first, second])

    retrying.generate(MESSAGES)
    retrying.generate(MESSAGES)

    # The next call starts with the key that worked.
    assert (first.calls, second.calls) == (1, 2)
    assert sleeps == []


def test_rotation_goes_back_to_the_first_key(sleeps: list[float]) -> None:
    quota = LLMQuotaExhaustedError("429")
    first = FakeClient(quota, OK)
    second = FakeClient(quota)

    assert RetryingClient([first, second]).generate(MESSAGES) == OK
    assert (first.calls, second.calls) == (2, 1)


def test_single_key_waits_on_quota_error(sleeps: list[float]) -> None:
    client = FakeClient(LLMQuotaExhaustedError("429"), OK)

    RetryingClient([client]).generate(MESSAGES)

    assert sleeps == [1]


def test_last_error_is_raised_after_all_attempts(
    sleeps: list[float],
) -> None:
    errors = [LLMTemporaryBreakdownError(str(n)) for n in range(MAX_ATTEMPTS)]
    client = FakeClient(*errors)

    with pytest.raises(LLMTemporaryBreakdownError) as info:
        RetryingClient([client]).generate(MESSAGES)

    assert info.value is errors[-1]
    assert client.calls == MAX_ATTEMPTS


def test_other_errors_are_not_retried(sleeps: list[float]) -> None:
    client = FakeClient(AgentSmithException("401"))

    with pytest.raises(AgentSmithException):
        RetryingClient([client]).generate(MESSAGES)

    assert client.calls == 1


class Clock:
    """A fake time that only advances when someone sleeps."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 0.0
        self.waits: list[float] = []
        monkeypatch.setattr("time.monotonic", lambda: self.now)
        monkeypatch.setattr("time.sleep", self.sleep)

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


def test_each_attempt_receives_the_remaining_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Clock(monkeypatch)
    timeouts: list[float | None] = []

    class Recorder(FakeClient):
        def generate(
            self,
            messages: list[dict[str, Any]],
            stop_sequences: list[str] | None = None,
            max_tokens: int | None = None,
            task_timeout: float | None = None,
        ) -> LLMResponse:
            timeouts.append(task_timeout)
            return super().generate(messages)

    down = LLMTemporaryBreakdownError("503")
    RetryingClient([Recorder(down, down, OK)]).generate(
        MESSAGES, task_timeout=10
    )

    assert timeouts == [10, 9, 7]


def test_gives_up_when_the_wait_exceeds_the_remaining_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock(monkeypatch)
    down = LLMTemporaryBreakdownError("503")
    client = FakeClient(down, down, down)

    with pytest.raises(LLMTemporaryBreakdownError):
        RetryingClient([client]).generate(MESSAGES, task_timeout=3)

    # After 1 s, the next wait of 2 s would use up the 2 s left.
    assert clock.waits == [1]
    assert client.calls == 2


def test_every_key_is_tried_twice_before_giving_up(
    sleeps: list[float],
) -> None:
    quota = LLMQuotaExhaustedError("429")
    clients = [FakeClient(quota, quota) for _ in range(5)]

    with pytest.raises(LLMQuotaExhaustedError):
        RetryingClient(clients).generate(MESSAGES)

    assert [client.calls for client in clients] == [2] * 5
    # One wait between the two rounds, none after the last attempt.
    assert sleeps == [1]


def fresh_ok() -> LLMResponse:
    """Return a copy of OK, because the retries are written on it."""
    return OK.model_copy()


def test_response_reports_the_retries(sleeps: list[float]) -> None:
    down = LLMTemporaryBreakdownError("503")
    client = FakeClient(down, down, fresh_ok())

    assert RetryingClient([client]).generate(MESSAGES).retries == 2


def test_first_attempt_success_has_no_retry() -> None:
    client = FakeClient(fresh_ok())

    assert RetryingClient([client]).generate(MESSAGES).retries == 0


def test_final_error_reports_the_retries(sleeps: list[float]) -> None:
    errors = [LLMTemporaryBreakdownError("503")] * MAX_ATTEMPTS

    with pytest.raises(LLMTemporaryBreakdownError) as info:
        RetryingClient([FakeClient(*errors)]).generate(MESSAGES)

    assert info.value.retries == MAX_ATTEMPTS - 1


def test_error_without_retry_reports_earlier_attempts(
    sleeps: list[float],
) -> None:
    down = LLMTemporaryBreakdownError("503")
    client = FakeClient(down, down, AgentSmithException("401"))

    with pytest.raises(AgentSmithException) as info:
        RetryingClient([client]).generate(MESSAGES)

    assert info.value.retries == 2
