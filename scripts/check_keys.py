"""Pre-flight check of the API keys and models of every provider.

The agent itself tolerates a refused key: it drops it and rotates to the
next one. This check exists to make that loss visible, since a dead key
in the ``.env`` silently costs part of the rotation capacity.

It is a local tool, kept out of the delivered agent: it lives in the
``scripts/`` directory, which git ignores. Run it by hand before a batch
of evaluations, never per task — inside the agent it would eat the time
budget of the task and spend request quota on every run.
"""

import argparse
import sys
from dataclasses import dataclass, field

import httpx
from dotenv import load_dotenv

from src.core.exceptions import AgentSmithException
from src.llm.api_keys import find_api_keys
from src.llm.providers import ProviderAndModel, chosen_providers

PROBE_TIMEOUT_SECONDS = 10.0
EXAMPLES_SHOWN = 6


@dataclass(frozen=True)
class KeyStatus:
    """What the provider answered about one key."""

    masked: str
    usable: bool
    detail: str
    models: tuple[str, ...] = field(default=())


def mask(api_key: str) -> str:
    """Return the last 4 characters of a key, never the key itself."""
    return f"...{api_key[-4:]}" if len(api_key) > 4 else "..."


def models_of(response: httpx.Response) -> tuple[str, ...]:
    """Return the model ids an OpenAI-compatible answer advertises."""
    try:
        data = response.json()["data"]
        return tuple(str(entry["id"]) for entry in data)
    except (ValueError, KeyError, TypeError, IndexError):
        return ()


def model_is_offered(model: str, offered: tuple[str, ...]) -> bool:
    """Say whether a configured model matches one of the ids offered.

    Some providers prefix their ids, Gemini answering
    ``models/gemini-3.5-flash-lite`` for ``gemini-3.5-flash-lite``, so a
    suffix after a slash counts as a match. Others use the slash inside
    the id itself, hence the exact comparison first.
    """
    return any(
        model == identifier or identifier.endswith(f"/{model}")
        for identifier in offered
    )


def probe_key(
    provider_url: str, api_key: str, client: httpx.Client
) -> KeyStatus:
    """Ask the provider for its model list with this key.

    The request has no body and generates no token, so the answer
    depends on the key alone: unlike a completion, a refusal cannot be
    blamed on the payload. That is what makes the rule below provider
    agnostic, with no message to parse.

    Args:
        provider_url: Base URL of an OpenAI-compatible API.
        api_key: The key to probe.
        client: HTTP client used for the request.

    Returns:
        The status of the key: usable on 200, usable but busy on 429,
        refused otherwise. A network failure proves nothing about the
        key, so it is reported as unchecked and the key is kept.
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
    """Probe every key of a provider, in the order they were configured."""
    return [probe_key(provider_url, key, client) for key in keys]


def report_provider(
    provider: ProviderAndModel, client: httpx.Client
) -> bool:
    """Print the state of one provider and say whether it is ready.

    Returns:
        True if the provider can serve a request: at least one usable
        key, and a model it really offers.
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
    """Report the state of every configured provider.

    Returns:
        0 if the primary provider is ready, 1 otherwise or if a key is
        refused. Nothing is ever written back to the ``.env``: a
        transient network failure would delete a valid key, and a
        secrets file is edited knowingly, by hand.
    """
    parser = argparse.ArgumentParser(prog="check_keys")
    parser.add_argument("--provider-url", type=str, default=None)
    args = parser.parse_args()

    load_dotenv()
    try:
        providers = chosen_providers(args.provider_url)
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
