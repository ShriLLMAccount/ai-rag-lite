"""Local scope-preserving follow-ups and advisory lexical coverage."""
import hashlib
import re
import unicodedata

from app.services.retrieval import _STOP_WORDS, _TOKEN_RE

_SENSITIVE = re.compile(
    r"(?i)\b(?:password|passwd|token|secret|authorization|bearer|api[ _-]?key|private key)\b"
    r"|\b[A-Z_][A-Z_0-9]*\s*=|[\w-]{28,}|://[^ /]+@"
)


def scope_fingerprint(scope_mode, document_ids=None):
    """Canonical compact fingerprint for comparing retrieval scopes without duplicating ID lists."""
    if scope_mode == "all":
        return "all"
    if scope_mode != "selected":
        return None
    clean = sorted({int(i) for i in (document_ids or ()) if isinstance(i, int) and not isinstance(i, bool) and i > 0})
    digest = hashlib.sha256(",".join(str(i) for i in clean).encode("ascii")).hexdigest()
    return f"sel:{digest}"


def recent_questions(conn, conversation_id):
    """Return at most two user turns as (id, content, scope_hash). Ignore answers and metadata."""
    return [(r["id"], r["content"], r["scope_hash"]) for r in conn.execute(
        """SELECT id, content, scope_hash FROM messages WHERE conversation_id=? AND role='user'
           AND mode='question' ORDER BY id DESC LIMIT 2""", (conversation_id,)
    )]


def safe_previous(text, secrets):
    return (len(text) <= 500 and not _SENSITIVE.search(text)
            and not any(value and value in text for value in secrets))


def weak_evidence(question, hits):
    def terms(text):
        return {t.rstrip("s") for t in _TOKEN_RE.findall(unicodedata.normalize("NFC", text).lower())
                if t not in _STOP_WORDS and len(t) > 1}
    query = terms(question)
    # Use the strongest individual passage so unrelated fragments cannot add up.
    best = max((len(query & terms(hit.excerpt)) for hit in hits), default=0)
    return bool(hits) and (not best or (len(query) > 1 and best == 1) or best * 3 < len(query))
