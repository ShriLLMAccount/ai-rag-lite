"""Lightweight virtual folder management backed by SQLite."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from app.database import utc_now_iso

MAX_FOLDER_NAME_LENGTH = 80
MAX_FOLDER_DEPTH = 16
MAX_FOLDERS = 1000


class FolderValidationError(ValueError):
    """Raised when a folder name, hierarchy, or move request is invalid."""


class FolderNotFoundError(ValueError):
    """Raised when a target folder does not exist."""


class FolderConflictError(ValueError):
    """Raised when a folder operation conflicts with an existing sibling folder."""


@dataclass(frozen=True)
class FolderSummary:
    id: int
    name: str
    parent_id: int | None
    created_at: str
    updated_at: str


def validate_folder_name(raw_name: object) -> str:
    """Validate and normalize a virtual folder name."""
    if not isinstance(raw_name, str):
        raise FolderValidationError("Folder name must be a string.")
    if "\x00" in raw_name:
        raise FolderValidationError("Folder name contains invalid characters.")
    if any(ord(ch) < 32 for ch in raw_name):
        raise FolderValidationError("Folder name cannot contain control characters.")
    name = raw_name.strip()
    if not name:
        raise FolderValidationError("Folder name is required.")
    if len(name) > MAX_FOLDER_NAME_LENGTH:
        raise FolderValidationError(
            f"Folder name exceeds the maximum length of {MAX_FOLDER_NAME_LENGTH} characters."
        )
    if "/" in name or "\\" in name:
        raise FolderValidationError("Folder name cannot contain slashes.")
    if name in (".", ".."):
        raise FolderValidationError("Folder name cannot be '.' or '..'.")
    return name


def _row_to_summary(row: sqlite3.Row) -> FolderSummary:
    return FolderSummary(
        id=int(row["id"]),
        name=str(row["name"]),
        parent_id=int(row["parent_id"]) if row["parent_id"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def get_folder(conn: sqlite3.Connection, folder_id: int) -> FolderSummary | None:
    row = conn.execute(
        "SELECT id, name, parent_id, created_at, updated_at FROM folders WHERE id = ?",
        (folder_id,),
    ).fetchone()
    return _row_to_summary(row) if row else None


def _compute_depth(conn: sqlite3.Connection, parent_id: int | None) -> int:
    """Return 1-based depth of a node placed directly under parent_id."""
    depth = 1
    current = parent_id
    visited: set[int] = set()
    while current is not None:
        if current in visited:
            raise FolderValidationError("Circular folder hierarchy detected.")
        visited.add(current)
        row = conn.execute("SELECT parent_id FROM folders WHERE id = ?", (current,)).fetchone()
        if row is None:
            raise FolderNotFoundError("Parent folder does not exist.")
        depth += 1
        current = int(row["parent_id"]) if row["parent_id"] is not None else None
    return depth


def _subtree_height(conn: sqlite3.Connection, folder_id: int) -> int:
    """Return height of subtree rooted at folder_id (0 if leaf)."""
    row = conn.execute(
        """
        WITH RECURSIVE tree(id, level) AS (
            SELECT id, 0 FROM folders WHERE id = ?
            UNION ALL
            SELECT f.id, t.level + 1 FROM folders f
            JOIN tree t ON f.parent_id = t.id
            WHERE t.level < ?
        )
        SELECT MAX(level) FROM tree
        """,
        (folder_id, MAX_FOLDER_DEPTH + 1),
    ).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _sibling_exists(
    conn: sqlite3.Connection,
    parent_id: int | None,
    name: str,
    *,
    exclude_id: int | None = None,
) -> bool:
    if exclude_id is not None:
        row = conn.execute(
            """
            SELECT 1 FROM folders
            WHERE COALESCE(parent_id, 0) = COALESCE(?, 0)
              AND name = ? COLLATE NOCASE
              AND id != ?
            LIMIT 1
            """,
            (parent_id, name, exclude_id),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT 1 FROM folders
            WHERE COALESCE(parent_id, 0) = COALESCE(?, 0)
              AND name = ? COLLATE NOCASE
            LIMIT 1
            """,
            (parent_id, name),
        ).fetchone()
    return row is not None


def create_folder(
    conn: sqlite3.Connection,
    name: str,
    parent_id: int | None = None,
) -> FolderSummary:
    clean_name = validate_folder_name(name)
    now = utc_now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM folders").fetchone()[0])
        if total >= MAX_FOLDERS:
            raise FolderValidationError(f"Maximum folder limit ({MAX_FOLDERS}) reached.")

        if parent_id is not None:
            depth = _compute_depth(conn, parent_id)
            if depth > MAX_FOLDER_DEPTH:
                raise FolderValidationError(f"Maximum folder nesting depth ({MAX_FOLDER_DEPTH}) exceeded.")

        if _sibling_exists(conn, parent_id, clean_name):
            raise FolderConflictError(f'A folder named "{clean_name}" already exists in this location.')

        cursor = conn.execute(
            "INSERT INTO folders(name, parent_id, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (clean_name, parent_id, now, now),
        )
        folder_id = int(cursor.lastrowid)
        conn.execute("COMMIT")
        return FolderSummary(
            id=folder_id,
            name=clean_name,
            parent_id=parent_id,
            created_at=now,
            updated_at=now,
        )
    except Exception:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise


