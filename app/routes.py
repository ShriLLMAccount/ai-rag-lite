"""HTTP and JSON API routes for ai-rag-lite."""

from __future__ import annotations

import sqlite3
from collections import deque
from dataclasses import asdict
from typing import Any

from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from app.storage import storage_status
from app.services.grounding import recent_questions, safe_previous, scope_fingerprint, weak_evidence
from app.services.citations import citation_labels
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
    get_conversation_scope,
    get_messages,
    list_conversations,
    maybe_update_title_from_question,
    set_conversation_scope,
)
from app.services.documents import (
    DocumentValidationError,
    DuplicateDocumentError,
    delete_document,
    get_document_summary,
    ingest_document,
    list_documents,
)
from app.services.folders import (
    FolderConflictError,
    FolderNotFoundError,
    FolderValidationError,
    create_folder,
    delete_folder,
    get_folder,
    get_folder_document_ids,
    list_folder_tree,
    move_documents,
    move_folder,
    rename_folder,
)
from app.services.preview_store import PreviewRecord, PreviewStore
from app.services.retrieval import RetrievedChunk, retrieve_chunks, revalidate_chunks

main_bp = Blueprint("main", __name__)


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
    if isinstance(value, str) and (not value.isascii() or not value.isdecimal() or len(value) > 19):
        return None, f"{name} must be a positive integer."
    try:
        val = int(value)
        if not 0 < val <= 2**63 - 1:
            return None, f"{name} must be a positive integer."
        return val, None
    except (ValueError, TypeError):
        return None, f"{name} must be a positive integer."


def _get_json_body() -> dict:
    try:
        data = request.get_json(silent=True)
    except RecursionError:
        abort(400)
    if not isinstance(data, dict):
        abort(400)
    for key in ("question", "provider", "title", "request_id", "preview_id", "theme"):
        if key in data:
            value = data[key]
            if not isinstance(value, str) or "\x00" in value:
                abort(400)
            try:
                value.encode("utf-8")
            except UnicodeError:
                abort(400)
    return data


@main_bp.before_request
def _check_path_ids():
    # Validate digit length before conversion, including inputs beyond
    # Python's integer-string limit and SQLite's signed rowid range.
    for key, value in (request.view_args or {}).items():
        if key in ("doc_id", "conv_id", "folder_id"):
            if not value.isascii() or not value.isdecimal() or len(value) > 19:
                abort(400)
            number = int(value)
            if not 0 < number < 2**63:
                abort(400)
            request.view_args[key] = number


def _parse_doc_id_list(raw_ids: Any, *, field_name: str = "document_ids") -> tuple[list[int] | None, str | None]:
    """Strictly validate and deduplicate a list of positive integer document IDs."""
    if not isinstance(raw_ids, list):
        return None, f"{field_name} must be a list of positive integers."
    if len(raw_ids) > 10000:
        return None, f"Too many IDs in {field_name}."
    clean: list[int] = []
    seen: set[int] = set()
    for item in raw_ids:
        if isinstance(item, bool) or not isinstance(item, int) or not 0 < item < 2**63:
            return None, f"Invalid ID in {field_name}."
        if item not in seen:
            seen.add(item)
            clean.append(item)
    return clean, None


def _existing_doc_ids(conn: sqlite3.Connection, ids: list[int]) -> set[int]:
    existing: set[int] = set()
    for i in range(0, len(ids), 500):
        batch = ids[i : i + 500]
        placeholders = ",".join("?" for _ in batch)
        rows = conn.execute(
            f"SELECT id FROM documents WHERE id IN ({placeholders})",
            tuple(batch),
        ).fetchall()
        existing.update(int(r["id"]) for r in rows)
    return existing


def _parse_folder_filter() -> tuple[int | None, bool]:
    raw = request.args.get("folder_id", "").strip()
    if not raw:
        return None, False
    if raw == "root":
        return None, True
    val, err = _parse_int_strict(raw, "folder_id")
    if err or val is None:
        abort(400)
    return val, False


def _number(key, default=None, maximum=2**63 - 1):
    value, error = _parse_int_strict(request.args.get(key), key)
    if error or (value is not None and value > maximum):
        abort(400)
    return value if value is not None else default


