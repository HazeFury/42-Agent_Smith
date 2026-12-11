"""Tests for the retries and the key rotation, with fake clients."""

from typing import Any

import pytest

from src.core.exceptions import (
    AgentSmithException,
    LLMAuthError,
    LLMModelNotFoundError,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
    TaskDeadlineExceededError,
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
        # Like any client without retries: one call per ``generate``.
        self.current_request_attempts = 1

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


class LogSpy:
    """Collect the messages the retries log, instead of printing them."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def warning(self, message: str) -> None:
        self.lines.append(message)

    def error(self, message: str) -> None:
        self.lines.append(message)


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch) -> LogSpy:
    """Replace the logger of the module under test."""
    spy = LogSpy()
    monkeypatch.setattr("src.llm.retry.logger", spy)
    return spy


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


def test_a_mixed_round_counts_as_one_round(
    sleeps: list[float],
) -> None:
    """A pass failing on two different causes is still a single pass."""
    first = FakeClient(LLMQuotaExhaustedError("429"), OK)
    second = FakeClient(LLMTemporaryBreakdownError("503"))

    assert RetryingClient([first, second]).generate(MESSAGES) == OK
    assert (first.calls, second.calls) == (2, 1)
    # The breakdown is the first one, even though it is the second attempt.
    assert sleeps == [1]


def test_breakdown_switches_key_without_waiting(
    sleeps: list[float],
) -> None:
    """A switch may reach another provider, so it comes before the wait."""
    first = FakeClient(LLMTemporaryBreakdownError("503"))
    second = FakeClient(OK)

    assert RetryingClient([first, second]).generate(MESSAGES) == OK
    assert (first.calls, second.calls) == (1, 1)
    assert sleeps == []


def test_breakdown_waits_once_every_key_is_unavailable(
    sleeps: list[float],
) -> None:
    """The wait is the last resort, after a full pass over the keyring."""
    down = LLMTemporaryBreakdownError("503")
    first = FakeClient(down, OK)
    second = FakeClient(down)

    assert RetryingClient([first, second]).generate(MESSAGES) == OK
    # One wait for the completed pass, not one per unavailable key.
    assert sleeps == [1]


def test_breakdown_reports_the_switch(logs: LogSpy) -> None:
    """The log names the key left behind and the one taken up."""
    first = FakeClient(LLMTemporaryBreakdownError("503"))
    second = FakeClient(OK)

    RetryingClient([first, second]).generate(MESSAGES)

    assert logs.lines == ["Key 1/2 is unavailable; next key 2"]


def test_the_backoff_counts_the_rounds_whatever_their_cause(
    sleeps: list[float],
) -> None:
    """One backoff for both causes: a provider that answers neither way
    deserves the longer wait, and splitting the two counts would only
    ever buy the seconds between 2 ** 1 and 2 ** 2."""
    client = FakeClient(
        LLMTemporaryBreakdownError("503"), LLMQuotaExhaustedError("429"), OK
    )

    assert RetryingClient([client]).generate(MESSAGES) == OK
    assert sleeps == [1, 2]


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


def test_single_key_waits_on_quota_error(
    sleeps: list[float], logs: LogSpy
) -> None:
    client = FakeClient(LLMQuotaExhaustedError("429"), OK)

    RetryingClient([client]).generate(MESSAGES)

    assert sleeps == [1]
    # Nothing to switch to: the log says so instead of pointing at
    # the very key that just refused.
    assert "no other key available" in logs.lines[0]


def test_refused_key_is_dropped_for_good(sleeps: list[float]) -> None:
    """A refused key is skipped at once, and never called again."""
    refused = FakeClient(LLMAuthError("401"))
    valid = FakeClient(OK, OK)
    retrying = RetryingClient([refused, valid])

    retrying.generate(MESSAGES)
    retrying.generate(MESSAGES)

    # Called once, not once per call: the key is out for the whole run.
    assert (refused.calls, valid.calls) == (1, 2)
    assert retrying.dead_keys == {0}
    # Switching to another key is free: a refusal never heals.
    assert sleeps == []


def test_all_keys_refused_raises_the_auth_error(sleeps: list[float]) -> None:
    clients = [FakeClient(LLMAuthError(str(n))) for n in range(3)]

    with pytest.raises(LLMAuthError):
        RetryingClient(clients).generate(MESSAGES)

    # No key is tried twice, and no time is wasted waiting.
    assert [client.calls for client in clients] == [1, 1, 1]
    assert sleeps == []


def test_quota_backoff_counts_only_the_live_keys(
    sleeps: list[float],
) -> None:
    """A dead key must not delay the wait of a full quota round."""
    refused = FakeClient(LLMAuthError("401"))
    quota = LLMQuotaExhaustedError("429")
    second = FakeClient(quota, OK)
    third = FakeClient(quota)

    response = RetryingClient([refused, second, third]).generate(MESSAGES)

    assert response.text == "ok"
    # Two live keys, both saturated: one wait, after the second 429 and
    # not after a hypothetical third one.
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


def test_a_rotation_is_logged_with_the_key_number(
    sleeps: list[float], logs: LogSpy
) -> None:
    """The log must show the rotation happening, and no secret."""
    first = FakeClient(LLMQuotaExhaustedError("429"))
    second = FakeClient(OK)

    RetryingClient([first, second]).generate(MESSAGES)

    assert "Key 1/2 is rate limited; next key 2" in logs.lines[0]


def test_a_dropped_key_is_logged(
    sleeps: list[float], logs: LogSpy
) -> None:
    refused = FakeClient(LLMAuthError("401"))
    valid = FakeClient(OK)

    RetryingClient([refused, valid]).generate(MESSAGES)

    assert "Key 1/2" in logs.lines[0]
    assert "dropped for this run" in logs.lines[0]
    assert "1 key(s) left" in logs.lines[0]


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


def test_a_missing_model_falls_back_to_the_next_provider(
    sleeps: list[float],
) -> None:
    """A stale default must cost its own client, not the whole run."""
    stale = FakeClient(LLMModelNotFoundError("HTTP 404"))
    other = FakeClient(OK)

    assert RetryingClient([stale, other]).generate(MESSAGES) == OK
    assert (stale.calls, other.calls) == (1, 1)
    # Nothing to wait for: the model will not appear during the run.
    assert sleeps == []


def test_a_missing_model_is_never_asked_again() -> None:
    """Dropped for the run, like a refused key."""
    stale = FakeClient(LLMModelNotFoundError("HTTP 404"))
    other = FakeClient(OK, OK)
    client = RetryingClient([stale, other])

    client.generate(MESSAGES)
    client.generate(MESSAGES)

    assert stale.calls == 1
    assert client.dead_keys == {0}


def test_every_model_missing_still_fails() -> None:
    """With no client left, the last error is raised as it stands."""
    first = FakeClient(LLMModelNotFoundError("404 one"))
    second = FakeClient(LLMModelNotFoundError("404 two"))

    with pytest.raises(LLMModelNotFoundError):
        RetryingClient([first, second]).generate(MESSAGES)

    assert (first.calls, second.calls) == (1, 1)


def test_a_bad_request_is_not_a_fallback(sleeps: list[float]) -> None:
    """A malformed call would fail the same way on every client."""
    first = FakeClient(AgentSmithException("HTTP 400"))
    second = FakeClient(OK)

    with pytest.raises(AgentSmithException):
        RetryingClient([first, second]).generate(MESSAGES)

    assert second.calls == 0


def test_a_successful_call_reports_the_attempts(sleeps: list[float]) -> None:
    down = LLMTemporaryBreakdownError("503")
    retrying = RetryingClient([FakeClient(down, down, OK)])

    retrying.generate(MESSAGES)

    assert retrying.current_request_attempts == 3


def test_first_attempt_success_reports_one_attempt() -> None:
    retrying = RetryingClient([FakeClient(OK)])

    retrying.generate(MESSAGES)

    assert retrying.current_request_attempts == 1


def test_final_error_reports_the_attempts(sleeps: list[float]) -> None:
    errors = [LLMTemporaryBreakdownError("503")] * MAX_ATTEMPTS
    retrying = RetryingClient([FakeClient(*errors)])

    with pytest.raises(LLMTemporaryBreakdownError):
        retrying.generate(MESSAGES)

    assert retrying.current_request_attempts == MAX_ATTEMPTS


def test_error_without_retry_reports_earlier_attempts(
    sleeps: list[float],
) -> None:
    down = LLMTemporaryBreakdownError("503")
    client = FakeClient(down, down, AgentSmithException("401"))
    retrying = RetryingClient([client])

    with pytest.raises(AgentSmithException):
        retrying.generate(MESSAGES)

    assert retrying.current_request_attempts == 3


def test_a_new_call_restarts_the_count(sleeps: list[float]) -> None:
    """The count describes the last call, not the whole run."""
    down = LLMTemporaryBreakdownError("503")
    retrying = RetryingClient([FakeClient(down, down, OK, OK)])

    retrying.generate(MESSAGES)
    retrying.generate(MESSAGES)

    assert retrying.current_request_attempts == 1


def test_an_exhausted_deadline_calls_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No time left means no call: the error names the deadline, and
    not a provider that was never asked."""
    Clock(monkeypatch)
    client = FakeClient(OK)

    retrying = RetryingClient([client])

    with pytest.raises(TaskDeadlineExceededError):
        retrying.generate(MESSAGES, task_timeout=0)

    assert client.calls == 0
    assert retrying.current_request_attempts == 0


def test_a_spent_deadline_stops_before_the_next_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The time is checked before every attempt, so a slow failure ends
    the call instead of starting one more that cannot finish."""
    clock = Clock(monkeypatch)
    down = LLMTemporaryBreakdownError("503")

    class SlowClient(FakeClient):
        """Burn the whole budget, then fail."""

        def generate(
            self,
            messages: list[dict[str, Any]],
            stop_sequences: list[str] | None = None,
            max_tokens: int | None = None,
            task_timeout: float | None = None,
        ) -> LLMResponse:
            self.calls += 1
            clock.now += 5
            raise down

    slow = SlowClient()
    second = FakeClient(OK)

    with pytest.raises(LLMTemporaryBreakdownError) as info:
        RetryingClient([slow, second]).generate(MESSAGES, task_timeout=3)

    # The provider error is kept: it is the real cause of the failure.
    assert info.value is down
    assert (slow.calls, second.calls) == (1, 0)