def rename_folder(conn: sqlite3.Connection, folder_id: int, name: str) -> FolderSummary:
    clean_name = validate_folder_name(name)
    now = utc_now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = get_folder(conn, folder_id)
        if existing is None:
            raise FolderNotFoundError("Folder not found.")

        if _sibling_exists(conn, existing.parent_id, clean_name, exclude_id=folder_id):
            raise FolderConflictError(f'A folder named "{clean_name}" already exists in this location.')

        conn.execute(
            "UPDATE folders SET name = ?, updated_at = ? WHERE id = ?",
            (clean_name, now, folder_id),
        )
        conn.execute("COMMIT")
        return FolderSummary(
            id=existing.id,
            name=clean_name,
            parent_id=existing.parent_id,
            created_at=existing.created_at,
            updated_at=now,
        )
    except Exception:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise


def move_folder(conn: sqlite3.Connection, folder_id: int, new_parent_id: int | None) -> FolderSummary:
    if new_parent_id is not None and new_parent_id == folder_id:
        raise FolderValidationError("A folder cannot be moved into itself.")

    now = utc_now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = get_folder(conn, folder_id)
        if existing is None:
            raise FolderNotFoundError("Folder not found.")

        if new_parent_id is not None:
            target = get_folder(conn, new_parent_id)
            if target is None:
                raise FolderNotFoundError("Destination folder not found.")

            # Prevent circular relationship: walk ancestors of new_parent_id.
            current: int | None = new_parent_id
            visited: set[int] = set()
            while current is not None:
                if current == folder_id:
                    raise FolderValidationError("Cannot move a folder into one of its own subfolders.")
                if current in visited:
                    raise FolderValidationError("Circular folder hierarchy detected.")
                visited.add(current)
                row = conn.execute("SELECT parent_id FROM folders WHERE id = ?", (current,)).fetchone()
                if row is None:
                    break
                current = int(row["parent_id"]) if row["parent_id"] is not None else None

            new_depth = _compute_depth(conn, new_parent_id)
            height = _subtree_height(conn, folder_id)
            if new_depth + height > MAX_FOLDER_DEPTH:
                raise FolderValidationError(
                    f"Moving this folder would exceed maximum nesting depth ({MAX_FOLDER_DEPTH})."
                )

        if _sibling_exists(conn, new_parent_id, existing.name, exclude_id=folder_id):
            raise FolderConflictError(
                f'A folder named "{existing.name}" already exists in the destination folder.'
            )

        conn.execute(
            "UPDATE folders SET parent_id = ?, updated_at = ? WHERE id = ?",
            (new_parent_id, now, folder_id),
        )
        conn.execute("COMMIT")
        return FolderSummary(
            id=existing.id,
            name=existing.name,
            parent_id=new_parent_id,
            created_at=existing.created_at,
            updated_at=now,
        )
    except Exception:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise


def delete_folder(conn: sqlite3.Connection, folder_id: int) -> dict[str, int]:
    """Delete a virtual folder while preserving contained documents and subfolders.

    Documents and child folders are moved to the deleted folder's parent (or root).
    """
    now = utc_now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing = get_folder(conn, folder_id)
        if existing is None:
            raise FolderNotFoundError("Folder not found.")

        parent_id = existing.parent_id
        # Check for sibling name collisions among child subfolders being promoted.
        child_rows = conn.execute(
            "SELECT id, name FROM folders WHERE parent_id = ?",
            (folder_id,),
        ).fetchall()
        for child in child_rows:
            if _sibling_exists(conn, parent_id, str(child["name"]), exclude_id=int(child["id"])):
                raise FolderConflictError(
                    f'Cannot delete folder because subfolder "{child["name"]}" conflicts with an existing folder in the parent location. Rename one first.'
                )

        doc_cursor = conn.execute(
            "UPDATE documents SET folder_id = ? WHERE folder_id = ?",
            (parent_id, folder_id),
        )
        moved_docs = int(doc_cursor.rowcount)

        child_cursor = conn.execute(
            "UPDATE folders SET parent_id = ?, updated_at = ? WHERE parent_id = ?",
            (parent_id, now, folder_id),
        )
        moved_folders = int(child_cursor.rowcount)

        conn.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
        conn.execute("COMMIT")
        return {
            "moved_documents": moved_docs,
            "moved_folders": moved_folders,
        }
    except Exception:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise


