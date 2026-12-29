"""Tests for the provider table and the construction of the clients."""

import pytest

from src.core.exceptions import AgentSmithException
from src.llm.openai_compatible import OpenAICompatibleClient
from src.llm.providers import (
    PROVIDERS_AND_MODELS_SWEBENCH,
    ProviderAndModel,
    build_clients,
    chosen_providers,
)

GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai"
OPENROUTER = "https://openrouter.ai/api/v1"
GROQ = "https://api.groq.com/openai/v1"
NVIDIA = "https://integrate.api.nvidia.com/v1"
MISTRAL = "https://api.mistral.ai/v1"
COHERE = "https://api.cohere.ai/v1"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start from an environment without any provider configured."""
    prefixes = (
        "GEMINI", "OPENROUTER", "NVIDIA", "GROQ", "MISTRAL", "COHERE")
    for prefix in prefixes:
        for suffix in ("_API_KEYS", "_API_KEY"):
            monkeypatch.delenv(prefix + suffix, raising=False)


def built() -> list[OpenAICompatibleClient]:
    """Build the clients of the current environment, then close them."""
    clients = build_clients()
    for client in clients:
        client.close()
    return clients


def test_one_client_per_key_of_the_only_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "a,b")

    clients = built()

    assert [client.base_url for client in clients] == [GEMINI, GEMINI]
    assert [client.api_key for client in clients] == ["a", "b"]
    assert clients[0].model_name == "gemini-3.1-flash-lite"


def test_the_fallback_provider_comes_after_every_primary_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The order of the list is the order the rotation walks."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a,b")
    monkeypatch.setenv("MISTRAL_API_KEYS", "e")
    monkeypatch.setenv("GROQ_API_KEYS", "d")
    monkeypatch.setenv("NVIDIA_API_KEYS", "c")

    clients = built()

    assert [client.base_url for client in clients] == [
        GEMINI,
        GEMINI,
        GROQ,
        NVIDIA,
        MISTRAL,
    ]
    assert clients[2].model_name == "qwen/qwen3.8-27b"


def test_a_provider_without_a_model_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Better unused than failing when it is needed."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a")
    monkeypatch.setenv("MISTRAL_API_KEYS", "c")
    cascade = [
        ProviderAndModel(GEMINI, "some-model"),
        ProviderAndModel(MISTRAL),
    ]

    clients = build_clients(providers_and_models=cascade)

    assert [client.base_url for client in clients] == [GEMINI]


def test_keys_alone_are_enough_for_every_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the grading environment gives: keys, and no model anywhere.

    A provider silent for want of a model would take its quota out of
    the rotation on the day the quotas are under load.
    """
    monkeypatch.setenv("NVIDIA_API_KEY", "c")
    monkeypatch.setenv("GROQ_API_KEY", "d")
    monkeypatch.setenv("MISTRAL_API_KEY", "e")

    clients = built()

    assert [client.base_url for client in clients] == [GROQ, NVIDIA, MISTRAL]
    assert all(client.model_name for client in clients)


def test_a_provider_without_a_key_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "a")

    clients = built()

    assert [client.base_url for client in clients] == [GEMINI]


class LogSpy:
    """Collect what build_clients logs, instead of printing it."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, message: str) -> None:
        self.lines.append(message)

    def warning(self, message: str) -> None:
        self.lines.append(message)

    def error(self, message: str) -> None:
        self.lines.append(message)


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch) -> LogSpy:
    """Replace the logger of the module under test."""
    spy = LogSpy()
    monkeypatch.setattr("src.llm.providers.logger", spy)
    return spy


def test_no_provider_at_all_is_an_error() -> None:
    """One message for every way of being unusable, keys or model."""
    with pytest.raises(AgentSmithException) as info:
        build_clients()

    message = str(info.value)
    assert "No usable provider" in message
    assert ".env.example" in message


def test_naming_a_provider_disables_the_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "a")
    monkeypatch.setenv("OPENROUTER_API_KEYS", "c")

    clients = build_clients(provider_url=OPENROUTER, model_name="pinned")
    for client in clients:
        client.close()

    assert [client.base_url for client in clients] == [OPENROUTER]


def test_naming_a_model_also_disables_the_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Measuring one model must not be served by another one."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a")
    monkeypatch.setenv("OPENROUTER_API_KEYS", "c")

    clients = build_clients(model_name="pinned")
    for client in clients:
        client.close()

    assert [client.base_url for client in clients] == [GEMINI]
    assert clients[0].model_name == "pinned"


def test_the_command_line_wins_over_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The table says what to use; --model-name says it better."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a")

    clients = build_clients(model_name="from-cli")
    for client in clients:
        client.close()

    assert clients[0].model_name == "from-cli"


def test_the_environment_cannot_name_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One place only holds a model, so GEMINI_MODEL means nothing.

    Guards the removal of that override: a variable read again by
    accident would silently win over the measured default.
    """
    monkeypatch.setenv("GEMINI_API_KEYS", "a")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-other")

    clients = built()

    assert clients[0].model_name == "gemini-3.1-flash-lite"


