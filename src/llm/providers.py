"""The LLM providers, and the clients built from them.

Each benchmark has its own list of providers, in the order to try them. When a
provider fails, the next one is used. A provider without an API key is skipped.
"""

from dataclasses import dataclass
from typing import Sequence

from src.core.exceptions import AgentSmithException
from src.core.logger import get_logger
from src.llm.api_keys import (
    PROVIDER_URL_DEFAULT,
    env_names,
    find_api_keys,
)
from src.llm.openai_compatible import (
    DEFAULT_CALL_TIMEOUT_SECONDS,
    OpenAICompatibleClient,
)

logger = get_logger(__name__)


@dataclass(frozen=True)
class ProviderAndModel:
    """A provider and the model to use on it.

    The ``--model-name`` option replaces this model.
    """

    url: str
    model_default: str = ""


# Tried in this order. A task only has 120 s, so fast providers come first.
# Measured on 2026-12-29: Groq answers in about 1 s and solved 4 tasks out of
# 4, NVIDIA solved 1. Gemini 3.1 replaced 3.5, which wrote up to 813 tokens
# more than max_tokens.
# Free models can change: run scripts/check_keys.py before an evaluation.
PROVIDERS_AND_MODELS_MBPP = [
    ProviderAndModel(PROVIDER_URL_DEFAULT, "gemini-3.1-flash-lite"),
    ProviderAndModel(
        "https://api.groq.com/openai/v1", "qwen/qwen3.8-27b"
    ),
    ProviderAndModel(
        "https://integrate.api.nvidia.com/v1",
        "poolside/laguna-xs-2.1",
    ),
    # Last, because its answers often caused errors in our tests.
    ProviderAndModel("https://api.mistral.ai/v1", "codestral-2508"),
]

# Sorted by success rate on the 6 exam tasks (see BENCHMARK_REPORT.md). Groq is
# not here: its limit of 8,000 tokens per minute is too low for these long
# tasks.
PROVIDERS_AND_MODELS_SWEBENCH = [
    ProviderAndModel(PROVIDER_URL_DEFAULT, "gemini-3.1-flash-lite"),
    ProviderAndModel(
        "https://integrate.api.nvidia.com/v1",
        "poolside/laguna-xs-2.1",
    ),
    ProviderAndModel(PROVIDER_URL_DEFAULT, "gemini-3.5-flash-lite"),
    ProviderAndModel(
        "https://api.cohere.ai/compatibility/v1", "command-a-03-2025"
    ),
]


def chosen_providers(
    provider_url: str | None = None,
    model_name: str | None = None,
    providers_and_models: Sequence[ProviderAndModel] = (
        PROVIDERS_AND_MODELS_MBPP
    ),
) -> list[ProviderAndModel]:
    """Return the providers to use, in the order to try them.

    With a provider or a model in argument, only one provider is used and there
    is no fallback.

    Args:
        provider_url: The only provider to use.
        model_name: The only model to use. Without ``provider_url``, it is
            asked to the first provider.
        providers_and_models: List of providers of the benchmark.

    Returns:
        The providers to try, or a single one if it was chosen.

    Raises:
        AgentSmithException: If there is no provider at all.
    """
    if provider_url is None and model_name is None:
        if not providers_and_models:
            raise AgentSmithException(
                "Empty provider cascade: no provider is configured for "
                "this benchmark, so there is nothing to call. Fill its "
                "list in src.llm.providers, or name one provider with "
                "--provider-url."
            )
        return list(providers_and_models)
    url = provider_url or providers_and_models[0].url
    known = [
        provider
        for provider in providers_and_models
        if provider.url == url
    ]
    # A provider can be in the list twice, with two models. Keep only the first
    # one, or each key would be used twice.
    return known[:1] or [ProviderAndModel(url)]


def build_clients(
    provider_url: str | None = None,
    model_name: str | None = None,
    call_timeout_seconds: float = DEFAULT_CALL_TIMEOUT_SECONDS,
    providers_and_models: Sequence[ProviderAndModel] = (
        PROVIDERS_AND_MODELS_MBPP
    ),
    temperature: float | None = None,
) -> list[OpenAICompatibleClient]:
    """Build one client per API key, in the order to try them.

    Args:
        provider_url: The only provider to use, without fallback.
        model_name: The only model to use, without fallback.
        call_timeout_seconds: Maximum duration of one call. It must be short
            enough to leave time for other attempts.
        providers_and_models: List of providers of the benchmark.
        temperature: Sampling temperature. None lets each provider choose.

    Returns:
        The clients. Those of the same provider follow each other.

    Raises:
        AgentSmithException: If no provider can be used.
    """
    providers = chosen_providers(
        provider_url, model_name, providers_and_models
    )
    if len(providers) == 1:
        logger.info(
            f"No fallback possible: {providers[0].url} is the only "
            f"provider (pinned or alone)"
        )
    clients: list[OpenAICompatibleClient] = []

    for provider in providers:
        keys = find_api_keys(provider.url)
        if not keys:
            plural, singular = env_names(provider.url)
            logger.info(
                f"No key for {provider.url}: set {plural} or "
                f"{singular} in the environment or in a .env file. "
                f"Provider skipped."
            )
            continue
        model = model_name or provider.model_default
        if not model:
            logger.warning(
                f"{provider.url} has {len(keys)} key(s) but no model: "
                f"pass --model-name, or give it a default in "
                f"PROVIDERS_AND_MODELS. Provider skipped."
            )
            continue
        logger.info(
            f"{len(keys)} key(s) for {provider.url} ({model})"
        )
        clients += [
            OpenAICompatibleClient(
                model_name=model,
                base_url=provider.url,
                api_key=key,
                call_timeout_seconds=call_timeout_seconds,
                temperature=temperature,
            )
            for key in keys
        ]

    if not clients:
        raise AgentSmithException(
            "No usable provider: every one of them lacks its keys or "
            "its model, each said so above. See .env.example for the "
            "variables to set in the environment or in a .env file."
        )
    return clients