def move_documents(
    conn: sqlite3.Connection,
    document_ids: list[int],
    folder_id: int | None,
) -> int:
    """Move one or more documents to a virtual folder (or root when folder_id is None).

    Does NOT re-upload, re-chunk, or modify the FTS5 index.
    """
    unique_ids = sorted({int(did) for did in document_ids})
    if not unique_ids:
        return 0

    conn.execute("BEGIN IMMEDIATE")
    try:
        if folder_id is not None and get_folder(conn, folder_id) is None:
            raise FolderNotFoundError("Destination folder does not exist.")

        # Batch updates to stay well below SQLite's parameter limit.
        moved = 0
        chunk_size = 500
        for i in range(0, len(unique_ids), chunk_size):
            batch = unique_ids[i : i + chunk_size]
            placeholders = ",".join("?" for _ in batch)
            cur = conn.execute(
                f"UPDATE documents SET folder_id = ? WHERE id IN ({placeholders})",
                (folder_id, *batch),
            )
            moved += int(cur.rowcount)
        conn.execute("COMMIT")
        return moved
    except Exception:
        if conn.in_transaction:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise


def get_descendant_folder_ids(
    conn: sqlite3.Connection,
    folder_id: int,
    *,
    include_self: bool = True,
) -> list[int]:
    """Return folder IDs in the subtree rooted at folder_id using a single recursive CTE."""
    if get_folder(conn, folder_id) is None:
        raise FolderNotFoundError("Folder not found.")
    rows = conn.execute(
        """
        WITH RECURSIVE tree(id) AS (
            SELECT id FROM folders WHERE id = ?
            UNION ALL
            SELECT f.id FROM folders f JOIN tree t ON f.parent_id = t.id
        )
        SELECT id FROM tree
        """,
        (folder_id,),
    ).fetchall()
    ids = [int(r["id"]) for r in rows]
    if not include_self:
        ids = [i for i in ids if i != folder_id]
    return ids


def get_folder_document_ids(
    conn: sqlite3.Connection,
    folder_id: int,
    *,
    recursive: bool = True,
) -> list[int]:
    """Return document IDs in a folder (and optionally all descendant subfolders)."""
    if get_folder(conn, folder_id) is None:
        raise FolderNotFoundError("Folder not found.")
    if recursive:
        rows = conn.execute(
            """
            WITH RECURSIVE tree(id) AS (
                SELECT id FROM folders WHERE id = ?
                UNION ALL
                SELECT f.id FROM folders f JOIN tree t ON f.parent_id = t.id
            )
            SELECT d.id
            FROM documents d
            JOIN tree t ON d.folder_id = t.id
            ORDER BY d.id ASC
            """,
            (folder_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT id FROM documents WHERE folder_id = ? ORDER BY id ASC",
            (folder_id,),
        ).fetchall()
    return [int(r["id"]) for r in rows]


def list_folder_tree(conn: sqlite3.Connection) -> dict:
    """Return flat folder metadata with direct and recursive document/folder counts.

    Executes only 2 queries total (no N+1, no document content loaded).
    """
    folder_rows = conn.execute(
        "SELECT id, name, parent_id, created_at, updated_at FROM folders ORDER BY name COLLATE NOCASE ASC, id ASC"
    ).fetchall()
    count_rows = conn.execute(
        "SELECT folder_id, COUNT(*) AS cnt FROM documents GROUP BY folder_id"
    ).fetchall()

    direct_doc_counts: dict[int | None, int] = {}
    total_documents = 0
    for row in count_rows:
        fid = int(row["folder_id"]) if row["folder_id"] is not None else None
        cnt = int(row["cnt"])
        direct_doc_counts[fid] = cnt
        total_documents += cnt

    unfiled_count = direct_doc_counts.get(None, 0)

    nodes: dict[int, dict] = {}
    children_map: dict[int | None, list[int]] = {}
    for row in folder_rows:
        fid = int(row["id"])
        pid = int(row["parent_id"]) if row["parent_id"] is not None else None
        nodes[fid] = {
            "id": fid,
            "name": str(row["name"]),
            "parent_id": pid,
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "direct_document_count": direct_doc_counts.get(fid, 0),
            "total_document_count": 0,
            "child_folder_count": 0,
        }
        children_map.setdefault(pid, []).append(fid)

    # Compute recursive totals bottom-up iteratively (safe against deep stacks).
    order: list[int] = []
    stack: list[int] = list(children_map.get(None, []))
    visited: set[int] = set()
    while stack:
        current = stack.pop()
        if current in visited:
            continue
        visited.add(current)
        order.append(current)
        stack.extend(children_map.get(current, []))

    for fid in reversed(order):
        node = nodes[fid]
        kids = children_map.get(fid, [])
        node["child_folder_count"] = len(kids)
        node["total_document_count"] = node["direct_document_count"] + sum(
            nodes[kid]["total_document_count"] for kid in kids
        )

    return {
        "folders": [nodes[fid] for fid in nodes],
        "total_documents": total_documents,
        "unfiled_count": unfiled_count,
    }
