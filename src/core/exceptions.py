"""Centralized exception hierarchy for Agent Smith.
This module provides structured exception types that allow graceful error
handling across the agent loop, sandbox, MCP layer, and LLM providers without
masking critical system signals (KeyboardInterrupt, SystemExit).
"""


class AgentSmithException(Exception):
    """Base exception for all handled errors within Agent Smith."""

    def __init__(self, message: str = "") -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return f"[{self.__class__.__name__}] {self.message}"


class CodeExtractionError(AgentSmithException):
    """Raised when no valid executable code block is found in LLM output."""


class TaskValidationError(AgentSmithException):
    """Raised when task.json fails schema validation or is malformed."""


class SandboxSecurityError(AgentSmithException):
    """Raised on security violation (forbidden import, bad path, network)."""


class SandboxTimeoutError(AgentSmithException):
    """Raised when sandbox execution exceeds max_execution_time_seconds."""


class SandboxMemoryError(AgentSmithException):
    """Raised when sandbox execution exceeds allowed RAM quota."""


class MCPCommunicationError(AgentSmithException):
    """Raised on connection failure, transport break, or RPC error in MCP."""


class DockerError(AgentSmithException):
    """Raised when a Docker operation fails (pull, start, exec, cleanup)."""


class ToolError(AgentSmithException):
    """Raised when a tool is called with arguments it must refuse."""


class LLMQuotaExhaustedError(AgentSmithException):
    """Raised when a provider API key exhausted quota (429 rate limit)."""


class TokenLimitExceededError(AgentSmithException):
    """Raised when cumulative token usage exceeds the hard benchmark limit."""


class MaxIterationsReachedError(AgentSmithException):
    """Raised when the agent loop hits max_iterations without final_answer."""


class TaskDeadlineExceededError(AgentSmithException):
    """Raised when too little time is left to run one more iteration."""


class LLMTemporaryBreakdownError(AgentSmithException):
    """Raised when a provider can not temporary answer."""


class LLMAuthError(AgentSmithException):
    """Raised when one API key is refused: invalid, revoked or disabled.

    Permanent for this key, which must be dropped for the rest of the run;
    the other keys of the provider may still work.
    """


class LLMModelNotFoundError(AgentSmithException):
    """Raised when a provider does not serve the model it was asked for."""


class FinalAnswerSignal(BaseException):
    """Control-flow signal raised by the injected final_answer() callable.

    Inherits directly from BaseException so that user/agent code catching
    generic `except Exception:` cannot accidentally swallow this signal.
    """

    def __init__(self, answer: str) -> None:
        super().__init__(answer)
        self.answer = str(answer)


class ExecutionTimeoutSignal(BaseException):
    """Raised inside the generated code when its time is over.

    Inherits from BaseException for the same reason as FinalAnswerSignal.
    """
