"""Thread-safe, bounded, expiring in-memory preview store for RAG inference."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class PreviewRecord:
    preview_id: str
    token_hash: str
    user_id: int
    conversation_id: int
    provider: str
    model: str
    is_external: bool
    question: str
    chunk_ids: tuple[int, ...]
    document_ids: tuple[int, ...]
    source_labels: tuple[str, ...]
    evidence_texts: tuple[str, ...]
    system_instruction: str
    max_output_tokens: int
    created_at: float
    expires_at: float
    turns: tuple[tuple[int, str], ...] = ()
    scope_mode: str = "all"
    scope_document_ids: tuple[int, ...] | None = None


class PreviewStore:
    """Thread-safe, bounded in-memory store for short-lived inference previews."""

    def __init__(self, max_entries: int = 512, default_ttl_seconds: float = 300.0) -> None:
        self._max_entries = max_entries
        self._default_ttl_seconds = default_ttl_seconds
        self._lock = threading.Lock()
        self._previews: dict[str, PreviewRecord] = {}
        self._consumed: dict[str, float] = {}  # preview_id -> consumed_at timestamp

    def _prune(self, now: float) -> None:
        """Remove expired previews and old consumed markers. Must be called under lock."""
        expired_ids = [pid for pid, rec in self._previews.items() if rec.expires_at <= now]
        for pid in expired_ids:
            del self._previews[pid]

        cutoff = now - (self._default_ttl_seconds * 2)
        expired_consumed = [pid for pid, ts in self._consumed.items() if ts < cutoff]
        for pid in expired_consumed:
            del self._consumed[pid]

    def create(
        self,
        *,
        token_hash: str,
        user_id: int,
        conversation_id: int,
        provider: str,
        model: str,
        is_external: bool,
        question: str,
        chunk_ids: tuple[int, ...],
        document_ids: tuple[int, ...],
        source_labels: tuple[str, ...],
        evidence_texts: tuple[str, ...],
        system_instruction: str,
        max_output_tokens: int,
        ttl_seconds: float | None = None,
        turns: tuple[tuple[int, str], ...] = (),
        scope_mode: str = "all",
        scope_document_ids: tuple[int, ...] | None = None,
    ) -> PreviewRecord:
        """Create and store a new opaque preview record."""
        now = time.time()
        ttl = ttl_seconds if ttl_seconds is not None else self._default_ttl_seconds
        expires_at = now + ttl
        preview_id = secrets.token_urlsafe(32)

        record = PreviewRecord(
            preview_id=preview_id,
            token_hash=token_hash,
            user_id=user_id,
            conversation_id=conversation_id,
            provider=provider,
            model=model,
            is_external=is_external,
            question=question,
            chunk_ids=chunk_ids,
            document_ids=document_ids,
            source_labels=source_labels,
            evidence_texts=evidence_texts,
            system_instruction=system_instruction,
            max_output_tokens=max_output_tokens,
            created_at=now,
            expires_at=expires_at,
            turns=turns,
            scope_mode=scope_mode,
            scope_document_ids=scope_document_ids,
        )

        with self._lock:
            self._prune(now)
            if len(self._previews) >= self._max_entries:
                # Evict the oldest entry
                oldest_id = min(self._previews, key=lambda k: self._previews[k].created_at)
                del self._previews[oldest_id]
            self._previews[preview_id] = record

        return record

    def claim(
        self,
        preview_id: str,
        session_token_hash: str,
    ) -> tuple[PreviewRecord | None, int, str]:
        """Atomically validate and claim a preview for single-use inference.

        Returns (record, status_code, error_message).
        On success: (record, 200, "").
        """
        now = time.time()
        with self._lock:
            if preview_id in self._consumed:
                self._prune(now)
                return None, 409, "This preview has already been used. Please generate a fresh preview."

            record = self._previews.get(preview_id)
            if record is None:
                self._prune(now)
                return None, 400, "Preview not found. Please preview the request before confirming."

            if record.expires_at <= now:
                del self._previews[preview_id]
                self._prune(now)
                return None, 410, "Preview has expired. Please generate a fresh preview."

            if record.token_hash != session_token_hash:
                self._prune(now)
                return None, 403, "Preview belongs to a different session."

            # Mark as consumed atomically
            del self._previews[preview_id]
            self._consumed[preview_id] = now
            self._prune(now)
            return record, 200, ""

    def get(self, preview_id: str) -> PreviewRecord | None:
        """Inspect a preview without claiming it (e.g. for testing)."""
        now = time.time()
        with self._lock:
            self._prune(now)
            rec = self._previews.get(preview_id)
            if rec is not None and rec.expires_at > now:
                return rec
            return None

    def clear(self) -> None:
        """Clear all previews (for testing)."""
        with self._lock:
            self._previews.clear()
            self._consumed.clear()
