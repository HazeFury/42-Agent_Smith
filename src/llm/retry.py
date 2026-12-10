"""Retries and API key rotation around LLM clients."""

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
    """Retry failed calls, switching client on anything a switch fixes.

    It has the same ``generate`` method as the clients it wraps, so the
    agent loop uses it like any other LLM client. The state of the keys
    lives on the instance, so one call benefits from what the previous
    ones learned: a refused key stays out for the whole run.

    ``current_request_attempts`` counts the attempts of the ``generate``
    under way, and still holds that count once the call has returned or
    raised.
    """

    def __init__(self, clients: Sequence[LLMClient]) -> None:
        """Wrap one client per API key, in the order to try them.

        The list is the one ``build_clients`` flattens, so consecutive
        clients may belong to different providers and carry different
        models. Nothing here knows that: rotating to the next index is
        what makes the fallback between providers happen.
        """
        # Sequence au lieu de list pour mypy : Sequence est en lecture
        # seule, une liste d'OpenAICompatibleClient est donc acceptee.
        self.clients = clients
        self.current = 0
        # Keys the provider refused: dropped until the end of the run,
        # across calls, since a refused key never becomes valid again.
        self.dead_keys: set[int] = set()
        # Calls sent by the last ``generate``, reset on every call: 0
        # before the first one, as nothing has been sent yet.
        self.current_request_attempts = 0

    def _model_of(self, index: int) -> str:
        """Return the model of a client, for the logs."""
        return str(getattr(self.clients[index], "model_name", "unknown model"))

    def live_keys(self) -> int:
        """Return the number of keys still worth calling.

        Computed on each call instead of being stored, so that it can
        never disagree with ``dead_keys``.
        """
        return len(self.clients) - len(self.dead_keys)

    def _rotate(self) -> None:
        """Move to the next key that has not been refused.

        A saturated key keeps its turn.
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
            The first successful response. ``current_request_attempts``
            then holds the attempts it took, the failed ones included.
            It survives the call, so the caller may read it after.

        Raises:
            AgentSmithException: The last error, when the attempts or
                the usable keys run out, or a
                ``TaskDeadlineExceededError`` when the time runs out
                before any call is made. An error that a retry cannot
                fix is raised at once.
        """
        deadline: float | None = None
        if task_timeout is not None:
            deadline = time.monotonic() + task_timeout
        # Two rounds at least, so that every key gets a second chance.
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
                # Both are worth a switch: the next client often belongs
                # to another provider, which answers at once, and even a
                # sibling key of the same provider costs only one fast
                # 429 or 503. Sleeping on a saturated or sick provider is
                # the last resort, once every live key has failed in this
                # pass; the wait then doubles, 1, 2, 4, 8 s. One count for
                # both causes: isolating them would only ever buy the two
                # seconds between 2 ** 1 and 2 ** 2.
                last_error = error
                failed = self.current
                self._rotate()
                # The index, never the key itself: a log must stay safe
                # to paste in a bug report.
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
                # Some live keys not tried yet in this round: switch
                # without waiting.
                if keys_failed_in_round < self.live_keys():
                    continue
                keys_failed_in_round = 0
                failed_rounds += 1
                wait = 2 ** (failed_rounds - 1)
            except (LLMAuthError, LLMModelNotFoundError) as error:
                # A key refused, or a model the provider does not have:
                # both are permanent for this client and harmless to
                # the others, so we drop it and switch at once. Waiting
                # would buy nothing, and it is what lets the fallback
                # carry a stale default model instead of losing the run
                # on the first 404.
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
            # last attempt: waiting is not useful.
            if attempt == max_attempts - 1:
                break
            if deadline is not None and wait >= deadline - time.monotonic():
                break
            logger.warning(f"Waiting {wait}s before the next attempt")
            time.sleep(wait)

        if last_error is None:
            # The deadline was already spent on entry: nothing was
            # called, so there is no provider error to report, and
            # calling anyway would only buy a 0 s timeout blamed on the
            # provider.
            last_error = TaskDeadlineExceededError(
                "No time left to call the LLM"
            )
        raise last_error
