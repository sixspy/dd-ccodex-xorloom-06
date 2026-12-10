"""SQLite 访问 — 环境变量 XORLOOM_DB 默认 data/xorloom.sqlite。"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DEFAULT_DB = Path("data/xorloom.sqlite")


def db_path() -> Path:
    raw = os.environ.get("XORLOOM_DB", str(DEFAULT_DB))
    return Path(raw)


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)


def connect() -> sqlite3.Connection:
    path = db_path()
    ensure_parent(path)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password TEXT NOT NULL,
    display_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comb_feeds (
    id INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    raw_hex TEXT NOT NULL,
    byte_len INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cut_traces (
    id INTEGER PRIMARY KEY,
    feed_id INTEGER REFERENCES comb_feeds(id),
    tooth_count INTEGER NOT NULL,
    spindle_id INTEGER NOT NULL,
    summary_json TEXT NOT NULL,
    preview_ok INTEGER NOT NULL DEFAULT 0,
    tape_verdict TEXT,
    tape_expected_len INTEGER,
    tape_actual_len INTEGER,
    tape_tail_offset INTEGER,
    tape_digest TEXT,
    length_confirmed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS formal_cuts (
    id INTEGER PRIMARY KEY,
    trace_id INTEGER REFERENCES cut_traces(id),
    book_no TEXT NOT NULL,
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    tape_digest TEXT,
    promoted_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_formal_cuts_trace ON formal_cuts(trace_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_formal_cuts_tape ON formal_cuts(tape_digest);

CREATE TABLE IF NOT EXISTS scrap_blocks (
    id INTEGER PRIMARY KEY,
    feed_id INTEGER,
    reason_code TEXT NOT NULL,
    detail TEXT,
    boxed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS thermal_samples (
    id INTEGER PRIMARY KEY,
    loom_id INTEGER NOT NULL,
    mem_kb INTEGER NOT NULL,
    threshold_kb INTEGER NOT NULL,
    xor_digest_hex TEXT NOT NULL,
    kit_green INTEGER NOT NULL DEFAULT 0,
    tape_verdict TEXT,
    sampled_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS weave_logs (
    id INTEGER PRIMARY KEY,
    loom_id INTEGER NOT NULL,
    block_no INTEGER NOT NULL,
    half_write INTEGER NOT NULL DEFAULT 0,
    recovered INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    logged_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS loom_sessions (
    id INTEGER PRIMARY KEY,
    loom_name TEXT NOT NULL,
    buffer_token TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    started_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS blackbox_versions (
    version INTEGER PRIMARY KEY,
    label TEXT NOT NULL,
    registered INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS cut_runs (
    id INTEGER PRIMARY KEY,
    cut_no INTEGER NOT NULL,
    payload_json TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


_COLUMN_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    ("cut_traces", "tape_verdict", "ALTER TABLE cut_traces ADD COLUMN tape_verdict TEXT"),
    ("cut_traces", "tape_expected_len", "ALTER TABLE cut_traces ADD COLUMN tape_expected_len INTEGER"),
    ("cut_traces", "tape_actual_len", "ALTER TABLE cut_traces ADD COLUMN tape_actual_len INTEGER"),
    ("cut_traces", "tape_tail_offset", "ALTER TABLE cut_traces ADD COLUMN tape_tail_offset INTEGER"),
    ("cut_traces", "tape_digest", "ALTER TABLE cut_traces ADD COLUMN tape_digest TEXT"),
    ("cut_traces", "length_confirmed", "ALTER TABLE cut_traces ADD COLUMN length_confirmed INTEGER NOT NULL DEFAULT 0"),
    ("formal_cuts", "tape_digest", "ALTER TABLE formal_cuts ADD COLUMN tape_digest TEXT"),
    ("thermal_samples", "tape_verdict", "ALTER TABLE thermal_samples ADD COLUMN tape_verdict TEXT"),
)


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _migrate_columns(conn: sqlite3.Connection) -> None:
    for table, column, ddl in _COLUMN_MIGRATIONS:
        if not _table_exists(conn, table):
            continue
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(ddl)


def _dedupe_formal_cuts(conn: sqlite3.Connection) -> None:
    """唯一索引落地前去重：同一迹/同一带只留最早一行。"""
    if not _table_exists(conn, "formal_cuts"):
        return
    conn.execute(
        "DELETE FROM formal_cuts WHERE id NOT IN (SELECT MIN(id) FROM formal_cuts GROUP BY trace_id)"
    )
    conn.execute(
        "DELETE FROM formal_cuts WHERE tape_digest IS NOT NULL AND id NOT IN "
        "(SELECT MIN(id) FROM formal_cuts WHERE tape_digest IS NOT NULL GROUP BY tape_digest)"
    )


def _backfill_tape_columns(conn: sqlite3.Connection) -> None:
    """既有迹按同一来源（存档带字节）回填带长判定与摘要。"""
    import hashlib

    from xorloom.comb.tape_length import assess_tape_length

    if not (_table_exists(conn, "cut_traces") and _table_exists(conn, "comb_feeds")):
        return
    rows = conn.execute(
        "SELECT t.id AS trace_id, f.raw_hex AS raw_hex FROM cut_traces t "
        "JOIN comb_feeds f ON f.id = t.feed_id WHERE t.tape_verdict IS NULL"
    ).fetchall()
    for r in rows:
        raw = bytes.fromhex(r["raw_hex"])
        a = assess_tape_length(raw)
        conn.execute(
            "UPDATE cut_traces SET tape_verdict=?, tape_expected_len=?, tape_actual_len=?, "
            "tape_tail_offset=?, tape_digest=? WHERE id=?",
            (
                a.verdict,
                a.expected_len,
                a.actual_len,
                a.tail_offset,
                hashlib.sha256(raw).hexdigest(),
                r["trace_id"],
            ),
        )


def init_schema(conn: sqlite3.Connection | None = None) -> None:
    own = conn is None
    c = conn or connect()
    try:
        c.execute("PRAGMA journal_mode = WAL")
        _migrate_columns(c)
        _dedupe_formal_cuts(c)
        c.executescript(SCHEMA_SQL)
        _backfill_tape_columns(c)
        c.commit()
    finally:
        if own:
            c.close()


@contextmanager
def transaction():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()