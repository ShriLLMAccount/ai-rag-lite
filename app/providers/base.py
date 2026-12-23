"""Base inference provider interface and error hierarchy."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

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


@dataclass(frozen=True)
class InferenceResponse:
    text: str
    provider: str
    model: str
    cited_labels: tuple[str, ...] = ()
    finish_reason: str | None = None
    truncated: bool = False


@dataclass(frozen=True)
class ProviderStatus:
    name: str
    display_name: str
    is_external: bool
    configured: bool
    model: str
    note: str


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
