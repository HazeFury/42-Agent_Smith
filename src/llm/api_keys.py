"""Selection of the API keys matching a provider URL."""

import os
from urllib.parse import urlparse

from src.core.exceptions import AgentSmithException

PROVIDER_URL_DEFAULT = (
    "https://generativelanguage.googleapis.com/v1beta/openai"
)

# Provider host -> prefix of its environment variable.
PROVIDER_PREFIXES = {
    "generativelanguage.googleapis.com": "GEMINI",
    "api.groq.com": "GROQ",
    "api.cohere.ai": "COHERE",
    "openrouter.ai": "OPENROUTER",
    "integrate.api.nvidia.com": "NVIDIA",
    "api.mistral.ai": "MISTRAL",
    "api.cloudflare.com": "CLOUDFLARE",
}


def provider_prefix(provider_url: str) -> str:
    """Return the environment prefix of a provider, e.g. ``GEMINI``.

    Args:
        provider_url: Base URL of an OpenAI-compatible API.

    Returns:
        The prefix every variable of this provider starts with.

    Raises:
        AgentSmithException: If the host is not a known provider.
    """
    host = urlparse(provider_url).hostname or ""
    prefix = PROVIDER_PREFIXES.get(host)
    if prefix is None:
        raise AgentSmithException(f"Unknown provider host: {host!r}")
    return prefix


def env_names(provider_url: str) -> tuple[str, str]:
    """Return the plural and singular key variables of this provider.

    Args:
        provider_url: Base URL of an OpenAI-compatible API.

    Returns:
        The two names to look up, e.g. ``GEMINI_API_KEYS`` and
        ``GEMINI_API_KEY``.

    Raises:
        AgentSmithException: If the host is not a known provider.
    """
    prefix = provider_prefix(provider_url)
    return f"{prefix}_API_KEYS", f"{prefix}_API_KEY"


def find_api_keys(provider_url: str) -> list[str]:
    """Return the API keys configured for this provider, if any.

    Used when a provider is optional, a fallback for instance: an
    unconfigured provider is skipped, not an error.

    Args:
        provider_url: Base URL of an OpenAI-compatible API.

    Returns:
        The keys in the order they were configured, empty if none.

    Raises:
        AgentSmithException: If the host is not a known provider.
    """
    plural, singular = env_names(provider_url)
    raw_keys_list = os.getenv(plural) or os.getenv(singular) or ""

    keys: list[str] = []
    raw_keys: list[str] = raw_keys_list.split(",")
    for raw_key in raw_keys:
        key = raw_key.strip().strip('"')
        if key:
            keys.append(key)
    return keys


def load_api_keys(provider_url: str) -> list[str]:
    """Return the API keys configured for the provider of this URL.

    Raises:
        AgentSmithException: If the host is not a known provider, or if
            no key is configured for it.
    """
    keys = find_api_keys(provider_url)
    if not keys:
        plural, singular = env_names(provider_url)
        raise AgentSmithException(
            f"No API key found: set {plural} or {singular} in the "
            "environment or in a .env file (see .env.example)."
        )
    return keys
