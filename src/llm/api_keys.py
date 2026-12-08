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


def load_api_keys(provider_url: str) -> list[str]:
    """Return the API keys configured for the provider of this URL."""
    host = urlparse(provider_url).hostname or ""
    provider = PROVIDER_PREFIXES.get(host)
    if provider is None:
        raise AgentSmithException(f"Unknown provider host: {host!r}")

    plural = f"{provider}_API_KEYS"
    singular = f"{provider}_API_KEY"
    raw_keys_list = os.getenv(plural) or os.getenv(singular) or ""

    keys: list[str] = []
    raw_keys: list[str] = raw_keys_list.split(",")
    for raw_key in raw_keys:
        key = raw_key.strip().strip('"')
        if key:
            keys.append(key)

    if not keys:
        raise AgentSmithException(
            f"No API key found: set {plural} or {singular} in the "
            "environment or in a .env file (see .env.example)."
        )
    return keys
