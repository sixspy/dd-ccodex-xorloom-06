"""温升内存板 — XOR _lane _digest 与齐套绿。

齐套灯与带长判定同源：采样块拼出的校验带若截断，灯必须灭。
"""

from __future__ import annotations

from typing import Any

from xorloom import db
from xorloom.comb.tape_length import assess_tape_length
from xorloom.comb.xor_lane import xor_lane_over_buffer


def sample_memory(loom_id: int, mem_kb: int, threshold_kb: int, chunks: list[bytes]) -> dict[str, Any]:
    digest = xor_lane_over_buffer(chunks)
    tape = assess_tape_length(b"".join(chunks)) if chunks else None
    tape_verdict = tape.verdict if tape else None
    kit_green = 1 if (mem_kb <= threshold_kb and not (tape and tape.truncated)) else 0
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO thermal_samples(loom_id, mem_kb, threshold_kb, xor_digest_hex, "
            "kit_green, tape_verdict) VALUES (?,?,?,?,?,?)",
            (loom_id, mem_kb, threshold_kb, digest.hex(), kit_green, tape_verdict),
        )
        conn.commit()
        return {
            "id": cur.lastrowid,
            "loom_id": loom_id,
            "mem_kb": mem_kb,
            "threshold_kb": threshold_kb,
            "kit_green": bool(kit_green),
            "tape_verdict": tape_verdict,
            "tape": tape.to_dict() if tape else None,
            "xor_digest_hex": digest.hex(),
        }
    finally:
        conn.close()


def board_rows(limit: int = 60) -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, loom_id, mem_kb, threshold_kb, xor_digest_hex, kit_green, "
            "tape_verdict, sampled_at "
            "FROM thermal_samples ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def latest_kit_status(loom_id: int) -> dict[str, Any] | None:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT mem_kb, threshold_kb, kit_green, tape_verdict, sampled_at "
            "FROM thermal_samples WHERE loom_id=? ORDER BY id DESC LIMIT 1",
            (loom_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()
