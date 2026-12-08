"""Tests for the LLM client, without any network access."""

from typing import Any, Callable

import httpx
import pytest

from src.core.exceptions import (
    AgentSmithException,
    LLMAuthError,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
)
from src.llm.openai_compatible import OpenAICompatibleClient

REPLY = {"choices": [{"message": {"content": "ok"}}]}


@pytest.mark.parametrize(
    "task_timeout, expected",
    [(None, 60.0), (105.0, 60.0), (10.0, 10.0)],
)
def test_call_waits_for_the_shortest_delay(
    task_timeout: float | None, expected: float
) -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json=REPLY)

    client = OpenAICompatibleClient("model", "https://example.test", "key")
    client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(handler))

    client.generate(
        [{"role": "user", "content": "hi"}], task_timeout=task_timeout
    )
    client.close()

    assert seen[0] == dict.fromkeys(
        ("connect", "read", "write", "pool"), expected
    )


def generate_with(
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    client = OpenAICompatibleClient("model", "https://example.test", "key")
    client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        client.generate([{"role": "user", "content": "hi"}])
    finally:
        client.close()


@pytest.mark.parametrize(
    "status, expected",
    [
        (500, LLMTemporaryBreakdownError),
        (502, LLMTemporaryBreakdownError),
        (503, LLMTemporaryBreakdownError),
        (504, LLMTemporaryBreakdownError),
        (429, LLMQuotaExhaustedError),
        (401, LLMAuthError),
        (403, LLMAuthError),
        # A bad request or a wrong URL is not a key problem: still not
        # retried, and no key is dropped.
        (400, AgentSmithException),
        (404, AgentSmithException),
    ],
)
def test_http_status_selects_the_exception(
    status: int, expected: type[AgentSmithException]
) -> None:
    with pytest.raises(AgentSmithException) as info:
        generate_with(lambda request: httpx.Response(status, text="no"))

    # The exact class: a subclass would change the retry decision.
    assert type(info.value) is expected


@pytest.mark.parametrize(
    "failure", [httpx.ReadTimeout, httpx.ConnectError]
)
def test_network_failure_is_temporary(
    failure: type[httpx.RequestError],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise failure("boom", request=request)

    with pytest.raises(LLMTemporaryBreakdownError):
        generate_with(handler)
