"""校验带长度评估 — 截断判定的唯一来源（同源三面：长度面/写入面/告警面）。

梳状带应有长度 = COMB 头(32B) + 整数个定宽梳状块。
带长短于应有长度（末块缺后半截、校验带尾字节丢失）即「校验带截断」，
判定结果供解析器、切削迹、正式册闸、温升内存板共同消费。
"""

from __future__ import annotations

import struct
from dataclasses import asdict, dataclass

from xorloom.comb.constants import (
    COMB_MAGIC,
    HEADER_FIXED_WIDTH,
    MAX_BLOCK_WIDTH,
    MIN_BLOCK_WIDTH,
    TOOTH_MAGIC,
)

VERDICT_CLEAN = "clean"
VERDICT_XOR_TRUNCATED = "xor_truncated"
VERDICT_TRAILING_GARBAGE = "trailing_garbage"
VERDICT_NO_TAPE = "no_tape"
VERDICT_HEADER_SHORT = "header_short"
VERDICT_INVALID_WIDTH = "invalid_width"


@dataclass(slots=True)
class TapeAssessment:
    actual_len: int
    expected_len: int | None
    block_width: int | None
    tail_offset: int | None
    tail_len: int
    verdict: str

    @property
    def truncated(self) -> bool:
        return self.verdict == VERDICT_XOR_TRUNCATED

    @property
    def confirmable(self) -> bool:
        """仅带长齐套的带可确认入账；截断带永不得晋升。"""
        return self.verdict == VERDICT_CLEAN

    def to_dict(self) -> dict:
        d = asdict(self)
        d["truncated"] = self.truncated
        d["confirmable"] = self.confirmable
        return d


def _tail_looks_like_record(tail: bytes) -> bool:
    """尾段像被截断的 TOTH 记录（前缀匹配），而非尾随垃圾字节。"""
    if not tail:
        return False
    head = tail[: min(len(tail), len(TOOTH_MAGIC))]
    return head == TOOTH_MAGIC[: len(head)]


def assess_tape_length(buf: bytes) -> TapeAssessment:
    """量带：实际长度 vs 梳状块应有长度，输出截断判定。"""
    actual = len(buf)
    if actual < HEADER_FIXED_WIDTH:
        return TapeAssessment(actual, None, None, None, 0, VERDICT_HEADER_SHORT)
    if buf[:4] != COMB_MAGIC:
        return TapeAssessment(actual, None, None, None, 0, VERDICT_NO_TAPE)
    width = struct.unpack(">H", buf[6:8])[0]
    if width < MIN_BLOCK_WIDTH or width > MAX_BLOCK_WIDTH:
        return TapeAssessment(actual, None, width, None, 0, VERDICT_INVALID_WIDTH)
    body = actual - HEADER_FIXED_WIDTH
    complete, tail_len = divmod(body, width)
    if tail_len == 0:
        return TapeAssessment(actual, actual, width, None, 0, VERDICT_CLEAN)
    tail_offset = HEADER_FIXED_WIDTH + complete * width
    expected = HEADER_FIXED_WIDTH + (complete + 1) * width
    verdict = VERDICT_XOR_TRUNCATED if _tail_looks_like_record(buf[tail_offset:]) else VERDICT_TRAILING_GARBAGE
    return TapeAssessment(actual, expected, width, tail_offset, tail_len, verdict)