def _library_page(documents, prefix="", size=20):
    term = request.args.get(prefix + "q", "").strip()
    if len(term) > 120 or "\x00" in term:
        abort(400)
    query = term.casefold()
    page = _number(prefix + "page", 1)
    uid = g.session.user_id
    folder_id = None
    unfiled_only = False
    if documents:
        folder_id, unfiled_only = _parse_folder_filter()
        total = g.db.execute("SELECT count(*) FROM documents").fetchone()[0]
        where = ["(? = '' OR instr(casefold(title), ?) OR instr(casefold(original_name), ?))"]
        params: list[Any] = [query, query, query]
        if unfiled_only:
            where.append("folder_id IS NULL")
        elif folder_id is not None:
            where.append("folder_id = ?")
            params.append(folder_id)
        count = g.db.execute(
            f"SELECT count(*) FROM documents WHERE {' AND '.join(where)}",
            tuple(params),
        ).fetchone()[0]
    else:
        total = g.db.execute("SELECT count(*) FROM conversations WHERE user_id=?", (uid,)).fetchone()[0]
        count = g.db.execute(
            "SELECT count(*) FROM conversations WHERE user_id=? AND instr(casefold(title), ?)",
            (uid, query),
        ).fetchone()[0] if query else total
    pages = max(1, (count + size - 1) // size)
    page = min(page, pages)
    opts: dict[str, Any] = dict(limit=size, offset=(page - 1) * size, query=query)
    if documents:
        opts["folder_id"] = folder_id
        opts["unfiled_only"] = unfiled_only
    rows = list_documents(g.db, **opts) if documents else list_conversations(g.db, uid, **opts)
    meta = dict(total=total, matches=count, page=page, pages=pages, q=term, limit=size)
    if documents:
        meta["folder_id"] = "root" if unfiled_only else folder_id
    return rows, meta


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
    conversations, chats = _library_page(False, "c")
    documents, docs = _library_page(True, "d")

    active_conv_id = _number("conversation_id")
    active_conv = None
    messages = []
    total_messages = 0
    omitted_messages = 0
    if active_conv_id is not None:
        active_conv = get_conversation(conn, session.user_id, active_conv_id)
    if active_conv is None and chats["total"]:
        latest = list_conversations(conn, session.user_id, limit=1)
        active_conv = latest[0] if latest else None
    active_scope = None
    if active_conv is not None:
        messages = get_messages(conn, session.user_id, active_conv.id)
        total_messages = count_messages(conn, session.user_id, active_conv.id)
        omitted_messages = max(0, total_messages - len(messages))
        active_scope = get_conversation_scope(conn, session.user_id, active_conv.id)
    last_q = recent_questions(conn, active_conv.id) if active_conv is not None else []
    last_question_scope_hash = last_q[0][2] if last_q else None
    if active_scope is None:
        active_scope = {
            "scope_mode": "all",
            "document_ids": None,
            "active_document_ids": None,
            "missing_count": 0,
            "total_documents": docs["total"],
        }
    current_scope_hash = scope_fingerprint(
        active_scope["scope_mode"],
        active_scope["active_document_ids"] if active_scope["scope_mode"] == "selected" else None,
    )

    folder_tree = list_folder_tree(conn)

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
        conversations=conversations, chats=chats, docs=docs,
        active_conv=active_conv,
        active_scope=active_scope,
        last_question_scope_hash=last_question_scope_hash,
        current_scope_hash=current_scope_hash,
        folder_tree=folder_tree,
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
        storage=storage_status(cfg, conn),
        timeout_seconds=cfg.inference_timeout_seconds,
        max_allowed_output_tokens=MAX_ALLOWED_OUTPUT_TOKENS,
        chunk_size=cfg.chunk_size,
        chunk_overlap=cfg.chunk_overlap,
        max_context_chars=cfg.max_context_chars,
        max_question_chars=cfg.max_question_chars,
        max_upload_kib=cfg.max_upload_bytes // 1024,
    )


@main_bp.route("/api/conversations", methods=["GET"])
@login_required
def api_list_conversations():
    convs, meta = _library_page(False, size=_number("limit", 50, 100))
    return jsonify(conversations=convs, **meta)


@main_bp.route("/api/conversations", methods=["POST"])
@login_required
@csrf_required
def api_create_conversation():
    data = _get_json_body()
    title = str(data.get("title") or "New conversation").strip()[:120] or "New conversation"
    conv = create_conversation(g.db, g.session.user_id, title=title)
    return jsonify({"conversation": asdict(conv)}), 201


