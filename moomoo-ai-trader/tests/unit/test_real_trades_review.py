"""真实账户只读复盘工具：完整交易的划分、做空、手续费缺失、不默认选账户、不含下单或解锁调用。"""
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "real_trades_review.py"


def _mod():
    spec = importlib.util.spec_from_file_location("real_trades_review", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


DEALS = [
    {"code": "US.SOXL", "name": "SOXL", "side": "BUY", "qty": 25, "price": 40.0, "time": "2026-11-03 22:40:00", "order_id": "1"},
    {"code": "US.SOXL", "name": "SOXL", "side": "SELL", "qty": 25, "price": 36.0, "time": "2026-11-05 22:31:00", "order_id": "2"},
    {"code": "US.SOXL", "name": "SOXL", "side": "BUY", "qty": 10, "price": 35.0, "time": "2026-11-10 23:00:00", "order_id": "3"},
    {"code": "US.SOXL", "name": "SOXL", "side": "BUY", "qty": 10, "price": 34.0, "time": "2026-11-11 23:00:00", "order_id": "4"},
    {"code": "US.SOXL", "name": "SOXL", "side": "SELL", "qty": 20, "price": 41.4, "time": "2026-11-14 23:00:00", "order_id": "5"},
    {"code": "US.SOXL", "name": "SOXL", "side": "BUY", "qty": 5, "price": 42.0, "time": "2026-11-20 23:00:00", "order_id": "6"},
    {"code": "US.TSLA", "name": "TSLA", "side": "SELL_SHORT", "qty": 1, "price": 300.0, "time": "2026-11-01 23:00:00", "order_id": "7"},
    {"code": "US.TSLA", "name": "TSLA", "side": "BUY_BACK", "qty": 1, "price": 290.0, "time": "2026-11-02 23:00:00", "order_id": "8"},
]
FEES = {"1": 1.0, "2": 1.0, "3": 1.0, "4": 1.0, "5": 1.0, "6": 1.0, "7": 1.0}  # 订单 8 查不到手续费


def test_cycles_summary_and_report():
    r = _mod()
    cycles = r.build_cycles(DEALS, FEES)
    soxl = [c for c in cycles if c["code"] == "US.SOXL"]
    assert soxl[0]["gross_pnl"] == -100.0 and soxl[0]["net_pnl"] == -102.0 and soxl[0]["return_pct"] == -10.2
    assert soxl[1]["gross_pnl"] == 138.0 and soxl[1]["fees"] == 3.0 and soxl[1]["fills"] == 3  # 分两次买入算同一笔
    assert soxl[2]["closed"] is False and soxl[2]["open_qty"] == 5
    tsla = next(c for c in cycles if c["code"] == "US.TSLA")
    assert tsla["direction"] == "做空" and tsla["gross_pnl"] == 10.0 and tsla["fees_complete"] is False
    s = r.summarize(cycles)
    assert (s["closed_trades"], s["wins"], s["losses"]) == (3, 2, 1)
    assert s["fees_complete"] is False and s["losses_worse_than_10pct"] == 1
    md = r.report_md(s, cycles, [], {"account": "****1234", "start": "2026-08-05", "end": "2026-12-03", "code": "",
                                     "generated_at": "x"})
    assert "****1234" in md and "未平仓" in md and "部分订单查不到手续费" in md


def test_read_only_and_never_defaults_to_an_account():
    r = _mod()
    assert r.mask(123456789) == "****6789"
    assert r.main(["--acc-tail", "12"]) == 2  # 必须由用户给出完整的末 4 位
    src = SCRIPT.read_text(encoding="utf-8")
    for call in ("unlock_trade(", "place_order(", "modify_order(", "cancel_order(", "cancel_all_order("):
        assert call not in src, call
