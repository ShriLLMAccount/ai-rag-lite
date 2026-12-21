"""Inference provider registry."""

from __future__ import annotations

from app.config import AppConfig
from app.providers.base import InferenceProvider, ProviderStatus
from app.providers.gemini import GeminiProvider
from app.providers.mock import MockProvider


class ProviderRegistry:
    """Holds configured inference providers and exposes safe status metadata."""

    def __init__(self, providers: dict[str, InferenceProvider]) -> None:
        self._providers = dict(providers)

    def get(self, name: str) -> InferenceProvider | None:
        return self._providers.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(self._providers.keys())

    def statuses(self) -> list[ProviderStatus]:
        return [provider.status() for provider in self._providers.values()]


def build_default_registry(config: AppConfig) -> ProviderRegistry:
    return ProviderRegistry(
        {
            "mock": MockProvider(),
            "gemini": GeminiProvider(
                api_key=config.gemini_api_key,
                model=config.gemini_model,
                max_response_bytes=config.max_provider_response_bytes,
            ),
        }
    )
