"""Tiny SQLite index of meetings. The meeting data itself lives in data/meetings/<id>/."""

import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

from .config import DB_PATH

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meetings (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,          -- 'teams' or 'upload'
    title       TEXT,
    url         TEXT,
    bot_name    TEXT,
    join_at     TEXT,                   -- ISO time; NULL = join now
    status      TEXT NOT NULL,
    error       TEXT,
    created_at  TEXT NOT NULL,
    started_at  TEXT,                   -- recording start (UTC)
    ended_at    TEXT,
    duration_s  REAL,
    join_as     TEXT,                   -- 'account' (saved sign-in) or 'guest'
    note        TEXT                    -- informational, e.g. "joined as guest: sign-in expired"
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _conn() as c:
        c.executescript(_SCHEMA)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(meetings)")}
        for col in ("join_as", "note"):  # databases created before sign-in support
            if col not in cols:
                c.execute(f"ALTER TABLE meetings ADD COLUMN {col} TEXT")


def create(source: str, title: str | None = None, url: str | None = None,
           bot_name: str | None = None, join_at: str | None = None,
           join_as: str | None = None) -> dict[str, Any]:
    mid = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute(
            "INSERT INTO meetings (id, source, title, url, bot_name, join_at, status, created_at, join_as)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (mid, source, title, url, bot_name, join_at, "queued", now(), join_as),
        )
    return get(mid)


def update(mid: str, **fields: Any) -> None:
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _conn() as c:
        c.execute(f"UPDATE meetings SET {cols} WHERE id = ?", (*fields.values(), mid))


def get(mid: str) -> dict[str, Any] | None:
    with _conn() as c:
        r = c.execute("SELECT * FROM meetings WHERE id = ?", (mid,)).fetchone()
    return dict(r) if r else None


def list_all(limit: int = 200) -> list[dict[str, Any]]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM meetings ORDER BY created_at DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]


def delete(mid: str) -> None:
    with _conn() as c:
        c.execute("DELETE FROM meetings WHERE id = ?", (mid,))


def by_status(*statuses: str) -> list[dict[str, Any]]:
    q = ",".join("?" * len(statuses))
    with _conn() as c:
        return [dict(r) for r in c.execute(f"SELECT * FROM meetings WHERE status IN ({q})", statuses)]
