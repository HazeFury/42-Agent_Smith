"""Tests for the search of the API keys in the environment."""

import pytest

from src.core.exceptions import AgentSmithException
from src.llm.api_keys import find_api_keys

URL = "https://api.groq.com/openai/v1"


def test_several_keys_are_split(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEYS", ' "a", b ,')

    assert find_api_keys(URL) == ["a", "b"]


def test_singular_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "a")

    assert find_api_keys(URL) == ["a"]


def test_missing_key_is_not_an_error(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """An unconfigured provider is skipped by the rotation, not fatal."""
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    assert find_api_keys(URL) == []


def test_unknown_provider() -> None:
    with pytest.raises(AgentSmithException, match="example.com"):
        find_api_keys("https://example.com/v1")
