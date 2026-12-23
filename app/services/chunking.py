"""Deterministic text chunking for plain-text and Markdown documents."""

from __future__ import annotations

from dataclasses import dataclass

from app.config import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE


@dataclass(frozen=True)
class TextChunk:
    chunk_index: int
    start_char: int
    end_char: int
    content: str


def _find_split_point(text: str, start: int, target_end: int) -> int:
    """Prefer splitting at paragraph, line, or whitespace boundaries within the window."""
    window_len = target_end - start
    min_split = start + max(1, window_len // 2)

    for sep in ("\n\n", "\n", ". ", "! ", "? ", " "):
        idx = text.rfind(sep, min_split, target_end)
        if idx != -1:
            return idx + len(sep)
    return target_end


def chunk_text(
    text: str,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[TextChunk]:
    """Split text deterministically into overlapping chunks with exact char offsets."""
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1.")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must satisfy 0 <= overlap < chunk_size.")

    if not text or not text.strip():
        return []

    total_len = len(text)
    chunks: list[TextChunk] = []
    start = 0
    chunk_index = 0

    while start < total_len:
        if total_len - start <= chunk_size:
            end = total_len
        else:
            end = _find_split_point(text, start, start + chunk_size)
            if end <= start:
                end = min(total_len, start + chunk_size)

        window = text[start:end]
        snippet = window.strip()
        if snippet:
            chunks.append(
                TextChunk(
                    chunk_index=chunk_index,
                    start_char=end - len(window.lstrip()),
                    end_char=start + len(window.rstrip()),
                    content=snippet,
                )
            )
            chunk_index += 1

        if end >= total_len:
            break

        next_start = max(start + 1, end - overlap)
        # Advance to a word boundary within the overlap, never beyond the
        # previous end. Unbroken strings retain their original overlap.
        if not text[next_start - 1].isspace():
            for pos in range(next_start, end):
                if text[pos].isspace():
                    next_start = pos
                    break
        while next_start < end and next_start < total_len and text[next_start].isspace():
            next_start += 1
        if next_start <= start:
            next_start = start + 1
        start = next_start

    return chunks
