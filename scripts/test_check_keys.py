"""Tests for the pre-flight check of the API keys, without network.

Outside ``tests/`` on purpose, like the script it covers: run it with
``uv run pytest scripts -v``.
"""

import httpx

from check_keys import check_keys, mask, probe_key

URL = "https://example.test/v1"


def client_answering(*statuses: int) -> httpx.Client:
    """Return a client answering the given statuses, in order."""
    remaining = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(remaining.pop(0))

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_the_probe_asks_for_the_model_list_with_the_key() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url), request.headers["authorization"]))
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        probe_key(URL, "secret", client)

    # No body, no token spent: the answer depends on the key alone.
    assert seen == [("https://example.test/v1/models", "Bearer secret")]


def test_a_valid_key_is_usable() -> None:
    with client_answering(200) as client:
        assert probe_key(URL, "key", client).usable


def test_a_rate_limited_key_stays_usable() -> None:
    """429 means valid but busy: dropping it would waste a good key."""
    with client_answering(429) as client:
        status = probe_key(URL, "key", client)

    assert status.usable
    assert "rate limited" in status.detail


def test_a_refused_key_is_reported() -> None:
    # 400 here, as Gemini answers, but the rule needs no provider
    # knowledge: anything but 200 and 429 is a refusal.
    with client_answering(400) as client:
        status = probe_key(URL, "key", client)

    assert not status.usable
    assert "400" in status.detail


def test_a_network_failure_does_not_condemn_the_key() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        status = probe_key(URL, "key", client)

    # Proves nothing about the key, so it is kept.
    assert status.usable
    assert "not checked" in status.detail


def test_every_key_is_probed_in_order() -> None:
    with client_answering(200, 400, 200) as client:
        statuses = check_keys(URL, ["a", "b", "c"], client)

    assert [status.usable for status in statuses] == [True, False, True]


def test_the_key_is_never_printed() -> None:
    assert mask("abcdefghij") == "...ghij"
    assert mask("ab") == "..."
