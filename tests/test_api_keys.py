import pytest

from src.core.exceptions import AgentSmithException
from src.llm.api_keys import load_api_keys

URL = "https://api.groq.com/openai/v1"


def test_several_keys_are_split(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEYS", ' "a", b ,')

    assert load_api_keys(URL) == ["a", "b"]


def test_singular_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "a")

    assert load_api_keys(URL) == ["a"]


def test_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    with pytest.raises(AgentSmithException, match="GROQ_API_KEYS"):
        load_api_keys(URL)


def test_unknown_provider() -> None:
    with pytest.raises(AgentSmithException, match="example.com"):
        load_api_keys("https://example.com/v1")
