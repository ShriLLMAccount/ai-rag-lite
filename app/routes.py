"""HTTP and JSON API routes for ai-rag-lite."""

from __future__ import annotations

import re
import sqlite3
from collections import deque
from dataclasses import asdict
from typing import Any

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from app.auth import (
    SESSION_COOKIE_NAME,
    authenticate_user,
    clear_session_cookie,
    create_session,
    csrf_required,
    delete_session,
    is_login_throttled,
    login_required,
    owner_exists,
    record_login_attempt,
    set_session_cookie,
)
from app.config import APP_NAME, APP_VERSION, MAX_ALLOWED_OUTPUT_TOKENS
from app.database import get_all_preferences, set_preference, utc_now_iso
from app.providers.base import InferenceRequest, ProviderError
from app.services.context_builder import build_rag_context
from app.services.conversations import (
    ConversationNotFoundError,
    SourceConflictError,
    add_message,
    count_messages,
    create_conversation,
    delete_conversation,
    get_conversation,
    get_messages,
    list_conversations,
    maybe_update_title_from_question,
)
from app.services.documents import (
    DocumentValidationError,
    delete_document,
    get_document_summary,
    ingest_document,
    list_documents,
)
from app.services.preview_store import PreviewRecord, PreviewStore
from app.services.retrieval import RetrievedChunk, retrieve_chunks, revalidate_chunks

main_bp = Blueprint("main", __name__)
_CITATION_RE = re.compile(r"\[(S\d+)\]")


def _serialize_message(msg) -> dict:
    return {
        "id": msg.id,
        "conversation_id": msg.conversation_id,
        "role": msg.role,
        "mode": msg.mode,
        "content": msg.content,
        "provider": msg.provider,
        "model": msg.model,
        "created_at": msg.created_at,
        "sources": [asdict(src) for src in msg.sources],
    }


def _serialize_chunk(chunk) -> dict:
    return {
        "source_label": chunk.source_label,
        "document_id": chunk.document_id,
        "document_title": chunk.document_title,
        "chunk_id": chunk.chunk_id,
        "chunk_index": chunk.chunk_index,
        "excerpt": chunk.excerpt,
        "rank_score": chunk.rank_score,
    }


