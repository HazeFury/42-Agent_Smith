"""Retries and API key rotation around LLM clients."""

import time
from typing import Any, Sequence

from src.core.exceptions import (
    AgentSmithException,
    LLMAuthError,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
)
from src.core.loop import LLMClient
from src.core.logger import get_logger
from src.models.models_private import LLMResponse

logger = get_logger(__name__)

MAX_ATTEMPTS = 4
MAX_WAIT_SECONDS = 8


class RetryingClient:
    """Retry failed calls, switching keys on a quota error or a refusal.

    It has the same ``generate`` method as the clients it wraps, so the
    agent loop uses it like any other LLM client. The state of the keys
    lives on the instance, so one call benefits from what the previous
    ones learned: a refused key stays out for the whole run.
    """

    def __init__(self, clients: Sequence[LLMClient]) -> None:
        """Wrap one client per API key, all for the same model."""
        # Sequence au lieu de list pour mypy : Sequence est en lecture
        # seule, une liste d'OpenAICompatibleClient est donc acceptee.
        self.clients = clients
        self.current = 0
        # Keys the provider refused: dropped until the end of the run,
        # across calls, since a refused key never becomes valid again.
        self.dead_keys: set[int] = set()

    def live_keys(self) -> int:
        """Return the number of keys still worth calling.

        Computed on each call instead of being stored, so that it can
        never disagree with ``dead_keys``.
        """
        return len(self.clients) - len(self.dead_keys)

    def _rotate(self) -> None:
        """Move to the next key that has not been refused.

        A saturated key keeps its turn: asking it again costs one fast,
        token-free 429, and is the only reliable way to learn that its
        quota is back. The backoff already bounds how often we ask.
        """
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
            AgentSmithException: The last error, when the attempts, the
                time or the usable keys run out. An error that a
                retry cannot fix is raised at once.
        """
        deadline: float | None = None
        if task_timeout is not None:
            deadline = time.monotonic() + task_timeout
        # Two rounds at least, so that every key gets a second chance.
        attempts = max(MAX_ATTEMPTS, 2 * len(self.clients))
        # A round is one pass over the keyring. The first counter says
        # how many live keys have refused in the pass under way, and is
        # reset at the end of each pass; the second says how many passes
        # every live key refused, and drives the backoff. Counting a
        # round instead of a modulo on len(self.clients) stays correct
        # when a key dies mid-call and self.live_keys() changes.
        keys_refused_in_round = 0
        saturated_rounds = 0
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
                saturated = self.current
                self._rotate()
                # The index, never the key itself: a log must stay
                # safe to paste in a bug report.
                switch = (
                    f"next key {self.current + 1}"
                    if self.current != saturated
                    else "no other key available"
                )
                logger.warning(
                    f"Key {saturated + 1}/{len(self.clients)} is rate "
                    f"limited; {switch}"
                )
                keys_refused_in_round += 1
                # Some live keys not tried yet in this round:
                # switch without waiting.
                if keys_refused_in_round < self.live_keys():
                    continue
                # Every live key has refused: wait 1 s, then 2 s, 4 s...
                keys_refused_in_round = 0
                saturated_rounds += 1
                wait = 2 ** (saturated_rounds - 1)
            except LLMTemporaryBreakdownError as error:
                # The server is struggling: we do not change the key,
                # as that would not help. Instead, we simply implement a
                # wait period that doubles with each breakdown: 1, 2, 4,
                # 8 s. Counted apart from the quota errors, so that a key
                # rotation never inflates this wait.
                last_error = error
                breakdown_errors += 1
                logger.warning(
                    f"Provider unavailable (breakdown "
                    f"{breakdown_errors}); keeping key "
                    f"{self.current + 1}/{len(self.clients)}"
                )
                wait = 2 ** (breakdown_errors - 1)
            except LLMAuthError as error:
                # That key is refused; the others may still answer.
                # A refused key never heals, so we drop it and switch at
                # once: waiting would buy nothing.
                last_error = error
                self.dead_keys.add(self.current)
                logger.error(
                    f"Key {self.current + 1}/{len(self.clients)} was "
                    f"refused by the provider and is dropped for this "
                    f"run; {self.live_keys()} key(s) left"
                )
                if not self.live_keys():
                    break
                self._rotate()
                continue
            except AgentSmithException as error:
                error.retries = llm_calls_number - 1
                raise

            wait = min(wait, MAX_WAIT_SECONDS)
            # last attempt: waiting is not useful.
            if attempt == attempts - 1:
                break
            if deadline is not None and wait >= deadline - time.monotonic():
                break
            logger.warning(f"Waiting {wait}s before the next attempt")
            time.sleep(wait)

        assert last_error is not None
        last_error.retries = llm_calls_number - 1
        raise last_error
