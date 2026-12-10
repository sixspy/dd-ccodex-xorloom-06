"""第 6 刀：校验带截断禁写正式块（乙路径已落地）。

主链路：量带（同源判定）→ 截断块隔离进废块匣 → 带长确认前正式册零增 →
确认后一次入账且截断带不得晋升。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from xorloom.comb.tape_length import assess_tape_length
from xorloom.cut_registry import cut_meta, record_pending
from xorloom.loom.feed_service import ingest_hex_label
from xorloom.spindle.trace_service import hex_to_bytes

router = APIRouter(tags=["cuts"])


class CutPayload(BaseModel):
    sample_hex: str | None = Field(default=None, description="可选样例十六进制流")
    note: str | None = None
    loom_id: int | None = None
    buffer_cap: int | None = None


@router.get("/api/cuts/06/info")
def cut_info() -> dict[str, Any]:
    meta = cut_meta(6)
    return {
        "cut": meta,
        "status": "implemented",
        "writes_formal": False,
        "chain": "校验带截断禁写正式块",
        "path": "乙: 截断块隔离废块匣，带长确认后一次入账，截断带不得晋升",
    }


@router.post("/api/cuts/06/run")
def cut_run(body: CutPayload) -> dict[str, Any]:
    meta = cut_meta(6) or {}
    if not body.sample_hex:
        run_id = record_pending(6, body.model_dump())
        return {
            "status": "pending",
            "run_id": run_id,
            "cut_no": 6,
            "code": meta.get("code"),
            "title": meta.get("title"),
            "formal_mutated": False,
            "hint": "校验带截断禁写正式块",
        }
    raw = hex_to_bytes(body.sample_hex)
    tape = assess_tape_length(raw)
    label = body.note or "cut06-校验带截断样本"
    feed = ingest_hex_label(label, body.sample_hex)
    run_id = record_pending(
        6,
        {"sample_bytes": len(raw), "verdict": tape.verdict, "loom_id": body.loom_id},
        status="rejected" if tape.truncated else "checked",
    )
    return {
        "status": "rejected" if tape.truncated else "checked",
        "run_id": run_id,
        "cut_no": 6,
        "code": meta.get("code"),
        "feed_id": feed["feed_id"],
        "tape": tape.to_dict(),
        "scrap_reasons": feed["scrap_reasons"],
        "formal_gate": feed["formal_gate"],
        "formal_blocked": tape.truncated,
        "formal_mutated": False,
    }


def diagnose_buffer(buf: bytes) -> dict[str, Any]:
    """供单元测试与沙箱调用的离线诊断钩 — 真实量带。"""
    tape = assess_tape_length(buf)
    return {
        "cut_no": 6,
        "code": "xor_truncated",
        "byte_len": len(buf),
        "pending_only": False,
        "writes_formal": False,
        "verdict": tape.verdict,
        "truncated": tape.truncated,
        "actual_len": tape.actual_len,
        "expected_len": tape.expected_len,
        "tail_offset": tape.tail_offset,
    }
