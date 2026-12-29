"""All the exceptions of Agent Smith.

The errors inherit from AgentSmithException. The two signals inherit from
BaseException, so that ``except Exception`` does not catch them.
"""


class AgentSmithException(Exception):
    """Base class of all the errors handled by Agent Smith."""

    def __init__(self, message: str = "") -> None:
        """Store the message."""
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        """Return the name of the exception, then its message."""
        return f"[{self.__class__.__name__}] {self.message}"


class CodeExtractionError(AgentSmithException):
    """Raised when the LLM output has no valid code to run."""


class TaskValidationError(AgentSmithException):
    """Raised when the task file cannot be read or is not valid."""


class MCPCommunicationError(AgentSmithException):
    """Raised when a call to the MCP server fails."""


class DockerError(AgentSmithException):
    """Raised when a Docker command fails."""


class ToolError(AgentSmithException):
    """Raised when a tool refuses its arguments or cannot run."""


class LLMQuotaExhaustedError(AgentSmithException):
    """Raised when an API key has no quota left (HTTP 429)."""


class TokenLimitExceededError(AgentSmithException):
    """Raised when the token limit of the task is reached."""


class MaxIterationsReachedError(AgentSmithException):
    """Raised when all the iterations are used without a final answer."""


class TaskDeadlineExceededError(AgentSmithException):
    """Raised when there is not enough time left to continue."""


class LLMTemporaryBreakdownError(AgentSmithException):
    """Raised when a provider cannot answer for the moment."""


class LLMAuthError(AgentSmithException):
    """Raised when an API key is refused.

    This key is not used again during the run. The other keys of the provider
    may still work.
    """


class LLMModelNotFoundError(AgentSmithException):
    """Raised when a provider does not have the requested model."""


class FinalAnswerSignal(BaseException):
    """Raised by final_answer() to stop the generated code.

    It inherits from BaseException, so that an ``except Exception`` in the
    generated code does not catch it.
    """

    def __init__(self, answer: str) -> None:
        """Store the answer as text."""
        super().__init__(answer)
        self.answer = str(answer)


class ExecutionTimeoutSignal(BaseException):
    """Raised inside the generated code when its time is over.

    It inherits from BaseException for the same reason as FinalAnswerSignal.
    """
