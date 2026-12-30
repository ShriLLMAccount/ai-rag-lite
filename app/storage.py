"""Startup guard and on-demand, authenticated storage reporting."""
import os
import shutil
import sqlite3
from contextlib import closing

from app.database import SCHEMA_VERSION


def check_startup(cfg):
    if not cfg.require_db:
        return
    if not cfg.db_path.is_file() or not cfg.db_path.stat().st_size:
        raise RuntimeError("Expected database missing. Check the volume before initializing an owner.")
    with closing(sqlite3.connect(cfg.db_path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        version = db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
        if version is None or not (1 <= version <= SCHEMA_VERSION) or not db.execute("SELECT 1 FROM users WHERE id=1").fetchone():
            raise RuntimeError("Expected an initialized volume with a compatible database and owner.")


def storage_status(cfg, db):
    total = 0
    partial = False

    def failed(_):
        nonlocal partial
        partial = True

    for root, _, files in os.walk(cfg.data_dir, onerror=failed):
        for name in files:
            try:
                total += os.stat(os.path.join(root, name), follow_symlinks=False).st_size
            except OSError:
                partial = True

    def size(path):
        try:
            return os.stat(path).st_size
        except OSError:
            return 0

    try:
        free = shutil.disk_usage(cfg.data_dir).free
    except OSError:
        free = None
    budget = cfg.storage_budget_mb * 1_000_000
    threshold = cfg.storage_warn_percent
    warning = (budget > 0 and total * 100 >= budget * threshold) or (
        free is not None and free < max(10_000_000, budget * (100-threshold) // 100))
    return dict(database=size(cfg.db_path), wal=size(str(cfg.db_path)+"-wal"), total=total,
                free=free, budget=budget, threshold=threshold, warning=warning, partial=partial,
                documents=db.execute("SELECT count(*) FROM documents").fetchone()[0],
                conversations=db.execute("SELECT count(*) FROM conversations").fetchone()[0])
