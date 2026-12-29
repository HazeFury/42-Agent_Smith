"""The LLM providers, in fallback order, and the clients they get.

The order of ``PROVIDERS_AND_MODELS`` is the order the rotation
walks: every key of the first provider, then every key of the next
one. So a provider that
saturates or breaks down hands over to the following one before the
first second of backoff, and ``RetryingClient`` needs to know nothing
about any of this — it only ever sees a list of clients.

A provider joins the rotation as soon as its keys are configured, its
model coming from its default below; a provider without keys is
skipped, not an error. Keys alone have to be enough, because the
grading environment provides a ``.env`` holding keys and nothing else,
and runs the agent with no command line option to make up for it.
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
#  décorateur qui écrit le __init__, le __repr__ et le __eq__ d'une classe
# qui ne fait que porter des données.
# frozen=True veut dire immuable : une fois créé, provider.url = ...
# lève une exception.
class ProviderAndModel:
    """One OpenAI-compatible base URL and the model to ask it for.

    The model is the one to fall back on: ``--model-name`` wins over
    it, and ``build_clients`` is where the two are arbitrated, so this
    field is not always the model a run ends up calling.

    """

    url: str
    model_default: str = ""


# Fallback order. Every provider carries a default model, free tier and
# measured, so that a single key dropped in the environment is enough to
# run: nothing else names a model when the agent is run by the grading
# scripts. The cost is that a free-tier catalogue changes under us and a
# stale identifier answers 404. Survivable, but only because the
# rotation treats that 404 as it treats a refused key: it drops the
# clients of this provider and carries on with the next one. Check them
# with scripts/check_keys.py before an evaluation, and use --model-name
# to run against any other model.
#
# MBPP grants 120 s per task and cuts a call after 30 s, so a fallback has
# to be fast. Measured on 2026-12-29 on 4 tasks, each provider alone: Groq
# solved 4 of them, at about 1 s per answer; NVIDIA finished 1 within
# 100 s, its other calls all being cut at 30 s. Placed second, its two
# keys could burn 60 s before Groq was tried.
#
# Gemini 3.1 replaced 3.5 the same day. On 74 tasks, 3.5 broke a token
# limit 5 times, 3 of them by writing up to 813 tokens more than the
# max_tokens it was given. 3.1 never did on 26 tasks, and solved 3 of the
# 8 regression tasks (twice) where 3.5 solved 2.
PROVIDERS_AND_MODELS_MBPP = [
    ProviderAndModel(PROVIDER_URL_DEFAULT, "gemini-3.1-flash-lite"),
    ProviderAndModel(
        "https://api.groq.com/openai/v1", "qwen/qwen3.8-27b"
    ),
    ProviderAndModel(
        "https://integrate.api.nvidia.com/v1",
        "poolside/laguna-xs-2.1",
    ),
    # Last: frequent agent errors in the measured runs.
    ProviderAndModel("https://api.mistral.ai/v1", "codestral-2508"),
]

# The same cascade cannot serve SWE-bench: 300 000 input tokens and
# 900 s per task rule out entries that MBPP is happy with. Groq, for
# one, caps at 8 000 tokens/min, so a single task exceeds what it will
# serve in its whole window.
# Measured on 2026-12-28 on the 6 tasks of the exam pool, two runs each
# (BENCHMARK_REPORT.md):
#   gemini-3.1-flash-lite   12/12 passed,  5.2 iterations on average
#   laguna-xs-2.1           12/12 passed,  6.2
#   gemini-3.5-flash-lite   11/12 passed,  4.8
#   command-a-03-2025       10/12 passed,  5.6 (one run hit a quota)
# Gemini 3.1 comes first for its success rate. Laguna comes second to
# keep the run alive when the whole of Google is down. It is slow (25 s
# per answer), but its longest exam task took 369 s out of 900.
# Cohere comes last: less regular, and 1 000 requests a month at most, but
# a third host, for the day Google and NVIDIA both fail.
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
    """Return the providers to use, in the order they will be tried.

    Naming either a provider or a model pins the run to one provider and
    disables the fallback.

    Args:
        provider_url: The only provider to use. Its entry of the
            cascade is reused when the URL is one of them.
        model_name: A model to pin, served by the primary provider
            unless ``provider_url`` names another one.
        providers_and_models: The cascade to walk. Each benchmark has
            its own, its token and time budgets deciding which entries
            can serve it at all.

    Returns:
        The providers to try, the first one being the primary. A single
        entry when the run is pinned.

    Raises:
        AgentSmithException: If the cascade is empty while nothing is
            pinned, since there is then no provider to fall back on.
    """
    if provider_url is None and model_name is None:
        if not providers_and_models:
            raise AgentSmithException(
                "Empty provider cascade: no provider is configured for "
                "this benchmark, so there is nothing to call. Fill its "
                "list in src.llm.providers, or name one provider with "
                "--provider-url."
            )
        # list(...) sur une liste en fait une copie.
        return list(providers_and_models)
    url = provider_url or providers_and_models[0].url
    known = [
        provider
        for provider in providers_and_models
        if provider.url == url
    ]
    # A cascade may list a provider twice, with two models: the first wins,
    # or a pinned model would get every key twice.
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
    """Build one client per usable API key, in fallback order.

    Args:
        provider_url: The only provider to use; disables the fallback.
        model_name: The only model to use; disables the fallback and wins
        over both the environment variable and the default of the
        provider.
        call_timeout_seconds: Ceiling on one call, given to every
            client. It belongs to the benchmark, not to this module: a
            call that hangs for the whole task budget leaves no time to
            try another key, so the ceiling has to be small enough for
            several attempts to fit in the time the benchmark grants.
        providers_and_models: The cascade to walk, in fallback order.
        temperature: Sampling temperature of every client. None leaves
            the choice to each provider.

    Returns:
        One client per configured key. The keys of a provider stay
        together and the providers keep the order of the cascade.

    Raises:
        AgentSmithException: If no provider is usable, or if a named
            provider is not a known host.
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
