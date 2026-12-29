"""Repeat a failed LLM call, with another API key or provider."""

import time
from typing import Any, Sequence

from src.core.exceptions import (
    AgentSmithException,
    LLMAuthError,
    LLMModelNotFoundError,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
    TaskDeadlineExceededError,
)
from src.core.loop import LLMClient
from src.core.logger import get_logger
from src.models.models_private import LLMResponse

logger = get_logger(__name__)

MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 8


class RetryingClient:
    """Call the LLM again after an error, with the next client if needed.

    It has the same ``generate`` method as a normal client. A refused key is
    not used again during the run.

    Attributes:
        current_request_attempts: Number of attempts of the last call.
    """

    def __init__(self, clients: Sequence[LLMClient]) -> None:
        """Store the clients.

        Args:
            clients: One client per API key, in the order to try them.
        """
        self.clients = clients
        self.current = 0
        # A refused key stays refused: it is not used again during the run.
        self.dead_keys: set[int] = set()
        # Number of calls made by the last ``generate``.
        self.current_request_attempts = 0

    def _model_of(self, index: int) -> str:
        """Return the model of a client, for the logs."""
        return str(getattr(self.clients[index], "model_name", "unknown model"))

    def live_keys(self) -> int:
        """Return the number of keys that are not refused."""
        return len(self.clients) - len(self.dead_keys)

    def _rotate(self) -> None:
        """Move to the next key that is not refused."""
        for _ in range(len(self.clients)):
            self.current = (self.current + 1) % len(self.clients)
            if self.current not in self.dead_keys:
                return

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None
    ) -> LLMResponse:
        """Call the clients until one answers.

        Args:
            messages: Messages, each with a "role" and a "content".
            stop_sequences: Texts that stop the generation.
            max_tokens: Maximum number of tokens to generate.
            task_timeout: Time available for all the attempts and the waits
                between them. None sets no limit.

        Returns:
            The first answer.

        Raises:
            AgentSmithException: The last error, if no client answered.
            TaskDeadlineExceededError: If there is no time for a first attempt.
        """
        deadline: float | None = None
        if task_timeout is not None:
            deadline = time.monotonic() + task_timeout
        # At least two rounds, so that each key gets a second chance.
        max_attempts = max(MAX_ATTEMPTS, 2 * len(self.clients))
        self.current_request_attempts = 0
        keys_failed_in_round = 0
        failed_rounds = 0
        remaining = task_timeout
        last_error: AgentSmithException | None = None

        for attempt in range(max_attempts):
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
            try:
                self.current_request_attempts += 1
                response = self.clients[self.current].generate(
                    messages, stop_sequences, max_tokens, remaining
                )
                return response
            except (
                LLMQuotaExhaustedError, LLMTemporaryBreakdownError
            ) as error:
                # The key is busy, or the provider is down: try the next key at
                # once. Wait only when all the keys have failed.
                last_error = error
                failed = self.current
                self._rotate()
                # The number of the key, never the key itself: logs can be
                # shared.
                switch = (
                    f"next key {self.current + 1}"
                    if self.current != failed
                    else "no other key available"
                )
                cause = (
                    "is rate limited"
                    if isinstance(error, LLMQuotaExhaustedError)
                    else "is unavailable"
                )
                logger.warning(
                    f"Key {failed + 1}/{len(self.clients)} {cause}; "
                    f"{switch}"
                )
                keys_failed_in_round += 1
                # Some keys were not tried yet in this round: do not wait.
                if keys_failed_in_round < self.live_keys():
                    continue
                keys_failed_in_round = 0
                failed_rounds += 1
                wait = 2 ** (failed_rounds - 1)
            except (LLMAuthError, LLMModelNotFoundError) as error:
                # A refused key or a missing model will not come back: drop
                # this client and use the next one.
                last_error = error
                self.dead_keys.add(self.current)
                logger.error(
                    f"Key {self.current + 1}/{len(self.clients)} "
                    f"({self._model_of(self.current)}) is unusable "
                    f"({type(error).__name__}) and is dropped for this "
                    f"run; {self.live_keys()} key(s) left"
                )
                if not self.live_keys():
                    break
                self._rotate()
                continue

            wait = min(wait, MAX_WAIT_SECONDS)
            # No wait after the last try.
            if attempt == max_attempts - 1:
                break
            if deadline is not None and wait >= deadline - time.monotonic():
                break
            logger.warning(f"Waiting {wait}s before the next attempt")
            time.sleep(wait)

        if last_error is None:
            # There was no time for a first call: no provider is to blame.
            last_error = TaskDeadlineExceededError(
                "No time left to call the LLM"
            )
        raise last_error
