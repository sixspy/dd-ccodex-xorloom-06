"""梳状块投喂服务。"""

from __future__ import annotations

from typing import Any

from xorloom import db
from xorloom.comb.parser import parse_comb_buffer
from xorloom.scrap.box_service import box_scrap
from xorloom.spindle.trace_service import build_trace_from_feed, hex_to_bytes, store_feed


def ingest_hex_label(label: str, raw_hex: str) -> dict[str, Any]:
    raw = hex_to_bytes(raw_hex)
    parsed = parse_comb_buffer(raw)
    tape = parsed.tape
    # 单连接单事务：投喂+废块+迹一次落库，压测下少抢锁
    conn = db.connect()
    try:
        feed_id = store_feed(label, raw, conn=conn)
        if parsed.scrap_reasons:
            for reason in set(parsed.scrap_reasons):
                detail = label
                if reason == "xor_truncated" and tape is not None and tape.tail_offset is not None:
                    # 截断拒写在带尾点亮：废块匣记录截断位与缺口
                    missing = (tape.expected_len or tape.actual_len) - tape.actual_len
                    detail = f"{label} @带尾={tape.tail_offset} 缺{missing}B"
                box_scrap(feed_id, reason, detail=detail, conn=conn)
        trace = build_trace_from_feed(feed_id, raw=raw, parsed=parsed, conn=conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    truncated = bool(tape is not None and tape.truncated)
    return {
        "feed_id": feed_id,
        "bytes": len(raw),
        "parse_ok": parsed.ok,
        "scrap_reasons": parsed.scrap_reasons,
        "tape": tape.to_dict() if tape is not None else None,
        "tape_verdict": tape.verdict if tape is not None else None,
        "formal_gate": "blocked:xor_truncated" if truncated else "length_confirm_required",
        "trace": trace,
    }


def list_feeds(limit: int = 40) -> list[dict[str, Any]]:
    from xorloom import db

    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT id, label, byte_len, created_at FROM comb_feeds ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
