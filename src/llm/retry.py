"""Retries and API key rotation around LLM clients."""

import time
from typing import Any, Sequence

from src.core.exceptions import (
    AgentSmithException,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
)
from src.core.loop import LLMClient
from src.models.models_private import LLMResponse

MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 8


class RetryingClient:
    """Retry failed calls, switching to the next key on a quota error.

    It has the same ``generate`` method as the clients it wraps, so the
    agent loop uses it like any other LLM client.
    """

    def __init__(self, clients: Sequence[LLMClient]) -> None:
        """Wrap one client per API key, all for the same model."""
        # Sequence au lieu de list pour mypy : Sequence est en lecture
        # seule, une liste d'OpenAICompatibleClient est donc acceptee.
        self.clients = clients
        self.current = 0

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None
    ) -> LLMResponse:
        """Call a client until one answers.

        Args:
            messages: Chat messages of the call.
            stop_sequences: Sequences halting the generation.
            max_tokens: Ceiling on the generated tokens.
            task_timeout: Time available for all the attempts and the
                waits between them. No limit if None.

        Returns:
            The first successful response.

        Raises:
            AgentSmithException: The last error, when the attempts or the
                time run out. An error that a retry cannot fix is raised
                at once.
        """
        deadline: float | None = None
        if task_timeout is not None:
            deadline = time.monotonic() + task_timeout
        # Two rounds at least, so that every key gets a second chance.
        attempts = max(MAX_ATTEMPTS, 2 * len(self.clients))
        quota_errors = 0
        breakdown_errors = 0
        remaining = task_timeout
        last_error: AgentSmithException | None = None

        llm_calls_number: int = 0

        for attempt in range(attempts):
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if last_error is not None and remaining <= 0:
                    break
            try:
                llm_calls_number += 1
                response = self.clients[self.current].generate(
                    messages, stop_sequences, max_tokens, remaining
                )
                response.retries = llm_calls_number - 1
                return response
            except LLMQuotaExhaustedError as error:
                last_error = error
                self.current = (self.current + 1) % len(self.clients)
                quota_errors += 1
                # Some keys not tried yet in this round:
                # switch without waiting.
                if quota_errors % len(self.clients):
                    continue
                # Every key has refused: wait 1 s, then 2 s, 4 s...
                wait = 2 ** (quota_errors // len(self.clients) - 1)
            except LLMTemporaryBreakdownError as error:
                # The server is struggling: we do not change the key,
                # as that would not help. Instead, we simply implement a
                # wait period that doubles with each breakdown: 1, 2, 4,
                # 8 s. Counted apart from the quota errors, so that a key
                # rotation never inflates this wait.
                last_error = error
                breakdown_errors += 1
                wait = 2 ** (breakdown_errors - 1)
            except AgentSmithException as error:
                error.retries = llm_calls_number - 1
                raise

            wait = min(wait, MAX_WAIT_SECONDS)
            # last attempt: waiting is not useful.
            if attempt == attempts - 1:
                break
            if deadline is not None and wait >= deadline - time.monotonic():
                break
            time.sleep(wait)

        assert last_error is not None
        last_error.retries = llm_calls_number - 1
        raise last_error
