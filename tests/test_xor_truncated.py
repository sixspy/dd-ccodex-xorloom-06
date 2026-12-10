"""xorloom-06 主链路测试：校验带截断禁写正式块（乙路径）。

三面同源：校验带长度面（量带判定）、正式块写入面（确认闸+一次入账）、
截断告警面（废块匣原因 + 温升板齐套灯 + 带尾点亮）。
"""
import threading

import pytest
from fastapi.testclient import TestClient

from xorloom.app import create_app
from xorloom.comb.parser import build_header_bytes, build_tooth_record, parse_comb_buffer
from xorloom.comb.tape_length import assess_tape_length

BW = 48
SHIFT = "LOOM-TR-1"
BAND = "BAND-CUT-9"


def _stream(teeth: int = 3) -> bytes:
    s = build_header_bytes(2, BW, 9011)
    for i in range(teeth):
        s += build_tooth_record(BW, i + 1, 3 + i, f"G{i:02d}X{i}.5".encode())
    return s


def _truncated() -> bytes:
    """末齿只留前半截 —— 校验带尾字节被截掉。"""
    return _stream(3)[: 32 + 2 * BW + BW // 2]


@pytest.fixture(scope="module")
def client():
    return TestClient(create_app())


@pytest.fixture(scope="module")
def token(client):
    r = client.post("/api/auth/login", json={"username": "loom01", "password": "loom01"})
    assert r.status_code == 200
    return r.json()["token"]


def _h(token):
    return {"X-Xorloom-Token": token}


def _feed(client, token, raw: bytes, label: str):
    r = client.post("/api/loom/feed", headers=_h(token),
                    json={"label": label, "raw_hex": raw.hex()})
    assert r.status_code == 200
    return r.json()


def _trace_of(client, token, feed_id: int):
    rows = client.get("/api/spindle/traces", headers=_h(token)).json()
    return next(t for t in rows if t["feed_id"] == feed_id)


def _formal_count(client, token) -> int:
    return len(client.get("/api/spindle/formal", headers=_h(token)).json())


# ---------- 校验带长度面 ----------

def test_assess_truncated_tape():
    a = assess_tape_length(_truncated())
    assert a.verdict == "xor_truncated"
    assert a.truncated and not a.confirmable
    assert a.actual_len == 32 + 2 * BW + BW // 2
    assert a.expected_len == 32 + 3 * BW
    assert a.tail_offset == 32 + 2 * BW
    assert a.tail_len == BW // 2


def test_assess_clean_tape():
    a = assess_tape_length(_stream(3))
    assert a.verdict == "clean" and a.confirmable and not a.truncated
    assert a.expected_len == a.actual_len


def test_assess_lane_byte_only_missing():
    """末字节（异或校验道）单独缺失也算截断。"""
    a = assess_tape_length(_stream(2)[:-1])
    assert a.truncated
    assert a.tail_len == BW - 1


def test_parser_flags_xor_truncated_not_garbage():
    parsed = parse_comb_buffer(_truncated())
    assert not parsed.ok
    assert "xor_truncated" in parsed.scrap_reasons
    assert "trailing_garbage" not in parsed.scrap_reasons
    assert parsed.tape is not None and parsed.tape.truncated


def test_parser_random_tail_stays_trailing_garbage():
    parsed = parse_comb_buffer(_stream(1) + b"\xde\xad\xbe\xef")
    assert "trailing_garbage" in parsed.scrap_reasons
    assert "xor_truncated" not in parsed.scrap_reasons


# ---------- 截断告警面 + 正式块写入面 ----------

def test_feed_truncated_boxes_scrap_and_blocks_formal(client, token):
    baseline = _formal_count(client, token)
    feed = _feed(client, token, _truncated(), f"班次{SHIFT} 带号{BAND}")
    assert feed["parse_ok"] is False
    assert "xor_truncated" in feed["scrap_reasons"]
    assert feed["tape"]["truncated"] is True
    assert feed["formal_gate"] == "blocked:xor_truncated"

    # 废块匣：截断原因归档，带尾点亮
    scrap = client.get("/api/scrap/box", headers=_h(token)).json()
    rows = [s for s in scrap if s["feed_id"] == feed["feed_id"] and s["reason_code"] == "xor_truncated"]
    assert rows, "废块匣无截断原因"
    assert f"带尾={32 + 2 * BW}" in rows[0]["detail"]

    # 切削迹：带长判定同源落库
    tr = _trace_of(client, token, feed["feed_id"])
    assert tr["preview_ok"] is False
    assert tr["tape_verdict"] == "xor_truncated"
    assert tr["summary"]["tape"]["verdict"] == "xor_truncated"

    # 带长确认：截断带确认失败，不得晋升
    c = client.post(f"/api/spindle/traces/{tr['id']}/confirm-length", headers=_h(token))
    assert c.status_code == 200
    assert c.json()["confirmed"] is False
    assert c.json()["reason"] == "xor_truncated"

    # 正式册：提案被拒且零增
    p = client.post("/api/spindle/formal/propose", headers=_h(token),
                    json={"trace_id": tr["id"], "book_no": BAND, "version": 2})
    body = p.json()
    assert body["ok"] is False and body["error"] == "xor_truncated"
    assert body["formal_mutated"] is False
    assert _formal_count(client, token) == baseline


def test_clean_tape_confirm_then_single_posting(client, token):
    baseline = _formal_count(client, token)
    feed = _feed(client, token, _stream(3), "干净带-单次入账")
    tr = _trace_of(client, token, feed["feed_id"])
    assert tr["tape_verdict"] == "clean"

    # 确认前提案：零增
    p0 = client.post("/api/spindle/formal/propose", headers=_h(token),
                     json={"trace_id": tr["id"], "book_no": "FC-PRE", "version": 2}).json()
    assert p0["ok"] is False and p0["error"] == "length_unconfirmed"
    assert _formal_count(client, token) == baseline

    # 确认后一次入账；重复提案幂等
    c = client.post(f"/api/spindle/traces/{tr['id']}/confirm-length", headers=_h(token)).json()
    assert c["confirmed"] is True
    p1 = client.post("/api/spindle/formal/propose", headers=_h(token),
                     json={"trace_id": tr["id"], "book_no": "FC-ONE", "version": 2}).json()
    assert p1["ok"] is True and p1["status"] == "posted"
    p2 = client.post("/api/spindle/formal/propose", headers=_h(token),
                     json={"trace_id": tr["id"], "book_no": "FC-ONE", "version": 2}).json()
    assert p2["ok"] is True and p2["status"] == "already_posted"
    assert p2["formal_id"] == p1["formal_id"]
    assert _formal_count(client, token) == baseline + 1


def test_concurrent_double_loom_same_truncated_tape(client, token):
    """双织机同时写同一截断带：正式册零增，废块匣各记截断。"""
    baseline = _formal_count(client, token)
    raw = _truncated()
    results = []

    def loom(name):
        feed = _feed(client, token, raw, f"班次{SHIFT} 带号{BAND} 织机{name}")
        tr = _trace_of(client, token, feed["feed_id"])
        client.post(f"/api/spindle/traces/{tr['id']}/confirm-length", headers=_h(token))
        p = client.post("/api/spindle/formal/propose", headers=_h(token),
                        json={"trace_id": tr["id"], "book_no": BAND, "version": 2}).json()
        results.append(p)

    threads = [threading.Thread(target=loom, args=(n,)) for n in ("甲", "乙")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(not p["ok"] and p["error"] == "xor_truncated" for p in results)
    assert _formal_count(client, token) == baseline


def test_concurrent_propose_clean_tape_single_row(client, token):
    """双织机争用同一干净带：正式册不多行。"""
    baseline = _formal_count(client, token)
    feed = _feed(client, token, _stream(2), "干净带-争用")
    tr = _trace_of(client, token, feed["feed_id"])
    client.post(f"/api/spindle/traces/{tr['id']}/confirm-length", headers=_h(token))
    out = []

    def propose():
        out.append(client.post("/api/spindle/formal/propose", headers=_h(token),
                               json={"trace_id": tr["id"], "book_no": "FC-RACE", "version": 2}).json())

    threads = [threading.Thread(target=propose) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(p["ok"] for p in out)
    assert len({p["formal_id"] for p in out}) == 1
    assert _formal_count(client, token) == baseline + 1


# ---------- 温升内存板（告警面同源） ----------

def test_heat_board_kit_light_off_for_truncated(client, token):
    r = client.post("/api/heat/sample", headers=_h(token),
                    json={"loom_id": 1, "mem_kb": 640, "threshold_kb": 1024,
                          "chunk_hex": [_truncated().hex()]})
    body = r.json()
    assert body["kit_green"] is False, "截断块齐套灯必须灭"
    assert body["tape_verdict"] == "xor_truncated"
    board = client.get("/api/heat/board", headers=_h(token)).json()
    row = next(b for b in board if b["id"] == body["id"])
    assert row["tape_verdict"] == "xor_truncated"
    assert row["kit_green"] == 0


def test_heat_board_clean_tape_stays_green(client, token):
    r = client.post("/api/heat/sample", headers=_h(token),
                    json={"loom_id": 2, "mem_kb": 640, "threshold_kb": 1024,
                          "chunk_hex": [_stream(2).hex()]})
    body = r.json()
    assert body["kit_green"] is True
    assert body["tape_verdict"] == "clean"


# ---------- 三面同源一致 ----------

def test_three_surfaces_consistent(client, token):
    baseline = _formal_count(client, token)
    feed = _feed(client, token, _truncated(), f"班次{SHIFT} 带号{BAND}-三面")
    tr = _trace_of(client, token, feed["feed_id"])
    heat = client.post("/api/heat/sample", headers=_h(token),
                       json={"loom_id": 3, "mem_kb": 100, "threshold_kb": 1024,
                             "chunk_hex": [_truncated().hex()]}).json()
    scrap = client.get("/api/scrap/box", headers=_h(token)).json()
    scrap_codes = {s["reason_code"] for s in scrap if s["feed_id"] == feed["feed_id"]}

    # 长度面 == 告警面 == 写入面，同出一个判定
    assert tr["tape_verdict"] == "xor_truncated"
    assert "xor_truncated" in scrap_codes
    assert heat["tape_verdict"] == "xor_truncated" and heat["kit_green"] is False
    p = client.post("/api/spindle/formal/propose", headers=_h(token),
                    json={"trace_id": tr["id"], "book_no": BAND, "version": 2}).json()
    assert p["error"] == "xor_truncated"
    assert _formal_count(client, token) == baseline


# ---------- 第 6 刀端点 ----------

def test_cut06_info_and_run(client, token):
    info = client.get("/api/cuts/06/info", headers=_h(token)).json()
    assert info["status"] == "implemented"
    assert info["writes_formal"] is False

    baseline = _formal_count(client, token)
    r = client.post("/api/cuts/06/run", headers=_h(token),
                    json={"sample_hex": _truncated().hex(), "note": f"班次{SHIFT} 带号{BAND}"})
    body = r.json()
    assert body["status"] == "rejected"
    assert body["tape"]["truncated"] is True
    assert body["formal_blocked"] is True
    assert body["formal_mutated"] is False
    assert "xor_truncated" in body["scrap_reasons"]
    assert _formal_count(client, token) == baseline


def test_cut06_run_clean_sample_not_blocked(client, token):
    r = client.post("/api/cuts/06/run", headers=_h(token),
                    json={"sample_hex": _stream(2).hex(), "note": "干净样本"})
    body = r.json()
    assert body["status"] == "checked"
    assert body["formal_blocked"] is False
    assert body["formal_mutated"] is False


def test_cut06_run_without_sample_keeps_pending(client, token):
    r = client.post("/api/cuts/06/run", headers=_h(token), json={"note": "空手"})
    assert r.json()["status"] == "pending"


# ---------- 压测烟感：截断样本连写，进程保持可响应 ----------

def test_truncated_write_burst_stays_responsive(client, token):
    import time

    baseline = _formal_count(client, token)
    raw = _truncated().hex()
    start = time.monotonic()
    for i in range(40):
        r = client.post("/api/loom/feed", headers=_h(token),
                        json={"label": f"压测截断样本{i}", "raw_hex": raw})
        assert r.status_code == 200
        assert r.json()["formal_gate"] == "blocked:xor_truncated"
    elapsed = time.monotonic() - start
    assert elapsed < 20.0, f"40 笔截断写入耗时 {elapsed:.1f}s 超预算"
    assert client.get("/health").status_code == 200
    assert _formal_count(client, token) == baseline
