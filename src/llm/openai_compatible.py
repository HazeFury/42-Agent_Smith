"""LLM client for every provider that follows the OpenAI API.

Gemini, Groq, NVIDIA, Mistral, Cohere and others accept the same request, POST
{base_url}/chat/completions, and return the same JSON.
"""

import time
from typing import Any

import httpx

from src.core.exceptions import (
    AgentSmithException,
    LLMAuthError,
    LLMModelNotFoundError,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError,
)
from src.models.models_private import LLMResponse

# Only used outside the agents: each agent gives its own limit.
DEFAULT_CALL_TIMEOUT_SECONDS = 60.0
SERVER_ERRORS = [500, 502, 503, 504]
AUTH_ERRORS = [401, 403]
# Gemini answers 400 both for a refused key and for a bad request. Only the
# text of the error shows the difference.
KEY_REFUSAL_TEXT = "api key"


class OpenAICompatibleClient:
    """Client for one model of one provider, with one API key."""

    def __init__(
        self,
        model_name: str,
        base_url: str,
        api_key: str,
        call_timeout_seconds: float = DEFAULT_CALL_TIMEOUT_SECONDS,
        temperature: float | None = None,
    ) -> None:
        """Store the settings and open the HTTP client.

        Args:
            model_name: Name of the model, such as "qwen/qwen3.8-27b".
            base_url: Base URL of the provider.
            api_key: API key of the provider.
            call_timeout_seconds: Maximum duration of one call.
            temperature: Sampling temperature. None lets the provider choose.
        """
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.call_timeout_seconds = call_timeout_seconds
        self.temperature = temperature
        # Always 1, because this client never retries. The agent loop reads
        # this value on every client.
        self.current_request_attempts = 1
        self._client = httpx.Client(timeout=call_timeout_seconds)

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None,
    ) -> LLMResponse:
        """Send the messages to the provider and return its answer.

        Args:
            messages: Messages, each with a "role" and a "content".
            stop_sequences: Texts that stop the generation.
            max_tokens: Maximum number of tokens to generate, reasoning
                included.
            task_timeout: Time left for the task, in seconds.

        Returns:
            The text, the number of tokens and the duration of the call.

        Raises:
            LLMQuotaExhaustedError: On HTTP 429.
            LLMAuthError: If the key is refused.
            LLMModelNotFoundError: On HTTP 404.
            AgentSmithException: On HTTP 400, if the request is malformed.
            LLMTemporaryBreakdownError: On any other error. Another provider
                may still answer.
        """
        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self.model_name,
            "messages": messages,
        }
        if stop_sequences:
            payload["stop"] = stop_sequences
        if max_tokens is not None and max_tokens > 0:
            payload["max_tokens"] = max_tokens
        if self.temperature is not None:
            payload["temperature"] = self.temperature

        start_time: float = time.monotonic()
        if task_timeout is None:
            task_timeout = self.call_timeout_seconds
        call_timeout = min(task_timeout, self.call_timeout_seconds)

        try:
            response = self._client.post(
                url=url,
                headers=headers,
                json=payload,
                timeout=call_timeout,
            )
        except httpx.TimeoutException as err:
            raise LLMTemporaryBreakdownError(
                f"Request to {self.model_name} "
                f"timed out after {call_timeout:.0f}s: {err}"
            ) from err
        except httpx.RequestError as err:
            raise LLMTemporaryBreakdownError(
                f"Network communication failure with {self.base_url}: {err}"
            ) from err

        if response.status_code == 429:
            raise LLMQuotaExhaustedError(
                f"Quota exhausted on {self.model_name}: {response.text}"
            )

        if response.status_code in SERVER_ERRORS:
            raise LLMTemporaryBreakdownError(
                f"Server error {response.status_code} from {self.model_name}: "
                f"{response.text}"
            )

        if response.status_code in AUTH_ERRORS or (
            response.status_code == 400
            and KEY_REFUSAL_TEXT in response.text.lower()
        ):
            raise LLMAuthError(
                f"API key refused by {self.base_url} "
                f"(HTTP {response.status_code}): {response.text}"
            )

        if response.status_code == 404:
            raise LLMModelNotFoundError(
                f"Model {self.model_name!r} is not served by "
                f"{self.base_url} (HTTP 404). Name the provider that "
                f"has it with --provider-url, or check its default "
                f"in the cascade of src.llm.providers. Provider said: "
                f"{response.text}"
            )

        # A bad request would fail with every provider: do not try another one.
        if response.status_code == 400:
            raise AgentSmithException(
                f"HTTP 400 error from {self.model_name}: {response.text}"
            )

        # Other errors only concern this provider, such as no credit left (402)
        # or a request that is too big (413).
        if response.status_code != 200:
            raise LLMTemporaryBreakdownError(
                f"HTTP {response.status_code} error from {self.model_name}: "
                f"{response.text}"
            )

        request_time_ms = (time.monotonic() - start_time) * 1000
        try:
            response_data = response.json()
            choice_msg = response_data["choices"][0]["message"]
            text = (
                choice_msg.get("content")
                or choice_msg.get("reasoning_content")
                or ""
            )
            usage = response_data.get("usage") or {}
            input_tokens = usage.get("prompt_tokens", 0)

            completion_tokens = usage.get("completion_tokens", 0)
            total_tokens = usage.get("total_tokens", 0)
            output_tokens = max(completion_tokens, total_tokens - input_tokens)

        except (
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            AttributeError,
        ) as err:
            raise LLMTemporaryBreakdownError(
                f"Invalid response from {self.model_name}: {err!r}"
            ) from err

        return LLMResponse(
            text=text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            request_time_ms=request_time_ms,
            api_url=self.base_url,
            model_name=self.model_name,
        )

    def close(self) -> None:
        """Close the HTTP client."""
        self._client.close()