def _parse_int_opt(value, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return default
    try:
        return int(value)
    except (ValueError, TypeError):
        return default


def _parse_int_strict(value: Any, name: str) -> tuple[int | None, str | None]:
    if value is None or value == "":
        return None, None
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None, f"{name} must be a positive integer."
    try:
        val = int(value)
        if not 0 < val <= 2**63 - 1:
            return None, f"{name} must be a positive integer."
        return val, None
    except (ValueError, TypeError):
        return None, f"{name} must be a positive integer."


def _get_json_body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@main_bp.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@main_bp.route("/login", methods=["GET", "POST"])
def login():
    if g.get("session") is not None:
        return redirect(url_for("main.index"))

    conn: sqlite3.Connection = g.db
    has_owner = owner_exists(conn)
    error: str | None = None

    if request.method == "POST":
        if not has_owner:
            error = "No owner account is initialized. Run scripts/init_owner.py first."
        else:
            remote_addr = request.remote_addr or "local"
            if is_login_throttled(conn, remote_addr):
                error = "Too many failed login attempts. Please wait a few minutes and try again."
                return render_template("login.html", error=error, has_owner=has_owner, app_name=APP_NAME), 429

            username = (request.form.get("username") or "").strip()
            password = request.form.get("password") or ""
            user_id = authenticate_user(conn, username, password)
            if user_id is None:
                record_login_attempt(conn, remote_addr, succeeded=False)
                error = "Invalid username or password."
                return render_template("login.html", error=error, has_owner=has_owner, app_name=APP_NAME), 401

            record_login_attempt(conn, remote_addr, succeeded=True)
            cfg = current_app.config["APP_CONFIG"]
            raw_token, _session = create_session(conn, user_id, cfg.session_ttl_seconds)
            resp = redirect(url_for("main.index"))
            return set_session_cookie(resp, raw_token)

    return render_template("login.html", error=error, has_owner=has_owner, app_name=APP_NAME)


@main_bp.route("/logout", methods=["POST"])
@login_required
@csrf_required
def logout():
    conn: sqlite3.Connection = g.db
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    delete_session(conn, raw_token)
    resp = redirect(url_for("main.login"))
    return clear_session_cookie(resp)


@main_bp.route("/", methods=["GET"])
@login_required
def index():
    conn: sqlite3.Connection = g.db
    session = g.session
    cfg = current_app.config["APP_CONFIG"]
    prefs = get_all_preferences(conn)
    registry = current_app.extensions["provider_registry"]
    conversations = list_conversations(conn, session.user_id)
    documents = list_documents(conn)

    active_conv_id = _parse_int_opt(request.args.get("conversation_id"))
    active_conv = None
    messages = []
    total_messages = 0
    omitted_messages = 0
    if active_conv_id is not None:
        active_conv = get_conversation(conn, session.user_id, active_conv_id)
    if active_conv is None and conversations:
        active_conv = conversations[0]
    if active_conv is not None:
        messages = get_messages(conn, session.user_id, active_conv.id)
        total_messages = count_messages(conn, session.user_id, active_conv.id)
        omitted_messages = max(0, total_messages - len(messages))

    selected_provider_name = prefs.get("provider", "mock")
    provider_statuses = registry.statuses()
    selected_status = next(
        (s for s in provider_statuses if s.name == selected_provider_name),
        provider_statuses[0] if provider_statuses else None,
    )

    return render_template(
        "index.html",
        app_name=APP_NAME,
        app_version=APP_VERSION,
        username=session.username,
        csrf_token=session.csrf_token,
        conversations=conversations,
        active_conv=active_conv,
        messages=messages,
        total_messages=total_messages,
        omitted_messages=omitted_messages,
        documents=documents,
        prefs=prefs,
        provider_statuses=provider_statuses,
        selected_status=selected_status,
        max_question_chars=cfg.max_question_chars,
        max_upload_kib=cfg.max_upload_bytes // 1024,
    )


@main_bp.route("/settings", methods=["GET"])
@login_required
def settings():
    conn: sqlite3.Connection = g.db
    session = g.session
    cfg = current_app.config["APP_CONFIG"]
    prefs = get_all_preferences(conn)
    registry = current_app.extensions["provider_registry"]
    return render_template(
        "settings.html",
        app_name=APP_NAME,
        app_version=APP_VERSION,
        username=session.username,
        csrf_token=session.csrf_token,
        prefs=prefs,
        provider_statuses=registry.statuses(),
        max_top_k=cfg.max_top_k,
        max_allowed_output_tokens=MAX_ALLOWED_OUTPUT_TOKENS,
        chunk_size=cfg.chunk_size,
        chunk_overlap=cfg.chunk_overlap,
        max_context_chars=cfg.max_context_chars,
        max_question_chars=cfg.max_question_chars,
        max_upload_kib=cfg.max_upload_bytes // 1024,
        data_dir_configured=str(cfg.data_dir),
    )


@main_bp.route("/api/conversations", methods=["GET"])
@login_required
def api_list_conversations():
    convs = list_conversations(g.db, g.session.user_id)
    return jsonify({"conversations": [asdict(c) for c in convs]})


@main_bp.route("/api/conversations", methods=["POST"])
@login_required
@csrf_required
def api_create_conversation():
    data = _get_json_body()
    title = str(data.get("title") or "New conversation").strip()[:120] or "New conversation"
    conv = create_conversation(g.db, g.session.user_id, title=title)
    return jsonify({"conversation": asdict(conv)}), 201


@main_bp.route("/api/conversations/<int:conv_id>", methods=["GET"])
@login_required
def api_get_conversation(conv_id: int):
    conv = get_conversation(g.db, g.session.user_id, conv_id)
    if conv is None:
        return jsonify({"error": "Conversation not found."}), 404
    msgs = get_messages(g.db, g.session.user_id, conv_id)
    total_messages = count_messages(g.db, g.session.user_id, conv_id)
    omitted_messages = max(0, total_messages - len(msgs))
    return jsonify({
        "conversation": asdict(conv),
        "messages": [_serialize_message(m) for m in msgs],
        "total_messages": total_messages,
        "omitted_messages": omitted_messages,
    })


@main_bp.route("/api/conversations/<int:conv_id>", methods=["DELETE"])
@login_required
@csrf_required
def api_delete_conversation(conv_id: int):
    deleted = delete_conversation(g.db, g.session.user_id, conv_id)
    if not deleted:
        return jsonify({"error": "Conversation not found."}), 404
    return jsonify({"deleted": True})


@main_bp.route("/api/documents", methods=["GET"])
@login_required
def api_list_documents():
    docs = list_documents(g.db)
    return jsonify({"documents": [asdict(d) for d in docs]})


@main_bp.route("/api/documents", methods=["POST"])
@login_required
@csrf_required
def api_upload_document():
    cfg = current_app.config["APP_CONFIG"]
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "Please select a .txt or .md file to upload."}), 400

    title = (request.form.get("title") or "").strip() or None
    raw_bytes = uploaded.read(cfg.max_upload_bytes + 1)
    try:
        doc = ingest_document(
            g.db,
            filename=uploaded.filename,
            raw_bytes=raw_bytes,
            title=title,
            chunk_size=cfg.chunk_size,
            chunk_overlap=cfg.chunk_overlap,
            max_upload_bytes=cfg.max_upload_bytes,
        )
    except DocumentValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    except sqlite3.Error:
        return jsonify({"error": "Database error while storing document."}), 500

    return jsonify({"document": asdict(doc)}), 201