@main_bp.patch("/api/conversations/<conv_id>")
@login_required
@csrf_required
def rename_conversation(conv_id):
    title = _get_json_body().get("title", "").strip()
    if not title or len(title) > 120:
        return jsonify(error="Enter a title of 1 to 120 characters."), 400
    if not g.db.execute("UPDATE conversations SET title=? WHERE id=? AND user_id=?",
                        (title, conv_id, g.session.user_id)).rowcount:
        abort(404)
    return jsonify(title=title)


@main_bp.route("/api/conversations/<conv_id>", methods=["GET"])
@login_required
def api_get_conversation(conv_id: int):
    conv = get_conversation(g.db, g.session.user_id, conv_id)
    if conv is None:
        return jsonify({"error": "Conversation not found."}), 404
    before = _number("before")
    msgs = get_messages(g.db, g.session.user_id, conv_id, before=before)
    total_messages = count_messages(g.db, g.session.user_id, conv_id)
    omitted_messages = g.db.execute(
        "SELECT count(*) FROM messages WHERE conversation_id=? AND id < ?", (conv_id, msgs[0].id)
    ).fetchone()[0] if msgs else 0
    return jsonify({
        "conversation": asdict(conv),
        "messages": [_serialize_message(m) for m in msgs],
        "total_messages": total_messages,
        "omitted_messages": omitted_messages,
    })


@main_bp.route("/api/conversations/<conv_id>", methods=["DELETE"])
@login_required
@csrf_required
def api_delete_conversation(conv_id: int):
    deleted = delete_conversation(g.db, g.session.user_id, conv_id)
    if not deleted:
        return jsonify({"error": "Conversation not found."}), 404
    return jsonify({"deleted": True})


@main_bp.route("/api/conversations/<conv_id>/scope", methods=["GET"])
@login_required
def api_get_conversation_scope(conv_id: int):
    scope = get_conversation_scope(g.db, g.session.user_id, conv_id)
    if scope is None:
        return jsonify({"error": "Conversation not found."}), 404
    return jsonify(scope)


@main_bp.route("/api/conversations/<conv_id>/scope", methods=["PUT"])
@login_required
@csrf_required
def api_set_conversation_scope(conv_id: int):
    data = _get_json_body()
    scope_mode = data.get("scope_mode")
    if scope_mode not in ("all", "selected"):
        return jsonify({"error": "scope_mode must be 'all' or 'selected'."}), 400
    clean_ids: list[int] | None = None
    if scope_mode == "selected":
        raw_ids = data.get("document_ids", [])
        clean_ids, err = _parse_doc_id_list(raw_ids)
        if err or clean_ids is None:
            return jsonify({"error": err or "Invalid document_ids."}), 400
        if clean_ids:
            existing = _existing_doc_ids(g.db, clean_ids)
            missing = [did for did in clean_ids if did not in existing]
            if missing:
                return jsonify({"error": "One or more selected documents do not exist."}), 404
    scope = set_conversation_scope(g.db, g.session.user_id, conv_id, scope_mode, clean_ids)
    if scope is None:
        return jsonify({"error": "Conversation not found."}), 404
    return jsonify(scope)


@main_bp.route("/api/folders", methods=["GET"])
@login_required
def api_list_folders():
    return jsonify(list_folder_tree(g.db))


@main_bp.route("/api/folders", methods=["POST"])
@login_required
@csrf_required
def api_create_folder():
    data = _get_json_body()
    name = data.get("name")
    raw_parent = data.get("parent_id")
    parent_id = None
    if raw_parent is not None and raw_parent != "":
        parent_id, err = _parse_int_strict(raw_parent, "parent_id")
        if err:
            return jsonify({"error": err}), 400
    try:
        folder = create_folder(g.db, name, parent_id=parent_id)
    except FolderNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except FolderConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except FolderValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"folder": asdict(folder)}), 201


@main_bp.route("/api/folders/<folder_id>", methods=["PATCH"])
@login_required
@csrf_required
def api_update_folder(folder_id: int):
    data = _get_json_body()
    folder = get_folder(g.db, folder_id)
    if folder is None:
        return jsonify({"error": "Folder not found."}), 404
    try:
        if "parent_id" in data:
            raw_parent = data["parent_id"]
            if raw_parent is None or raw_parent == "":
                new_parent_id = None
            else:
                new_parent_id, err = _parse_int_strict(raw_parent, "parent_id")
                if err:
                    return jsonify({"error": err}), 400
            folder = move_folder(g.db, folder_id, new_parent_id)
        if "name" in data:
            folder = rename_folder(g.db, folder_id, data["name"])
    except FolderNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except FolderConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    except FolderValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"folder": asdict(folder)})


