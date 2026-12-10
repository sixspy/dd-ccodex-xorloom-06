import importlib

import pytest


@pytest.mark.parametrize("no", range(1, 16))
def test_cut_diagnose_hooks(no: int):
    pkg = importlib.import_module(f"xorloom.comb.cuts.cut_{no:02d}_{_code(no)}")
    out = pkg.diagnose_buffer(b"\x00\x01COMB")
    assert out["cut_no"] == no
    if no == 6:
        # 第 6 刀主链路已落地：离线诊断钩输出真实量带判定
        assert out["pending_only"] is False
        assert out["writes_formal"] is False
        assert out["verdict"] == "header_short"
        assert out["truncated"] is False
    else:
        assert out["pending_only"] is True


def _code(no: int) -> str:
    from xorloom.cut_registry import cut_meta

    meta = cut_meta(no)
    assert meta
    return str(meta["code"])
