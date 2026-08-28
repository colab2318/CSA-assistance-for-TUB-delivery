"""Lightweight SQLite-backed run history / audit log."""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict, dataclass
from typing import Any

from .paths import history_db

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
    errors_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_started ON runs(started_at DESC);
"""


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


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(str(history_db()))
    c.executescript(_SCHEMA)
    c.row_factory = sqlite3.Row
    return c


def insert(rec: RunRecord) -> None:
    with _conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rec.id, rec.started_at, rec.finished_at, rec.deck_name, rec.deck_path,
                rec.output_path, rec.customer_tenant_hash,
                rec.slides_total, rec.slides_processed, rec.slides_degraded, rec.slides_skipped,
                rec.status, json.dumps(rec.errors),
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


def list_recent(limit: int = 50) -> list[dict[str, Any]]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["errors"] = json.loads(d.pop("errors_json") or "[]")
        out.append(d)
    return out


def get(run_id: str) -> dict[str, Any] | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["errors"] = json.loads(d.pop("errors_json") or "[]")
    return d


def delete(run_id: str) -> bool:
    """Remove a single run row. Returns True if a row was deleted."""
    with _conn() as c:
        cur = c.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        return cur.rowcount > 0
