"""Find the API keys of a provider in the environment."""

import os
from urllib.parse import urlparse

from src.core.exceptions import AgentSmithException

PROVIDER_URL_DEFAULT = (
    "https://generativelanguage.googleapis.com/v1beta/openai"
)

# Start of the variable name for each provider, such as GROQ_API_KEYS.
PROVIDER_PREFIXES = {
    "generativelanguage.googleapis.com": "GEMINI",
    "api.groq.com": "GROQ",
    "api.cohere.ai": "COHERE",
    "openrouter.ai": "OPENROUTER",
    "integrate.api.nvidia.com": "NVIDIA",
    "api.mistral.ai": "MISTRAL",
    "api.cloudflare.com": "CLOUDFLARE",
}


def env_names(provider_url: str) -> tuple[str, str]:
    """Return the two variables that can hold the keys of a provider.

    Args:
        provider_url: Base URL of the provider.

    Returns:
        Two names, such as ``GEMINI_API_KEYS`` and ``GEMINI_API_KEY``.

    Raises:
        AgentSmithException: If the provider is unknown.
    """
    host = urlparse(provider_url).hostname or ""
    prefix = PROVIDER_PREFIXES.get(host)
    if prefix is None:
        raise AgentSmithException(f"Unknown provider host: {host!r}")
    return f"{prefix}_API_KEYS", f"{prefix}_API_KEY"


def find_api_keys(provider_url: str) -> list[str]:
    """Return the API keys of a provider.

    Args:
        provider_url: Base URL of the provider.

    Returns:
        The keys, in the order of the environment variable. Empty if there is
        none.

    Raises:
        AgentSmithException: If the provider is unknown.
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
