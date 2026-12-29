"""Tests for the LLM client, without any network access."""

import json
from typing import Any, Callable

import httpx
import pytest

from src.core.exceptions import (
    AgentSmithException,
    LLMAuthError,
    LLMModelNotFoundError,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
)
from src.llm.openai_compatible import OpenAICompatibleClient
from src.llm.retry import RetryingClient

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


@pytest.mark.parametrize(
    "temperature, expected",
    [(None, None), (0.0, 0.0), (0.7, 0.7)],
)
def test_temperature_is_sent_only_when_given(
    temperature: float | None, expected: float | None
) -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=REPLY)

    client = OpenAICompatibleClient(
        "model", "https://example.test", "key", temperature=temperature
    )
    client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    client.generate([{"role": "user", "content": "hi"}])
    client.close()

    assert sent[0].get("temperature") == expected
    assert ("temperature" in sent[0]) is (temperature is not None)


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
        # Not server errors, but still the problem of one provider:
        # another one may have credit, or accept a bigger request.
        (402, LLMTemporaryBreakdownError),
        (408, LLMTemporaryBreakdownError),
        (413, LLMTemporaryBreakdownError),
        (422, LLMTemporaryBreakdownError),
        (529, LLMTemporaryBreakdownError),
        (429, LLMQuotaExhaustedError),
        (401, LLMAuthError),
        (403, LLMAuthError),
        # A bad request would fail the same way on every client:
        # still not retried, and no key is dropped.
        (400, AgentSmithException),
        # A missing model, on the other hand, concerns this client
        # alone: dropped like a refused key, the rotation goes on.
        (404, LLMModelNotFoundError),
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
    "text", ["Please pass a valid API key", "API key not valid."]
)
def test_a_400_about_the_key_is_a_refused_key(text: str) -> None:
    """Gemini's way to refuse a key: the next provider must be tried."""
    with pytest.raises(LLMAuthError):
        generate_with(lambda request: httpx.Response(400, text=text))


def test_404_names_the_provider_the_model_was_asked_of() -> None:
    """The provider's own 404 never says which host refused it."""
    with pytest.raises(AgentSmithException) as info:
        generate_with(
            lambda request: httpx.Response(404, text="models/x not found")
        )

    message = str(info.value)
    assert "'model' is not served by https://example.test" in message
    # The two ways out, and the provider's own text kept for the logs.
    assert "--provider-url" in message
    assert "src.llm.providers" in message
    assert "models/x not found" in message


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


@pytest.mark.parametrize(
    "body",
    [
        "<html>Bad gateway</html>",
        "[]",
        '{"error": {"message": "overloaded"}}',
        '{"choices": []}',
        '{"choices": null}',
        '{"choices": [{"message": null}]}',
    ],
)
def test_an_unreadable_200_is_temporary(body: str) -> None:
    """Some providers report a failure in the body of a 200."""
    with pytest.raises(LLMTemporaryBreakdownError):
        generate_with(lambda request: httpx.Response(200, text=body))


def client_answering(
    response: httpx.Response, calls: list[str], name: str
) -> OpenAICompatibleClient:
    """A real client whose provider always gives the same response."""
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(name)
        return response

    client = OpenAICompatibleClient(name, "https://example.test", "key")
    client.close()
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    return client


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(402, text="no credit"),
        httpx.Response(529, text="overloaded"),
        httpx.Response(200, text="not json"),
    ],
)
def test_the_next_provider_answers_when_one_fails(
    failure: httpx.Response,
) -> None:
    """The client and the rotation together: the task must go on."""
    calls: list[str] = []
    client = RetryingClient([
        client_answering(failure, calls, "sick"),
        client_answering(httpx.Response(200, json=REPLY), calls, "healthy"),
    ])

    response = client.generate([{"role": "user", "content": "hi"}])

    assert response.text == "ok"
    assert calls == ["sick", "healthy"]


def test_a_malformed_request_is_not_sent_to_the_next_provider() -> None:
    calls: list[str] = []
    client = RetryingClient([
        client_answering(httpx.Response(400, text="bad"), calls, "first"),
        client_answering(httpx.Response(200, json=REPLY), calls, "second"),
    ])

    with pytest.raises(AgentSmithException):
        client.generate([{"role": "user", "content": "hi"}])

    assert calls == ["first"]
