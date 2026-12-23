"""Deterministic offline mock provider for testing and offline demonstrations."""

from __future__ import annotations

import re

from app.services.grounding import weak_evidence
from app.providers.base import (
    InferenceProvider,
    InferenceRequest,
    InferenceResponse,
    ProviderStatus,
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_STOP_WORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for",
        "from", "how", "in", "is", "it", "of", "on", "or", "that", "the",
        "this", "to", "was", "what", "when", "where", "which", "who", "why",
        "will", "with",
    }
)


class MockProvider(InferenceProvider):
    """Produces deterministic cited answers locally without any network access."""

    name = "mock"
    display_name = "Local Mock Provider (Testing)"
    is_external = False

    def __init__(self, model: str = "deterministic-mock-v1") -> None:
        self._model = model

    def status(self) -> ProviderStatus:
        return ProviderStatus(
            name=self.name,
            display_name=self.display_name,
            is_external=False,
            configured=True,
            model=self._model,
            note="Offline deterministic responder for testing. Performs no network calls.",
        )

    def generate(self, request: InferenceRequest) -> InferenceResponse:
        excerpts = request.context.excerpts
        if not excerpts:
            return InferenceResponse(
                text="There is not enough evidence in the retrieved documents to answer this question.",
                provider=self.name,
                model=self._model,
                cited_labels=(),
            )

        q_words = {
            w for w in _WORD_RE.findall(request.context.question.lower())
            if w not in _STOP_WORDS and len(w) > 1
        }

        best_label = excerpts[0].source_label
        best_sentence = excerpts[0].excerpt.strip().splitlines()[0].strip()
        best_score = -1

        for item in excerpts:
            for raw_sent in _SENTENCE_SPLIT_RE.split(item.excerpt):
                sent = raw_sent.strip()
                if not sent:
                    continue
                s_words = set(_WORD_RE.findall(sent.lower()))
                overlap = len(q_words & s_words)
                if overlap > best_score:
                    best_score = overlap
                    best_label = item.source_label
                    best_sentence = sent

        if len(best_sentence) > 300:
            best_sentence = best_sentence[:297].rstrip() + "..."

        prefix = ("Limited overlap. This passage may not answer the question:"
                  if weak_evidence(request.context.question, excerpts) else "Matching passage:")
        text = f"{prefix} {best_sentence} [{best_label}]"
        return InferenceResponse(
            text=text,
            provider=self.name,
            model=self._model,
            cited_labels=(best_label,),
        )