@main_bp.route("/api/folders/<folder_id>", methods=["DELETE"])
@login_required
@csrf_required
def api_delete_folder(folder_id: int):
    try:
        result = delete_folder(g.db, folder_id)
    except FolderNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    except FolderConflictError as exc:
        return jsonify({"error": str(exc)}), 409
    return jsonify({"deleted": True, **result})


@main_bp.route("/api/folders/<folder_id>/document-ids", methods=["GET"])
@login_required
def api_folder_document_ids(folder_id: int):
    recursive_raw = request.args.get("recursive", "1").strip().lower()
    recursive = recursive_raw not in ("0", "false", "no")
    try:
        doc_ids = get_folder_document_ids(g.db, folder_id, recursive=recursive)
    except FolderNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"folder_id": folder_id, "recursive": recursive, "document_ids": doc_ids})


@main_bp.route("/api/documents/all-ids", methods=["GET"])
@login_required
def api_all_document_ids():
    """Return lightweight list of all document IDs and metadata for the retrieval selector."""
    term = request.args.get("q", "").strip()
    if len(term) > 120 or "\x00" in term:
        abort(400)
    query = term.casefold()
    rows = g.db.execute(
        """
        SELECT id, title, folder_id
        FROM documents
        WHERE ? = '' OR instr(casefold(title), ?) OR instr(casefold(original_name), ?)
        ORDER BY title COLLATE NOCASE ASC, id ASC
        """,
        (query, query, query),
    ).fetchall()
    return jsonify({
        "documents": [
            {
                "id": int(r["id"]),
                "title": str(r["title"]),
                "folder_id": int(r["folder_id"]) if r["folder_id"] is not None else None,
            }
            for r in rows
        ],
        "total": len(rows),
    })


@main_bp.route("/api/documents/move", methods=["POST"])
@login_required
@csrf_required
def api_move_documents():
    data = _get_json_body()
    doc_ids, err = _parse_doc_id_list(data.get("document_ids"))
    if err or not doc_ids:
        return jsonify({"error": err or "Select at least one document to move."}), 400
    raw_folder = data.get("folder_id")
    folder_id = None
    if raw_folder is not None and raw_folder != "":
        folder_id, ferr = _parse_int_strict(raw_folder, "folder_id")
        if ferr:
            return jsonify({"error": ferr}), 400
    try:
        moved = move_documents(g.db, doc_ids, folder_id)
    except FolderNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    return jsonify({"moved": moved, "folder_id": folder_id})


@main_bp.route("/api/documents/<doc_id>", methods=["PATCH"])
@login_required
@csrf_required
def api_update_document(doc_id: int):
    if get_document_summary(g.db, doc_id) is None:
        return jsonify({"error": "Document not found."}), 404
    data = _get_json_body()
    if "folder_id" not in data:
        return jsonify({"error": "No supported fields provided."}), 400
    raw_folder = data["folder_id"]
    folder_id = None
    if raw_folder is not None and raw_folder != "":
        folder_id, ferr = _parse_int_strict(raw_folder, "folder_id")
        if ferr:
            return jsonify({"error": ferr}), 400
    try:
        move_documents(g.db, [doc_id], folder_id)
    except FolderNotFoundError as exc:
        return jsonify({"error": str(exc)}), 404
    doc = get_document_summary(g.db, doc_id)
    return jsonify({"document": asdict(doc)})


@main_bp.route("/api/documents", methods=["GET"])
@login_required
def api_list_documents():
    docs, meta = _library_page(True, size=_number("limit", 100, 100))
    return jsonify(documents=docs, **meta)


@main_bp.route("/api/documents", methods=["POST"])
@login_required
@csrf_required
def api_upload_document():
    cfg = current_app.config["APP_CONFIG"]
    uploaded = request.files.get("file")
    if uploaded is None or not uploaded.filename:
        return jsonify({"error": "Please select a .txt or .md file to upload."}), 400

    title = (request.form.get("title") or "").strip() or None
    if title and ("\x00" in title or len(title) > 120):
        abort(400)
    raw_folder = (request.form.get("folder_id") or "").strip()
    folder_id = None
    if raw_folder and raw_folder != "root":
        folder_id, ferr = _parse_int_strict(raw_folder, "folder_id")
        if ferr:
            return jsonify({"error": ferr}), 400
    raw_bytes = uploaded.read(cfg.max_upload_bytes + 1)
    try:
        doc = ingest_document(
            g.db,
            filename=uploaded.filename,
            raw_bytes=raw_bytes,
            title=title,
            folder_id=folder_id,
            chunk_size=cfg.chunk_size,
            chunk_overlap=cfg.chunk_overlap,
            max_upload_bytes=cfg.max_upload_bytes,
        )
    except DuplicateDocumentError as exc:
        return jsonify(error=str(exc)), 409
    except DocumentValidationError as exc:
        return jsonify({"error": str(exc)}), 400

    return jsonify({"document": asdict(doc)}), 201


