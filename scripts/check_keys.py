"""Check the API keys and the models of every provider.

The agent skips a refused key without stopping, so a bad key in the ``.env``
file is easy to miss. This script shows it. Run it by hand before a series of
evaluations: the agent never calls it.
"""

import argparse
import sys
from dataclasses import dataclass, field

import httpx
from dotenv import load_dotenv

from src.core.exceptions import AgentSmithException
from src.llm.api_keys import find_api_keys
from src.llm.providers import (
    PROVIDERS_AND_MODELS_MBPP,
    PROVIDERS_AND_MODELS_SWEBENCH,
    ProviderAndModel,
    chosen_providers,
)

PROBE_TIMEOUT_SECONDS = 10.0
EXAMPLES_SHOWN = 6


@dataclass(frozen=True)
class KeyStatus:
    """Answer of a provider about one key."""

    masked: str
    usable: bool
    detail: str
    models: tuple[str, ...] = field(default=())


def mask(api_key: str) -> str:
    """Hide a key, except its last 4 characters."""
    return f"...{api_key[-4:]}" if len(api_key) > 4 else "..."


def models_of(response: httpx.Response) -> tuple[str, ...]:
    """Return the names of the models listed by a provider."""
    try:
        data = response.json()["data"]
        return tuple(str(entry["id"]) for entry in data)
    except (ValueError, KeyError, TypeError, IndexError):
        return ()


def model_is_offered(model: str, offered: tuple[str, ...]) -> bool:
    """Tell whether a provider offers a model.

    Some providers add a prefix to the name, such as ``models/`` for Gemini, so
    a name that ends with ``/<model>`` is accepted too.
    """
    return any(
        model == identifier or identifier.endswith(f"/{model}")
        for identifier in offered
    )


def probe_key(
    provider_url: str, api_key: str, client: httpx.Client
) -> KeyStatus:
    """Test one key by asking the provider for its list of models.

    This request uses no token, and its result depends only on the key.

    Args:
        provider_url: Base URL of the provider.
        api_key: The key to test.
        client: HTTP client used for the request.

    Returns:
        The status of the key: usable on 200, usable but busy on 429, refused
        otherwise. After a network error, the key is kept and marked as not
        checked.
    """
    url = f"{provider_url.rstrip('/')}/models"
    try:
        response = client.get(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except httpx.RequestError as err:
        return KeyStatus(mask(api_key), True, f"not checked ({err})")

    if response.status_code == 200:
        return KeyStatus(mask(api_key), True, "OK", models_of(response))
    if response.status_code == 429:
        return KeyStatus(mask(api_key), True, "OK (rate limited right now)")
    return KeyStatus(
        mask(api_key),
        False,
        f"refused (HTTP {response.status_code}): invalid, revoked "
        "or disabled",
    )


def check_keys(
    provider_url: str, keys: list[str], client: httpx.Client
) -> list[KeyStatus]:
    """Test every key of a provider, in order."""
    return [probe_key(provider_url, key, client) for key in keys]


def report_provider(
    provider: ProviderAndModel, client: httpx.Client
) -> bool:
    """Print the state of one provider.

    Args:
        provider: The provider and its model.
        client: HTTP client used for the requests.

    Returns:
        True if one key is usable and the model is offered.
    """
    keys = find_api_keys(provider.url)
    print(f"\n{provider.url}")
    if not keys:
        print("  no key configured, provider unused")
        return False

    statuses = check_keys(provider.url, keys, client)
    for number, status in enumerate(statuses, start=1):
        print(
            f"  key {number}/{len(statuses)} ({status.masked}): "
            f"{status.detail}"
        )
    if not any(status.usable for status in statuses):
        return False

    offered = next(
        (status.models for status in statuses if status.models), ()
    )
    model = provider.model_default
    if not model:
        print(
            "  no default model: give it one in "
            "PROVIDERS_AND_MODELS_MBPP to use this provider as a "
            "fallback"
        )
        if offered:
            free = [name for name in offered if "free" in name.lower()]
            examples = (free or sorted(offered))[:EXAMPLES_SHOWN]
            print(f"  {len(offered)} models offered, e.g. "
                  f"{', '.join(examples)}")
        return False
    if offered and not model_is_offered(model, offered):
        print(f"  model {model!r} is NOT offered by this provider")
        return False
    print(f"  model {model}: OK")
    return True


def main() -> int:
    """Print the state of every provider.

    The ``.env`` file is never changed.

    Returns:
        0 if the first provider is ready and no key is refused, else 1.
    """
    parser = argparse.ArgumentParser(prog="check_keys")
    parser.add_argument("--provider-url", type=str, default=None)
    args = parser.parse_args()

    load_dotenv()
    try:
        # dict.fromkeys removes the duplicates and keeps the order.
        providers = chosen_providers(
            args.provider_url,
            providers_and_models=list(dict.fromkeys(
                PROVIDERS_AND_MODELS_MBPP + PROVIDERS_AND_MODELS_SWEBENCH
            )),
        )
    except AgentSmithException as err:
        print(str(err), file=sys.stderr)
        return 1

    with httpx.Client() as client:
        ready = [
            report_provider(provider, client) for provider in providers
        ]

    print()
    if not ready[0]:
        print("The primary provider is not usable.", file=sys.stderr)
        return 1
    fallbacks = sum(ready[1:])
    print(
        f"Primary provider ready, {fallbacks} fallback provider(s) ready."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