def test_a_provider_outside_the_table_works_with_a_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Any host of PROVIDER_PREFIXES can be used, listed or not."""
    monkeypatch.setenv("COHERE_API_KEYS", "x,y")

    clients = build_clients(
        provider_url=COHERE, model_name="command-r"
    )
    for client in clients:
        client.close()

    assert [client.base_url for client in clients] == [COHERE, COHERE]
    assert clients[0].model_name == "command-r"


def test_keys_without_a_model_say_how_to_name_one(
    monkeypatch: pytest.MonkeyPatch, logs: LogSpy
) -> None:
    """The warning must not ask for keys that are already configured."""
    monkeypatch.setenv("COHERE_API_KEYS", "x")

    with pytest.raises(AgentSmithException):
        build_clients(provider_url=COHERE)

    skipped = [line for line in logs.lines if "no model" in line]
    assert len(skipped) == 1
    assert "1 key(s) but no model" in skipped[0]
    assert "--model-name" in skipped[0]
    assert "COHERE_API_KEYS" not in skipped[0]


def test_an_unknown_provider_is_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEYS", "a")

    with pytest.raises(AgentSmithException) as info:
        build_clients(provider_url="https://example.test/v1")

    assert "Unknown provider host" in str(info.value)


def test_naming_a_known_provider_keeps_its_model() -> None:
    """The table entry is reused, not rebuilt without its model."""
    assert chosen_providers(GEMINI)[0].model_default == (
        "gemini-3.1-flash-lite"
    )


def test_call_timeout_reaches_every_client(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The benchmark decides the ceiling; no client keeps the default."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a,b")
    clients = build_clients(call_timeout_seconds=30.0)

    assert [client.call_timeout_seconds for client in clients] == [30.0, 30.0]


def test_empty_cascade_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A benchmark whose list is unfilled must say so, not run blind."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a")

    with pytest.raises(AgentSmithException, match="Empty provider cascade"):
        build_clients(providers_and_models=[])


def test_empty_cascade_still_takes_a_pinned_provider(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """--provider-url names a provider the cascade does not have to hold."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a")

    clients = build_clients(
        provider_url=GEMINI,
        model_name="pinned",
        providers_and_models=[],
    )

    assert [client.model_name for client in clients] == ["pinned"]


def test_cascade_is_walked_in_its_own_order(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The caller's order wins; nothing re-sorts it."""
    monkeypatch.setenv("GROQ_API_KEYS", "a")
    monkeypatch.setenv("GEMINI_API_KEYS", "b")
    cascade = [
        ProviderAndModel(GROQ, "first"),
        ProviderAndModel(GEMINI, "second"),
    ]

    clients = build_clients(providers_and_models=cascade)

    assert [client.base_url for client in clients] == [GROQ, GEMINI]


def test_temperature_reaches_every_client(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The benchmark decides the temperature; the default leaves it out."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a,b")

    with_zero = build_clients(temperature=0.0)
    without = build_clients()

    assert [client.temperature for client in with_zero] == [0.0, 0.0]
    assert [client.temperature for client in without] == [None, None]


def test_pinned_model_gets_each_key_once(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The SWE-bench cascade lists Gemini twice, with two models."""
    monkeypatch.setenv("GEMINI_API_KEYS", "a,b")

    clients = build_clients(
        provider_url=GEMINI,
        model_name="pinned",
        providers_and_models=PROVIDERS_AND_MODELS_SWEBENCH,
    )

    assert len(clients) == 2


def test_the_swebench_cascade_survives_an_outage_of_its_first_provider(
) -> None:
    hosts = [provider.url for provider in PROVIDERS_AND_MODELS_SWEBENCH]

    assert hosts[1] != hosts[0]


def test_the_swebench_cascade_still_works_with_cohere_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last resort, when Google and NVIDIA are both unusable."""
    monkeypatch.setenv("COHERE_API_KEYS", "a")

    clients = build_clients(
        providers_and_models=PROVIDERS_AND_MODELS_SWEBENCH)

    assert [(client.base_url, client.model_name) for client in clients] == [
        ("https://api.cohere.ai/compatibility/v1", "command-a-03-2025")
    ]
