"""正式切削册 — 带长确认闸 + 一次入账（乙路径）。

主链路「校验带截断禁写正式块」：
  * 截断带（xor_truncated）永远拒写，不得晋升；
  * 带长确认前正式册零增；
  * 确认后同一迹/同一带只入账一次（唯一约束 + 幂等返回）。
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from xorloom import db
from xorloom.comb.tape_length import VERDICT_XOR_TRUNCATED, assess_tape_length


def list_formal_books(limit: int = 40) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, trace_id, book_no, version, status, tape_digest, promoted_at "
            "FROM formal_cuts ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def confirm_trace_length(trace_id: int) -> dict[str, Any]:
    """带长确认：从存档带字节重新量带（同源），齐套才放行入账。"""
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT t.id, f.raw_hex FROM cut_traces t "
            "JOIN comb_feeds f ON f.id = t.feed_id WHERE t.id=?",
            (trace_id,),
        ).fetchone()
        if not row:
            return {"ok": False, "error": "trace_missing"}
        raw = bytes.fromhex(row["raw_hex"])
        tape = assess_tape_length(raw)
        confirmed = 1 if tape.confirmable else 0
        conn.execute(
            "UPDATE cut_traces SET tape_verdict=?, tape_expected_len=?, tape_actual_len=?, "
            "tape_tail_offset=?, tape_digest=?, length_confirmed=? WHERE id=?",
            (
                tape.verdict,
                tape.expected_len,
                tape.actual_len,
                tape.tail_offset,
                hashlib.sha256(raw).hexdigest(),
                confirmed,
                trace_id,
            ),
        )
        conn.commit()
        return {
            "ok": True,
            "trace_id": trace_id,
            "confirmed": bool(confirmed),
            "reason": None if confirmed else tape.verdict,
            "tape": tape.to_dict(),
        }
    finally:
        conn.close()


def propose_book(trace_id: int, book_no: str, version: int) -> dict[str, Any]:
    """晋升正式册入口 — 截断拒写；确认后一次入账；并发双写去重。"""
    conn = db.connect()
    try:
        trace = conn.execute(
            "SELECT id, preview_ok, tape_verdict, tape_digest, length_confirmed "
            "FROM cut_traces WHERE id=?",
            (trace_id,),
        ).fetchone()
        if not trace:
            return {"ok": False, "error": "trace_missing"}
        if trace["tape_verdict"] == VERDICT_XOR_TRUNCATED:
            # 主链路：校验带截断禁写正式块
            return {
                "ok": False,
                "error": "xor_truncated",
                "status": "rejected",
                "formal_mutated": False,
            }
        if not trace["preview_ok"]:
            return {"ok": False, "error": "preview_not_green", "status": "pending"}
        if not trace["length_confirmed"]:
            return {"ok": False, "error": "length_unconfirmed", "status": "pending"}
        digest = trace["tape_digest"]
        existing = conn.execute(
            "SELECT id, status FROM formal_cuts WHERE trace_id=? OR tape_digest=?",
            (trace_id, digest),
        ).fetchone()
        if existing:
            return {
                "ok": True,
                "formal_id": existing["id"],
                "status": "already_posted",
                "deduped": True,
            }
        try:
            cur = conn.execute(
                "INSERT INTO formal_cuts(trace_id, book_no, version, status, tape_digest, "
                "promoted_at) VALUES (?,?,?, 'posted', ?, datetime('now'))",
                (trace_id, book_no, version, digest),
            )
            conn.commit()
            return {"ok": True, "formal_id": cur.lastrowid, "status": "posted"}
        except sqlite3.IntegrityError:
            # 并发提案由唯一约束仲裁：后到者拿既有行，正式册不多行
            conn.rollback()
            row = conn.execute(
                "SELECT id FROM formal_cuts WHERE trace_id=? OR tape_digest=?",
                (trace_id, digest),
            ).fetchone()
            return {
                "ok": True,
                "formal_id": row["id"] if row else None,
                "status": "already_posted",
                "deduped": True,
            }
    finally:
        conn.close()


def book_with_trace(formal_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT f.id, f.trace_id, f.book_no, f.version, f.status, f.tape_digest, "
            "f.promoted_at, t.summary_json "
            "FROM formal_cuts f LEFT JOIN cut_traces t ON t.id=f.trace_id WHERE f.id=?",
            (formal_id,),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        if row["summary_json"]:
            data["trace_summary"] = json.loads(row["summary_json"])
        data.pop("summary_json", None)
        return data
    finally:
        conn.close()