@main_bp.route("/api/documents/<int:doc_id>", methods=["DELETE"])
@login_required
@csrf_required
def api_delete_document(doc_id: int):
    try:
        deleted = delete_document(g.db, doc_id)
    except sqlite3.Error:
        return jsonify({"error": "Database error while deleting document."}), 500
    if not deleted:
        return jsonify({"error": "Document not found."}), 404
    return jsonify({"deleted": True})


@main_bp.route("/api/search", methods=["POST"])
@login_required
@csrf_required
def api_search():
    """Run offline FTS5 + BM25 search and persist question + retrieved sources."""
    conn: sqlite3.Connection = g.db
    session = g.session
    cfg = current_app.config["APP_CONFIG"]
    data = _get_json_body()

    question = str(data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Please enter a question."}), 400
    if len(question) > cfg.max_question_chars:
        return jsonify({"error": f"Question exceeds the maximum length of {cfg.max_question_chars} characters."}), 400

    conv_id, conv_err = _parse_int_strict(data.get("conversation_id"), "conversation_id")
    if conv_err:
        return jsonify({"error": conv_err}), 400

    if conv_id is not None:
        conv = get_conversation(conn, session.user_id, conv_id)
        if conv is None:
            return jsonify({"error": "Conversation not found."}), 404

    document_id, doc_err = _parse_int_strict(data.get("document_id"), "document_id")
    if doc_err:
        return jsonify({"error": doc_err}), 400

    if document_id is not None and get_document_summary(conn, document_id) is None:
        return jsonify({"error": "Selected document no longer exists."}), 404

    prefs = get_all_preferences(conn)
    pref_top_k = _parse_int_opt(prefs.get("top_k"), cfg.default_top_k) or cfg.default_top_k
    req_top_k = _parse_int_opt(data.get("top_k"), pref_top_k) or pref_top_k
    top_k = max(1, min(req_top_k, cfg.max_top_k))

    chunks = retrieve_chunks(conn, question, top_k=top_k, document_id=document_id)
    if chunks:
        offline_text = (
            f"Offline search found {len(chunks)} matching excerpt"
            f"{'s' if len(chunks) != 1 else ''}. "
            "Review the retrieved sources below, or preview and confirm AI generation if desired."
        )
    else:
        offline_text = (
            "No relevant document excerpts were found for this question. "
            "Try different keywords or upload relevant .txt/.md documents."
        )

    try:
        # Retrieve without holding the writer lock, then validate and save together.
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if document_id is not None and get_document_summary(conn, document_id) is None:
                raise SourceConflictError("Selected document was deleted during search.")
            if conv_id is None:
                conv_id = create_conversation(conn, session.user_id).id
            maybe_update_title_from_question(conn, session.user_id, conv_id, question)
            add_message(
                conn,
                user_id=session.user_id,
                conversation_id=conv_id,
                role="user",
                mode="question",
                content=question,
            )

            assistant_msg_id = add_message(
                conn,
                user_id=session.user_id,
                conversation_id=conv_id,
                role="assistant",
                mode="offline_search",
                content=offline_text,
                sources=chunks,
                verify_sources=True,
            )

            updated_conv = get_conversation(conn, session.user_id, conv_id)
    except ConversationNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except SourceConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except sqlite3.Error:
        return jsonify({"error": "Could not save the search. Please retry."}), 500

    return jsonify({
        "conversation": asdict(updated_conv) if updated_conv else None,
        "message_id": assistant_msg_id,
        "mode": "offline_search",
        "content": offline_text,
        "sources": [_serialize_chunk(c) for c in chunks],
    })


@main_bp.route("/api/inference/preview", methods=["POST"])
@login_required
@csrf_required
def api_inference_preview():
    """Build and store an opaque preview for a bounded inference request."""
    conn: sqlite3.Connection = g.db
    session = g.session
    cfg = current_app.config["APP_CONFIG"]
    registry = current_app.extensions["provider_registry"]
    preview_store: PreviewStore = current_app.extensions["preview_store"]
    prefs = get_all_preferences(conn)
    data = _get_json_body()

    question = str(data.get("question") or "").strip()
    if not question:
        return jsonify({"error": "Question is required."}), 400
    if len(question) > cfg.max_question_chars:
        return jsonify({"error": f"Question exceeds the maximum length of {cfg.max_question_chars} characters."}), 400

    conv_id, conv_err = _parse_int_strict(data.get("conversation_id"), "conversation_id")
    if conv_err:
        return jsonify({"error": conv_err}), 400
    if conv_id is None:
        return jsonify({"error": "conversation_id is required."}), 400
    conv = get_conversation(conn, session.user_id, conv_id)
    if conv is None:
        return jsonify({"error": "Conversation not found."}), 404

    provider_name = str(data.get("provider") or prefs.get("provider") or "mock").strip()
    provider = registry.get(provider_name)
    if provider is None:
        return jsonify({"error": "Selected provider is not recognized."}), 400

    p_status = provider.status()
    external_enabled = prefs.get("external_inference_enabled") == "1"
    if p_status.is_external and not external_enabled:
        return jsonify({
            "error": (
                "External inference is currently disabled. "
                "Enable it in Settings before sending requests to an external provider."
            )
        }), 403
    if not p_status.configured:
        return jsonify({"error": p_status.note}), 400

    raw_chunk_ids = data.get("chunk_ids")
    if not raw_chunk_ids or not isinstance(raw_chunk_ids, list) or len(raw_chunk_ids) == 0:
        return jsonify({"error": "No supporting evidence provided. Generation requires valid source excerpts."}), 400

    clean_chunk_ids: list[int] = []
    for cid in raw_chunk_ids:
        if isinstance(cid, bool) or not isinstance(cid, int) or cid <= 0:
            return jsonify({"error": "Invalid chunk ID in request."}), 400
        clean_chunk_ids.append(cid)

    if len(set(clean_chunk_ids)) != len(clean_chunk_ids):
        return jsonify({"error": "Duplicate chunk IDs provided."}), 400

    if len(clean_chunk_ids) > cfg.max_top_k:
        return jsonify({"error": f"Too many chunk IDs provided (maximum is {cfg.max_top_k})."}), 400

    placeholders = ",".join("?" for _ in clean_chunk_ids)
    rows = conn.execute(
        f"""
        SELECT dc.id AS chunk_id, dc.document_id AS document_id,
               d.title AS document_title, dc.chunk_index AS chunk_index,
               dc.content AS content
        FROM document_chunks dc
        JOIN documents d ON d.id = dc.document_id
        WHERE dc.id IN ({placeholders})
        """,
        tuple(clean_chunk_ids),
    ).fetchall()
    found_by_id = {int(r["chunk_id"]): r for r in rows}

    if len(found_by_id) != len(clean_chunk_ids):
        return jsonify({"error": "One or more requested chunk IDs do not exist."}), 400

    revalidated: list[RetrievedChunk] = []
    for idx, cid in enumerate(clean_chunk_ids, start=1):
        r = found_by_id[cid]
        revalidated.append(
            RetrievedChunk(
                source_label=f"S{idx}",
                document_id=int(r["document_id"]),
                document_title=str(r["document_title"]),
                chunk_id=int(r["chunk_id"]),
                chunk_index=int(r["chunk_index"]),
                excerpt=str(r["content"]),
                rank_score=0.0,
            )
        )

    try:
        context = build_rag_context(
            question,
            revalidated,
            max_question_chars=cfg.max_question_chars,
            max_context_chars=cfg.max_context_chars,
            max_chunks=cfg.max_top_k,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not context.excerpts or context.evidence_char_count == 0:
        return jsonify({"error": "No valid evidence could be extracted from the specified chunks."}), 400

    max_tokens = _parse_int_opt(prefs.get("max_output_tokens"), cfg.max_output_tokens) or cfg.max_output_tokens
    max_tokens = max(32, min(max_tokens, MAX_ALLOWED_OUTPUT_TOKENS))

    record = preview_store.create(
        token_hash=session.token_hash,
        user_id=session.user_id,
        conversation_id=conv.id,
        provider=p_status.name,
        model=p_status.model,
        is_external=p_status.is_external,
        question=context.question,
        chunk_ids=tuple(c.chunk_id for c in revalidated),
        document_ids=tuple(c.document_id for c in revalidated),
        source_labels=tuple(c.source_label for c in revalidated),
        evidence_texts=tuple(c.excerpt for c in revalidated),
        system_instruction=context.system_instruction,
        max_output_tokens=max_tokens,
    )

    return jsonify({
        "preview": {
            "preview_id": record.preview_id,
            "provider": record.provider,
            "provider_display_name": p_status.display_name,
            "model": record.model,
            "is_external": record.is_external,
            "conversation_id": record.conversation_id,
            "question": record.question,
            "system_instruction": record.system_instruction,
            "excerpts": [
                {
                    "source_label": ex.source_label,
                    "chunk_id": ex.chunk_id,
                    "excerpt": ex.excerpt,
                }
                for ex in context.excerpts
            ],
            "evidence_char_count": context.evidence_char_count,
            "expires_in_seconds": 300,
        }
    })


@main_bp.route("/api/inference/confirm", methods=["POST"])
@login_required
@csrf_required
def api_inference_confirm():
    """Execute a user-confirmed inference request bound to a single-use preview."""
    conn: sqlite3.Connection = g.db
    session = g.session
    cfg = current_app.config["APP_CONFIG"]
    registry = current_app.extensions["provider_registry"]
    preview_store: PreviewStore = current_app.extensions["preview_store"]
    prefs = get_all_preferences(conn)
    data = _get_json_body()

    if data.get("confirmed") is not True:
        return jsonify({"error": "Explicit confirmation is required before running inference."}), 400

    # Enforce external-inference policy even before checking preview_id when an external provider is specified.
    requested_provider_name = str(data.get("provider") or "").strip()
    if requested_provider_name:
        req_provider = registry.get(requested_provider_name)
        if req_provider is not None and req_provider.status().is_external:
            if prefs.get("external_inference_enabled") != "1":
                return jsonify({
                    "error": (
                        "External inference is currently disabled. "
                        "Enable it in Settings before sending requests to an external provider."
                    )
                }), 403

    preview_id = str(data.get("preview_id") or "").strip()
    if not preview_id:
        return jsonify({"error": "Preview ID is required. Preview the request before confirming."}), 400

    record, claim_status, claim_error = preview_store.claim(preview_id, session.token_hash)
    if record is None:
        return jsonify({"error": claim_error}), claim_status

    if record.user_id != session.user_id:
        return jsonify({"error": "Preview belongs to a different user."}), 403

    if requested_provider_name and requested_provider_name != record.provider:
        return jsonify({
            "error": (
                "Confirmed provider does not match the previewed provider. "
                "Generate a fresh preview before confirming."
            )
        }), 409

    current_provider_name = prefs.get("provider", "mock")
    if current_provider_name != record.provider:
        return jsonify({
            "error": (
                "Inference provider setting changed after preview. "
                "Generate a fresh preview before confirming."
            )
        }), 409

    current_max_tokens = _parse_int_opt(prefs.get("max_output_tokens"), cfg.max_output_tokens) or cfg.max_output_tokens
    current_max_tokens = max(32, min(current_max_tokens, MAX_ALLOWED_OUTPUT_TOKENS))
    if current_max_tokens != record.max_output_tokens:
        return jsonify({
            "error": (
                "Output token limit setting changed after preview. "
                "Generate a fresh preview before confirming."
            )
        }), 409

    conv_id = record.conversation_id
    if get_conversation(conn, session.user_id, conv_id) is None:
        return jsonify({"error": "Conversation not found."}), 404

    provider = registry.get(record.provider)
    if provider is None:
        return jsonify({"error": "Selected provider is not recognized."}), 400

    p_status = provider.status()
    external_enabled = prefs.get("external_inference_enabled") == "1"
    if p_status.is_external and not external_enabled:
        return jsonify({
            "error": (
                "External inference is currently disabled. "
                "Enable it in Settings before sending requests to an external provider."
            )
        }), 403
    if not p_status.configured:
        return jsonify({"error": p_status.note}), 400

    request_id = str(data.get("request_id") or "").strip()[:128]
    if request_id:
        dedup_lock = current_app.extensions["recent_request_ids_lock"]
        recent_ids: deque[str] = current_app.extensions["recent_request_ids"]
        with dedup_lock:
            if request_id in recent_ids:
                return jsonify({"error": "Duplicate submission ignored."}), 409

    # Revalidate every previewed chunk and verify exact content & document identity.
    chunk_ids = list(record.chunk_ids)
    if not chunk_ids:
        return jsonify({"error": "No supporting evidence provided. Generation requires valid source excerpts."}), 400

    placeholders = ",".join("?" for _ in chunk_ids)
    rows = conn.execute(
        f"""
        SELECT dc.id AS chunk_id, dc.document_id AS document_id,
               d.title AS document_title, dc.chunk_index AS chunk_index,
               dc.content AS content
        FROM document_chunks dc
        JOIN documents d ON d.id = dc.document_id
        WHERE dc.id IN ({placeholders})
        """,
        tuple(chunk_ids),
    ).fetchall()
    found_by_id = {int(r["chunk_id"]): r for r in rows}

    if len(found_by_id) != len(chunk_ids):
        return jsonify({
            "error": "One or more previewed source excerpts have been deleted. Run a fresh search and preview before generating an answer."
        }), 409

    revalidated: list[RetrievedChunk] = []
    for idx, cid in enumerate(chunk_ids):
        r = found_by_id[cid]
        if int(r["document_id"]) != record.document_ids[idx] or str(r["content"]) != record.evidence_texts[idx]:
            return jsonify({
                "error": "One or more previewed source excerpts have changed since preview. Generate a fresh preview before confirming."
            }), 409
        revalidated.append(
            RetrievedChunk(
                source_label=record.source_labels[idx],
                document_id=int(r["document_id"]),
                document_title=str(r["document_title"]),
                chunk_id=int(r["chunk_id"]),
                chunk_index=int(r["chunk_index"]),
                excerpt=str(r["content"]),
                rank_score=0.0,
            )
        )

    try:
        context = build_rag_context(
            record.question,
            revalidated,
            max_question_chars=cfg.max_question_chars,
            max_context_chars=cfg.max_context_chars,
            max_chunks=cfg.max_top_k,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    max_tokens = max(32, min(int(record.max_output_tokens), MAX_ALLOWED_OUTPUT_TOKENS))

    inf_lock = current_app.extensions["inference_lock"]
    if not inf_lock.acquire(blocking=False):
        return jsonify({"error": "Another inference request is already in progress. Please wait."}), 409

    try:
        if request_id:
            dedup_lock = current_app.extensions["recent_request_ids_lock"]
            recent_ids = current_app.extensions["recent_request_ids"]
            with dedup_lock:
                if request_id in recent_ids:
                    return jsonify({"error": "Duplicate submission ignored."}), 409
                recent_ids.append(request_id)

        response = provider.generate(
            InferenceRequest(
                context=context,
                max_output_tokens=max_tokens,
                timeout_seconds=cfg.inference_timeout_seconds,
            )
        )
    except ProviderError as exc:
        err_msg = exc.user_message
        try:
            add_message(
                conn,
                user_id=session.user_id,
                conversation_id=conv_id,
                role="assistant",
                mode="error",
                content=err_msg,
                provider=p_status.name,
                model=p_status.model,
            )
        except ConversationNotFoundError:
            return jsonify({
                "error": "Conversation was deleted while generating the answer. The result was discarded."
            }), 404
        return jsonify({"error": err_msg}), 502
    finally:
        inf_lock.release()

    allowed_labels = set(record.source_labels)
    raw_cited = tuple(dict.fromkeys(_CITATION_RE.findall(response.text)))
    unsupported_citations = [lbl for lbl in raw_cited if lbl not in allowed_labels]
    answer_text = response.text

    warnings: list[str] = []
    truncation_warning = ""
    if response.truncated:
        trunc_reason = response.finish_reason or "MAX_TOKENS"
        truncation_warning = (
            f"Warning: This response was truncated ({trunc_reason}) and may be incomplete. "
            "Consider increasing max_output_tokens in Settings or narrowing your question."
        )
        warnings.append(truncation_warning)

    citation_warning = ""
    if unsupported_citations:
        joined = ", ".join(f"[{lbl}]" for lbl in unsupported_citations)
        citation_warning = f"Warning: This response contains unsupported citation label(s): {joined}."
        warnings.append(citation_warning)

    if warnings:
        warning_block = "\n\n" + "\n".join(f"[{w}]" for w in warnings)
        answer_text = f"{answer_text}{warning_block}"

    try:
        msg_id = add_message(
            conn,
            user_id=session.user_id,
            conversation_id=conv_id,
            role="assistant",
            mode="ai_answer",
            content=answer_text,
            provider=response.provider,
            model=response.model,
            sources=revalidated,
            verify_sources=True,
        )
    except ConversationNotFoundError:
        return jsonify({
            "error": "Conversation was deleted while generating the answer. The result was discarded."
        }), 404
    except SourceConflictError as exc:
        return jsonify({"error": str(exc)}), 409

    payload: dict = {
        "message_id": msg_id,
        "mode": "ai_answer",
        "content": answer_text,
        "provider": response.provider,
        "model": response.model,
        "cited_labels": [lbl for lbl in raw_cited if lbl in allowed_labels],
        "unsupported_citations": unsupported_citations,
        "truncated": bool(response.truncated),
        "sources": [_serialize_chunk(c) for c in revalidated],
    }
    if response.finish_reason:
        payload["finish_reason"] = response.finish_reason
    if truncation_warning:
        payload["truncation_warning"] = truncation_warning
    if citation_warning:
        payload["citation_warning"] = citation_warning
    return jsonify(payload)


@main_bp.route("/api/settings", methods=["POST"])
@login_required
@csrf_required
def api_update_settings():
    conn: sqlite3.Connection = g.db
    cfg = current_app.config["APP_CONFIG"]
    registry = current_app.extensions["provider_registry"]
    data = _get_json_body()

    updates: dict[str, str] = {}

    if "external_inference_enabled" in data:
        raw_ext = data["external_inference_enabled"]
        if not isinstance(raw_ext, bool):
            return jsonify({"error": "external_inference_enabled must be a JSON boolean (true or false)."}), 400
        updates["external_inference_enabled"] = "1" if raw_ext else "0"

    if "provider" in data:
        raw_provider = data["provider"]
        if not isinstance(raw_provider, str) or not raw_provider.strip():
            return jsonify({"error": "Invalid inference provider."}), 400
        provider_name = raw_provider.strip()
        if registry.get(provider_name) is None:
            return jsonify({"error": "Invalid inference provider."}), 400
        updates["provider"] = provider_name

    if "top_k" in data:
        val = data["top_k"]
        if isinstance(val, bool) or not isinstance(val, int):
            return jsonify({"error": f"top_k must be an integer between 1 and {cfg.max_top_k}."}), 400
        if val < 1 or val > cfg.max_top_k:
            return jsonify({"error": f"top_k must be between 1 and {cfg.max_top_k}."}), 400
        updates["top_k"] = str(val)

    if "max_output_tokens" in data:
        val = data["max_output_tokens"]
        if isinstance(val, bool) or not isinstance(val, int):
            return jsonify({"error": f"max_output_tokens must be an integer between 32 and {MAX_ALLOWED_OUTPUT_TOKENS}."}), 400
        if val < 32 or val > MAX_ALLOWED_OUTPUT_TOKENS:
            return jsonify({"error": f"max_output_tokens must be between 32 and {MAX_ALLOWED_OUTPUT_TOKENS}."}), 400
        updates["max_output_tokens"] = str(val)

    if "theme" in data:
        raw_theme = data["theme"]
        if not isinstance(raw_theme, str):
            return jsonify({"error": "Theme must be 'light' or 'dark'."}), 400
        theme = raw_theme.strip().lower()
        if theme not in ("light", "dark"):
            return jsonify({"error": "Theme must be 'light' or 'dark'."}), 400
        updates["theme"] = theme

    if not updates:
        return jsonify({"preferences": get_all_preferences(conn)})

    now = utc_now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        for k, v in updates.items():
            conn.execute(
                """
                INSERT INTO preferences(key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (k, v, now),
            )
        conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return jsonify({"error": "Database error while updating preferences."}), 500

    return jsonify({"preferences": get_all_preferences(conn)})
