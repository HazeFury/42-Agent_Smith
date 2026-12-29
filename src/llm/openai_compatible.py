"""OpenAI-compatible LLM client implementation.

This module provides a unified client for any provider adhering to the
standard OpenAI REST API specification (/chat/completions), including:
- Groq
- OpenRouter
- NVIDIA NIM (build.nvidia.com)
- Together AI
- Mistral AI
- Local runners (vLLM, Ollama)

All providers share the exact same JSON request and response contract:
- Request: POST {base_url}/chat/completions with "model", "messages",
  "stop" and optionally "max_tokens"
- Response: { "choices": [{ "message": { "content": ... } }], "usage": ... }
"""

# format standard du JSON des reponses du LLM openAI compatible:
# {
#   "id": "chatcmpl-9xyz123abc",
#   "object": "chat.completion",
#   "created": 1718000000,
#   "model": "llama-3.3-70b-versatile",
#   "choices": [
#     {
#       "index": 0,
#       "message": {
#         "role": "assistant",
#         "content": "```python\ndef add(a, b):\n    return a + b\n```"
#       },
#       "finish_reason": "stop"
#     }
#   ],
#   "usage": {
#     "prompt_tokens": 125,
#     "completion_tokens": 42,
#     "total_tokens": 167
#   }
# }

import time
from typing import Any

import httpx

from src.core.exceptions import (
    AgentSmithException,
    LLMAuthError,
    LLMModelNotFoundError,
    LLMQuotaExhaustedError,
    LLMTemporaryBreakdownError)
from src.models.models_private import LLMResponse

# Fallback ceiling on one HTTP call, for a client built outside an
# agent run (REPL, scripts/check_keys.py, tests), where no benchmark
# states its own. Each entry point passes the value its budget allows:
# a benchmark granting 120 s for the whole task and one granting 900 s
# cannot cap a single call the same way.
DEFAULT_CALL_TIMEOUT_SECONDS = 60.0
SERVER_ERRORS = [500, 502, 503, 504]
# Every provider refuses a key with one of these.
AUTH_ERRORS = [401, 403]
# Gemini refuses a key with a generic 400 instead. A 400 is usually a
# malformed request, and dropping every key on one bad payload would lose
# the run: only a 400 that names the key counts as a refusal.
KEY_REFUSAL_TEXT = "api key"


class OpenAICompatibleClient:
    """Client for LLM providers implementing the OpenAI chat completion API."""

    def __init__(
        self,
        model_name: str,
        base_url: str,
        api_key: str,
        call_timeout_seconds: float = DEFAULT_CALL_TIMEOUT_SECONDS,
        temperature: float | None = None,
    ) -> None:
        """Initialize the client with model identifier and credentials.

        Args:
            model_name: Target model identifier (e.g. 'qwen/qwen3.8-27b').
            base_url: Provider base URL (e.g. 'https://api.groq.com').
            api_key: Secret API token for authentication.
            call_timeout_seconds: call_timeout_seconds: Ceiling on one call,
            given to every client. It belongs to the benchmark.
            temperature: Sampling temperature sent with every request.
                None sends nothing, and the provider applies its own.
        """
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.call_timeout_seconds = call_timeout_seconds
        self.temperature = temperature
        # One request per ``generate``, no retry: the count never moves.
        # The attribute is there so that the agent loop can count the
        # requests of any client without knowing whether it retries.
        self.current_request_attempts = 1
        # TODO:
        # 2. entourer le seul appel LLM d'une alarme SIGALRM, puis recreer
        #    le client HTTP apres une interruption ;
        # 6. tester avec un faux serveur lent.
        self._client = httpx.Client(timeout=call_timeout_seconds)

    def generate(
        self,
        messages: list[dict[str, Any]],
        stop_sequences: list[str] | None = None,
        max_tokens: int | None = None,
        task_timeout: float | None = None
    ) -> LLMResponse:
        """Send chat messages via an HTTP POST following the OpenAI standard.

        Executes a blocking POST request to `{base_url}/chat/completions`
        formatted according to the official OpenAI API specification:
        - Payload: `{"model": ..., "messages": [...], "stop": [...]}`
        - Headers: `Authorization: Bearer <token>`, `Content-Type: json`

        Monitors response latency, extracts token consumption, detects HTTP 429
        quota exhaustion, and returns a standardized `LLMResponse`.

        Args:
            messages: List of chat message dicts with 'role' and 'content'.
            stop_sequences: Optional tokens halting generation early.
            max_tokens: Optional ceiling on the tokens generated for this
                request. It also caps the reasoning tokens of reasoning
                models.
            task_timeout: maximal time for a LLM request.

        Returns:
            Standardized LLMResponse with generated text and usage metrics.

        Raises:
            LLMQuotaExhaustedError: On HTTP 429 (Rate limit / quota exhausted).
            LLMAuthError: On HTTP 401 or 403, the key being refused.
            LLMModelNotFoundError: On HTTP 404, the model being unknown.
            AgentSmithException: On HTTP 400, the request being malformed.
            LLMTemporaryBreakdownError: On any other network or HTTP API
                failure, or if the response body does not have the
                expected format: another provider may still answer.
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

        # A 404 says the pair (base URL, model) does not exist here.
        # The usual cause is a model pinned without its provider, which
        # sends it to the primary one.
        if response.status_code == 404:
            raise LLMModelNotFoundError(
                f"Model {self.model_name!r} is not served by "
                f"{self.base_url} (HTTP 404). Name the provider that "
                f"has it with --provider-url, or check its default "
                f"in the cascade of src.llm.providers. Provider said: "
                f"{response.text}"
            )

        # A malformed request would fail the same way on every client:
        # the only failure where switching buys nothing.
        if response.status_code == 400:
            raise AgentSmithException(
                f"HTTP 400 error from {self.model_name}: {response.text}"
            )

        # Everything else concerns this provider alone: no credit left
        # (402), request too big for its limits (413), overloaded (529)...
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
            ValueError, KeyError, IndexError, TypeError, AttributeError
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
        """Close the underlying HTTP client and release its connections."""
        self._client.close()
