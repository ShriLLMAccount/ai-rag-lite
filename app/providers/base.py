"""Base inference provider interface and error hierarchy."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.config import MAX_ALLOWED_OUTPUT_TOKENS, MAX_INFERENCE_TIMEOUT_SECONDS
from app.services.context_builder import BuiltContext


class ProviderError(Exception):
    """Base error for inference provider failures."""

    user_message: str = "Inference provider error."

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.user_message)
        if message:
            self.user_message = message


class ProviderConfigError(ProviderError):
    user_message = "Inference provider is not configured."


class ProviderAuthError(ProviderError):
    user_message = "Authentication with the inference provider failed. Verify your API key."


class ProviderRateLimitError(ProviderError):
    user_message = "Inference provider rate limit reached. Please wait and try again."


class ProviderTimeoutError(ProviderError):
    user_message = "Inference provider request timed out."


class ProviderNetworkError(ProviderError):
    user_message = "Unable to reach the inference provider over the network."


class ProviderResponseError(ProviderError):
    user_message = "Inference provider returned an invalid or empty response."


@dataclass(frozen=True)
class InferenceRequest:
    context: BuiltContext
    max_output_tokens: int = 512
    timeout_seconds: int = 30

    def __post_init__(self):
        if type(self.max_output_tokens) is not int or not 32 <= self.max_output_tokens <= MAX_ALLOWED_OUTPUT_TOKENS:
            raise ProviderConfigError("Invalid output token limit.")
        if type(self.timeout_seconds) is not int or not 1 <= self.timeout_seconds <= MAX_INFERENCE_TIMEOUT_SECONDS:
            raise ProviderConfigError("Invalid inference timeout.")
        if not self.context.question.strip() or not self.context.prompt_text.strip():
            raise ProviderConfigError("A question and prompt are required.")


@dataclass(frozen=True)
class InferenceResponse:
    text: str
    provider: str
    model: str
    cited_labels: tuple[str, ...] = ()
    finish_reason: str | None = None
    truncated: bool = False
    usage: dict[str, int] | None = None


@dataclass(frozen=True)
class ProviderStatus:
    name: str
    display_name: str
    is_external: bool
    configured: bool
    model: str
    note: str
    capabilities: tuple[str, ...] = ("grounded_text",)
    max_output_tokens: int = MAX_ALLOWED_OUTPUT_TOKENS


class InferenceProvider(ABC):
    """Extensible interface for RAG inference backends."""

    name: str
    display_name: str
    is_external: bool

    @abstractmethod
    def status(self) -> ProviderStatus:
        """Return safe configuration status (never include secrets)."""

    @abstractmethod
    def generate(self, request: InferenceRequest) -> InferenceResponse:
        """Generate a grounded response from a bounded RAG context."""