@main_bp.get("/api/documents/<doc_id>")
@login_required
def inspect_document(doc_id):
    page = _number("page", 1, 1000000)
    doc = get_document_summary(g.db, doc_id)
    if not doc:
        abort(404)
    text = g.db.execute("SELECT substr(content, ?, 4001) FROM documents WHERE id=?",
                        ((page - 1) * 4000 + 1, doc_id)).fetchone()
    if not text:
        abort(404)
    return jsonify(document=doc, text=text[0][:4000], has_more=len(text[0]) > 4000, page=page)


@main_bp.route("/api/documents/<doc_id>", methods=["DELETE"])
@login_required
@csrf_required
def api_delete_document(doc_id: int):
    data = _get_json_body() if request.is_json else {}
    purge = data.get("purge_excerpts", False)
    if not isinstance(purge, bool) or (purge and data.get("confirmed") is not True):
        abort(400)
    deleted = delete_document(g.db, doc_id, purge_excerpts=purge)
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

    # Resolve multi-document scope strictly.
    total_document_count = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
    scope_mode = "all"
    scoped_doc_ids: list[int] | None = None
    explicit_scope = False

    if "scope_mode" in data:
        if data["scope_mode"] not in ("all", "selected"):
            return jsonify({"error": "scope_mode must be 'all' or 'selected'."}), 400
        scope_mode = data["scope_mode"]
        explicit_scope = True

    if "document_ids" in data and data["document_ids"] is not None:
        parsed_ids, ids_err = _parse_doc_id_list(data["document_ids"])
        if ids_err or parsed_ids is None:
            return jsonify({"error": ids_err or "Invalid document_ids."}), 400
        scope_mode = "selected"
        scoped_doc_ids = parsed_ids
        explicit_scope = True
    elif scope_mode == "selected":
        # Explicitly selected mode without document_ids means empty selection.
        scoped_doc_ids = []
    elif document_id is not None:
        scope_mode = "selected"
        scoped_doc_ids = [document_id]
        explicit_scope = True
    elif not explicit_scope and conv_id is not None:
        saved_scope = get_conversation_scope(conn, session.user_id, conv_id)
        if saved_scope and saved_scope["scope_mode"] == "selected":
            scope_mode = "selected"
            scoped_doc_ids = saved_scope["active_document_ids"]

    if scope_mode == "selected":
        if not scoped_doc_ids:
            return jsonify({"error": "Select at least one document to search."}), 400
        existing = _existing_doc_ids(conn, scoped_doc_ids)
        if len(existing) != len(scoped_doc_ids):
            return jsonify({"error": "One or more selected documents no longer exist. Update your selection."}), 404
    elif document_id is not None and get_document_summary(conn, document_id) is None:
        return jsonify({"error": "Selected document no longer exists."}), 404

    prefs = get_all_preferences(conn)
    pref_top_k = _parse_int_opt(prefs.get("top_k"), cfg.default_top_k) or cfg.default_top_k
    req_top_k, error = _parse_int_strict(data.get("top_k"), "top_k")
    if error:
        abort(400)
    req_top_k = req_top_k or pref_top_k
    top_k = max(1, min(req_top_k, cfg.max_top_k))

    follow = data.get("follow_up", False)
    if not isinstance(follow, bool):
        abort(400)
    current_scope_hash = scope_fingerprint(
        scope_mode, scoped_doc_ids if scope_mode == "selected" else None
    )
    previous = recent_questions(conn, conv_id) if follow and conv_id else []
    if follow:
        if not previous or not safe_previous(previous[0][1], (cfg.secret_key, cfg.gemini_api_key)):
            return jsonify(error="No eligible previous question. Uncheck follow-up and restate the topic."), 400
        prev_scope_hash = previous[0][2]
        if prev_scope_hash is None or prev_scope_hash != current_scope_hash:
            return jsonify(
                error="Previous question used a different or unknown document scope. Uncheck follow-up and restate the topic."
            ), 409
    query = (previous[0][1] + " " + question)[-cfg.max_question_chars:] if follow else question
    chunks = retrieve_chunks(
        conn,
        query,
        top_k=top_k,
        document_ids=scoped_doc_ids if scope_mode == "selected" else None,
    )
    weak = weak_evidence(question, chunks)
    selected_count = len(scoped_doc_ids) if scope_mode == "selected" and scoped_doc_ids is not None else total_document_count
    contributing_count = len({c.document_id for c in chunks})
    if chunks:
        offline_text = (
            f"SQLite search found {len(chunks)} matching excerpt"
            f"{'s' if len(chunks) != 1 else ''} from {contributing_count} document"
            f"{'s' if contributing_count != 1 else ''}. "
            "Review the retrieved sources below, or preview and confirm AI generation if desired."
        )
    else:
        offline_text = (
            "No relevant document excerpts were found for this question in the selected scope. "
            "Try different keywords or adjust your document selection."
        )

    if weak:
        offline_text += " Limited keyword overlap. These excerpts may be unrelated. Try adding specific names or terms."

    try:
        # Retrieve without holding the writer lock, then validate and save together.
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if scope_mode == "selected" and scoped_doc_ids:
                existing_now = _existing_doc_ids(conn, scoped_doc_ids)
                if len(existing_now) != len(scoped_doc_ids):
                    raise SourceConflictError("One or more selected documents were deleted during search.")
            created_new_conv = False
            if conv_id is None:
                conv_id = create_conversation(conn, session.user_id).id
                created_new_conv = True
            if created_new_conv and scope_mode == "selected":
                set_conversation_scope(conn, session.user_id, conv_id, "selected", scoped_doc_ids)
            if follow and recent_questions(conn, conv_id) != previous:
                return jsonify(error="Conversation changed. Repeat your search."), 409
            maybe_update_title_from_question(conn, session.user_id, conv_id, question)
            add_message(
                conn,
                user_id=session.user_id,
                conversation_id=conv_id,
                role="user",
                mode="question",
                content=question,
                scope_hash=current_scope_hash,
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

    return jsonify({
        "conversation": asdict(updated_conv) if updated_conv else None,
        "message_id": assistant_msg_id,
        "weak_evidence": weak,
        "previous_id": previous[0][0] if follow else None,
        "mode": "offline_search",
        "content": offline_text,
        "scope_mode": scope_mode,
        "scope_hash": current_scope_hash,
        "selected_document_count": selected_count,
        "contributing_document_count": contributing_count,
        "total_document_count": total_document_count,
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

    if provider_name != prefs.get("provider", "mock"):
        return jsonify(error="Provider changed. Reload the workspace before previewing."), 409

    raw_chunk_ids = data.get("chunk_ids")
    if not raw_chunk_ids or not isinstance(raw_chunk_ids, list) or len(raw_chunk_ids) == 0:
        return jsonify({"error": "No supporting evidence provided. Generation requires valid source excerpts."}), 400

    clean_chunk_ids: list[int] = []
    for cid in raw_chunk_ids:
        if isinstance(cid, bool) or not isinstance(cid, int) or not 0 < cid < 2**63:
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

    turns = ()
    if data.get("previous_id") is not None:
        turns = tuple(recent_questions(conn, conv_id))
        if (len(turns) != 2 or turns[0][1] != question or type(data["previous_id"]) is not int
                or turns[1][0] != data["previous_id"]
                or not safe_previous(turns[1][1], (cfg.secret_key, cfg.gemini_api_key))):
            return jsonify(error="Previous question unavailable or changed. Search again."), 409

    try:
        context = build_rag_context(
            question,
            revalidated,
            max_question_chars=cfg.max_question_chars,
            max_context_chars=cfg.max_context_chars,
            max_chunks=cfg.max_top_k,
            previous=turns[1][1] if turns else "",
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if not context.excerpts or context.evidence_char_count == 0:
        return jsonify({"error": "No valid evidence could be extracted from the specified chunks."}), 400

    max_tokens = _parse_int_opt(prefs.get("max_output_tokens"), cfg.max_output_tokens) or cfg.max_output_tokens
    max_tokens = max(32, min(max_tokens, MAX_ALLOWED_OUTPUT_TOKENS))

    if max_tokens > p_status.max_output_tokens:
        return jsonify(error="Lower the output token limit for this provider."), 400
    if p_status.is_external and any(value and value in context.prompt_text
                                    for value in (cfg.secret_key, cfg.gemini_api_key)):
        return jsonify(error="A server secret was detected. Remove it before previewing."), 400

    # Enforce scope membership on previewed chunks AND consistency with saved conversation scope.
    total_document_count = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
    saved_scope = get_conversation_scope(conn, session.user_id, conv_id)
    saved_scope_mode = saved_scope["scope_mode"] if saved_scope else "all"
    saved_active_ids = (
        tuple(saved_scope["active_document_ids"])
        if saved_scope and saved_scope_mode == "selected"
        else None
    )
    saved_scope_hash = scope_fingerprint(saved_scope_mode, saved_active_ids)

    preview_scope_mode = "all"
    preview_scope_ids: tuple[int, ...] | None = None
    explicit_preview_scope = False
    if "scope_mode" in data:
        if data["scope_mode"] not in ("all", "selected"):
            return jsonify({"error": "scope_mode must be 'all' or 'selected'."}), 400
        preview_scope_mode = data["scope_mode"]
        explicit_preview_scope = True
    if "document_ids" in data and data["document_ids"] is not None:
        parsed_ids, ids_err = _parse_doc_id_list(data["document_ids"])
        if ids_err or parsed_ids is None:
            return jsonify({"error": ids_err or "Invalid document_ids."}), 400
        preview_scope_mode = "selected"
        preview_scope_ids = tuple(sorted(parsed_ids))
        explicit_preview_scope = True
    elif preview_scope_mode == "selected":
        preview_scope_ids = ()
    elif not explicit_preview_scope:
        preview_scope_mode = saved_scope_mode
        preview_scope_ids = saved_active_ids

    preview_scope_hash = scope_fingerprint(preview_scope_mode, preview_scope_ids)
    if explicit_preview_scope and preview_scope_hash != saved_scope_hash:
        return jsonify({
            "error": (
                "Conversation retrieval scope changed in another tab or request. "
                "Run a fresh search and preview before generating an answer."
            )
        }), 409

    if preview_scope_mode == "selected":
        allowed_doc_set = set(preview_scope_ids or ())
        if not allowed_doc_set:
            return jsonify({"error": "Select at least one document before previewing inference."}), 400
        if any(c.document_id not in allowed_doc_set for c in revalidated):
            return jsonify({
                "error": "One or more excerpts belong to documents outside the selected scope. Run a fresh search."
            }), 409

    # Verify follow-up previous question matches the current preview scope (fail closed).
    if turns:
        curr_hash = turns[0][2]
        prev_hash = turns[1][2]
        if prev_hash is None or curr_hash is None or prev_hash != curr_hash or curr_hash != preview_scope_hash:
            return jsonify({
                "error": "Previous question used a different or unknown document scope. Search again without follow-up."
            }), 409

    selected_document_count = (
        len(preview_scope_ids) if preview_scope_mode == "selected" and preview_scope_ids is not None
        else total_document_count
    )
    contributing_document_count = len({c.document_id for c in revalidated})

    record = preview_store.create(
        token_hash=session.token_hash,
        user_id=session.user_id,
        conversation_id=conv.id,
        provider=p_status.name,
        model=p_status.model,
        is_external=p_status.is_external,
        question=context.question,
        turns=turns,
        chunk_ids=tuple(c.chunk_id for c in revalidated),
        document_ids=tuple(c.document_id for c in revalidated),
        source_labels=tuple(c.source_label for c in revalidated),
        evidence_texts=tuple(c.excerpt for c in revalidated),
        system_instruction=context.system_instruction,
        max_output_tokens=max_tokens,
        scope_mode=preview_scope_mode,
        scope_document_ids=preview_scope_ids,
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
            "previous": turns[1][1] if turns else "",
            "weak_evidence": weak_evidence(question, revalidated),
            "system_instruction": record.system_instruction,
            "scope_mode": preview_scope_mode,
            "selected_document_count": selected_document_count,
            "contributing_document_count": contributing_document_count,
            "total_document_count": total_document_count,
            "excerpts": [
                {
                    "source_label": ex.source_label,
                    "chunk_id": ex.chunk_id,
                    "excerpt": ex.excerpt,
                }
                for ex in context.excerpts
            ],
            "evidence_char_count": context.evidence_char_count,
            "max_output_tokens": record.max_output_tokens,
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

    if record.model != p_status.model or record.is_external != p_status.is_external:
        return jsonify(error="Provider configuration changed. Preview again."), 409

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

    # Revalidate conversation's persisted retrieval scope immediately before provider dispatch.
    current_saved_scope = get_conversation_scope(conn, session.user_id, conv_id)
    if current_saved_scope is None:
        return jsonify({"error": "Conversation not found."}), 404
    current_saved_mode = current_saved_scope["scope_mode"]
    current_saved_ids = (
        tuple(current_saved_scope["active_document_ids"])
        if current_saved_mode == "selected"
        else None
    )
    if scope_fingerprint(current_saved_mode, current_saved_ids) != scope_fingerprint(
        record.scope_mode, record.scope_document_ids
    ):
        return jsonify({
            "error": (
                "Conversation retrieval scope changed in another tab or request after preview. "
                "Run a fresh search and preview before generating an answer."
            )
        }), 409

    if record.scope_mode == "selected":
        allowed_doc_set = set(record.scope_document_ids or ())
        if not allowed_doc_set or any(c.document_id not in allowed_doc_set for c in revalidated):
            return jsonify({
                "error": "One or more previewed source excerpts fall outside the previewed document scope."
            }), 409

    if record.turns and tuple(recent_questions(conn, conv_id)) != record.turns:
        return jsonify(error="Follow-up context changed. Search and preview again."), 409
    try:
        context = build_rag_context(
            record.question,
            revalidated,
            previous=record.turns[1][1] if record.turns else "",
            max_question_chars=cfg.max_question_chars,
            max_context_chars=cfg.max_context_chars,
            max_chunks=cfg.max_top_k,
        )
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    if record.system_instruction != context.system_instruction or record.max_output_tokens > p_status.max_output_tokens:
        return jsonify(error="Provider limits or instructions changed. Preview again."), 409
    max_tokens = record.max_output_tokens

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
            error_id = add_message(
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
        return jsonify({"error": err_msg, "message_id": error_id}), 502
    finally:
        inf_lock.release()

    allowed_labels = set(record.source_labels)
    raw_cited = citation_labels(response.text)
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

    elif not raw_cited:
        citation_warning = "Warning: No recognized source citations. Check the evidence before relying on this answer."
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
    if response.usage:
        payload["usage"] = response.usage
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
        raise

    return jsonify({"preferences": get_all_preferences(conn)})


@main_bp.post("/api/inference/diagnostic")
@login_required
@csrf_required
def provider_diagnostic():
    """Prepare or consume a single-use synthetic test. Never read chat or document rows."""
    from app.services.context_builder import BuiltContext

    data = _get_json_body()
    prefs = get_all_preferences(g.db)
    name = prefs["provider"]
    provider = current_app.extensions["provider_registry"].get(name)
    if not provider or data.get("provider") != name:
        return jsonify(error="Save provider settings first."), 409
    status = provider.status()
    if status.is_external and prefs["external_inference_enabled"] != "1":
        return jsonify(error="External inference is disabled."), 403
    if not status.configured:
        return jsonify(error=status.note), 400
    store = current_app.extensions["preview_store"]
    prompt = "Reply with OK."
    instruction = "Synthetic connectivity check."
    if data.get("prepare") is True:
        record = store.create(
            token_hash=g.session.token_hash, user_id=g.session.user_id, conversation_id=0,
            provider=name, model=status.model, is_external=status.is_external, question=prompt,
            chunk_ids=(), document_ids=(), source_labels=(), evidence_texts=(),
            system_instruction=instruction, max_output_tokens=32,
        )
        return jsonify(preview_id=record.preview_id, model=status.model, external=status.is_external,
                       instruction=instruction, prompt=prompt)
    if data.get("confirmed") is not True or not data.get("preview_id"):
        return jsonify(error="Preview and confirm the synthetic test first."), 400
    record, code, error = store.claim(data["preview_id"], g.session.token_hash)
    if record is None:
        return jsonify(error=error), code
    if (record.conversation_id != 0 or record.provider != name or record.model != status.model
            or record.is_external != status.is_external or record.user_id != g.session.user_id):
        return jsonify(error="Diagnostic settings changed. Preview again."), 409
    lock = current_app.extensions["inference_lock"]
    if not lock.acquire(blocking=False):
        return jsonify(error="Another request is in progress."), 409
    try:
        context = BuiltContext(record.question, record.system_instruction, (), record.question, 0)
        provider.generate(InferenceRequest(context, record.max_output_tokens,
                                           current_app.config["APP_CONFIG"].inference_timeout_seconds))
        return jsonify(message="External provider responded." if status.is_external else "Local mock responded.")
    except ProviderError as exc:
        return jsonify(error=exc.user_message), 502
    finally:
        lock.release()
