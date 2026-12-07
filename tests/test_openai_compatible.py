"""Tests for the timeout of an LLM call, without any network access."""

from typing import Any

import httpx
import pytest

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
