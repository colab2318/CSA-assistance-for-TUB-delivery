"""Lightweight SQLite-backed run history / audit log."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict, dataclass
from typing import Any

from .paths import LOCAL_OWNER, history_db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    started_at REAL NOT NULL,
    finished_at REAL,
    deck_name TEXT NOT NULL,
    deck_path TEXT NOT NULL,
    output_path TEXT,
    customer_tenant_hash TEXT,
    slides_total INTEGER DEFAULT 0,
    slides_processed INTEGER DEFAULT 0,
    slides_degraded INTEGER DEFAULT 0,
    slides_skipped INTEGER DEFAULT 0,
    status TEXT NOT NULL,
    errors_json TEXT,
    owner TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC);
"""
# Rows written before per-user history existed have owner NULL and belong to the local user.
_OWNER_MATCH = "COALESCE(owner, ?) = ?"


@dataclass
class RunRecord:
    id: str
    started_at: float
    finished_at: float | None
    deck_name: str
    deck_path: str
    output_path: str | None
    customer_tenant_hash: str | None
    slides_total: int
    slides_processed: int
    slides_degraded: int
    slides_skipped: int
    status: str
    errors: list[str]
    owner: str = LOCAL_OWNER


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(history_db()))
    c.executescript(_SCHEMA)
    columns = {row[1] for row in c.execute("PRAGMA table_info(runs)")}
    if "owner" not in columns:
        c.execute("ALTER TABLE runs ADD COLUMN owner TEXT")
    c.execute("CREATE INDEX IF NOT EXISTS idx_runs_owner ON runs(owner, started_at DESC)")
    c.row_factory = sqlite3.Row
    return c


def _row(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["errors"] = json.loads(d.pop("errors_json") or "[]")
    d["owner"] = d.get("owner") or LOCAL_OWNER
    return d


def insert(rec: RunRecord) -> None:
    with _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO runs (id, started_at, finished_at, deck_name, deck_path, "
            "output_path, customer_tenant_hash, slides_total, slides_processed, "
            "slides_degraded, slides_skipped, status, errors_json, owner) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rec.id, rec.started_at, rec.finished_at, rec.deck_name, rec.deck_path,
                rec.output_path, rec.customer_tenant_hash,
                rec.slides_total, rec.slides_processed, rec.slides_degraded, rec.slides_skipped,
                rec.status, json.dumps(rec.errors), rec.owner,
            ),
        )


def update(run_id: str, **fields: Any) -> None:
    if not fields:
        return
    if "errors" in fields:
        fields["errors_json"] = json.dumps(fields.pop("errors"))
    fields.setdefault("finished_at", time.time())
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _conn() as c:
        c.execute(f"UPDATE runs SET {cols} WHERE id = ?", (*fields.values(), run_id))


def list_recent(owner: str, limit: int = 50) -> list[dict[str, Any]]:
    """Return only ``owner``'s runs, newest first."""
    with _conn() as c:
        rows = c.execute(
            f"SELECT * FROM runs WHERE {_OWNER_MATCH} ORDER BY started_at DESC LIMIT ?",
            (LOCAL_OWNER, owner, limit),
        ).fetchall()
    return [_row(r) for r in rows]


def get(run_id: str, owner: str) -> dict[str, Any] | None:
    """Return the run only when it belongs to ``owner``."""
    with _conn() as c:
        r = c.execute(
            f"SELECT * FROM runs WHERE id = ? AND {_OWNER_MATCH}",
            (run_id, LOCAL_OWNER, owner),
        ).fetchone()
    return None if r is None else _row(r)


def delete(run_id: str, owner: str) -> bool:
    """Remove one of ``owner``'s runs. Returns True if a row was deleted."""
    with _conn() as c:
        cur = c.execute(
            f"DELETE FROM runs WHERE id = ? AND {_OWNER_MATCH}",
            (run_id, LOCAL_OWNER, owner),
        )
        return cur.rowcount > 0
