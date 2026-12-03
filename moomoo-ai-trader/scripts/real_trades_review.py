"""真实账户交易复盘（只读）——在用户的 Mac 上运行，连接已经登录的 moomoo OpenD。

只读保证：本脚本只调用 get_acc_list、history_deal_list_query、position_list_query、order_fee_query 四个查询接口；
不调用 unlock_trade，也不调用任何下单、改单、撤单接口，所以不需要、也不会使用交易密码。
报告里不出现完整账户号码（只显示末 4 位），不读取 .env 或任何密钥。

用法（在装有 moomoo-api 的 Python 里，例如项目的 .venv）：
  1) 先列出账户（只显示末 4 位）：
     python real_trades_review.py --list-accounts
  2) 由用户本人指定要复盘的真实账户末 4 位（不会默认选第一个账户）：
     python real_trades_review.py --acc-tail 1234 --days 120 --out <输出文件夹>
     可加 --code US.SOXL 只看某一只。
输出：<输出文件夹>/real_trades_review.md（给人看）和 real_trades_review.json（给 Claude 复盘）。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

READ_ONLY_CALLS = ("get_acc_list", "history_deal_list_query", "position_list_query", "order_fee_query")
INCREASE = {"BUY", "BUY_BACK"}
DECREASE = {"SELL", "SELL_SHORT"}


def mask(acc_id) -> str:
    s = str(acc_id)
    return "****" + s[-4:] if len(s) >= 4 else "****"


def side_name(v) -> str:
    return str(v).split(".")[-1].upper()


# ------------------------------------------------------------------ 计算（不依赖 moomoo，便于测试）
def build_cycles(deals: list[dict], fees_by_order: dict[str, float]) -> list[dict]:
    """把成交按股票分组，从「空仓 → 有仓 → 回到空仓」算一笔完整交易（做空同样适用）。

    deals: [{code, name, side, qty, price, time, order_id}]，时间升序。
    返回每笔完整交易（以及仍未平仓的部分）：买入/卖出金额、毛盈亏、手续费、净盈亏、收益率、持有时间。
    """
    out: list[dict] = []
    by_code: dict[str, list[dict]] = {}
    for d in sorted(deals, key=lambda x: x["time"]):
        by_code.setdefault(d["code"], []).append(d)
    for code, ds in by_code.items():
        pos, cyc = 0.0, None
        for d in ds:
            sign = 1 if d["side"] in INCREASE else -1 if d["side"] in DECREASE else 0
            if sign == 0:
                continue
            if cyc is None:
                cyc = {"code": code, "name": d.get("name", ""), "direction": "做多" if sign > 0 else "做空",
                       "open_time": d["time"], "buy_amount": 0.0, "sell_amount": 0.0, "orders": set(), "fills": 0}
            amt = d["qty"] * d["price"]
            if sign > 0:
                cyc["buy_amount"] += amt
            else:
                cyc["sell_amount"] += amt
            cyc["orders"].add(str(d.get("order_id", "")))
            cyc["fills"] += 1
            pos += sign * d["qty"]
            if abs(pos) < 1e-9:
                out.append(_close(cyc, d["time"], fees_by_order, closed=True))
                cyc, pos = None, 0.0
        if cyc is not None:
            c = _close(cyc, None, fees_by_order, closed=False)
            c["open_qty"] = pos
            out.append(c)
    return out


def _close(cyc: dict, close_time, fees_by_order: dict[str, float], *, closed: bool) -> dict:
    fees = [fees_by_order.get(o) for o in cyc["orders"]]
    fee = sum(f for f in fees if f is not None)
    gross = cyc["sell_amount"] - cyc["buy_amount"] if closed else None
    base = cyc["buy_amount"] if cyc["direction"] == "做多" else cyc["sell_amount"]
    hold = None
    if closed and close_time:
        try:
            hold = round((datetime.fromisoformat(close_time) - datetime.fromisoformat(cyc["open_time"])).total_seconds() / 86400, 2)
        except ValueError:
            hold = None
    return {
        "code": cyc["code"], "name": cyc["name"], "direction": cyc["direction"], "closed": closed,
        "open_time": cyc["open_time"], "close_time": close_time, "holding_days": hold, "fills": cyc["fills"],
        "buy_amount": round(cyc["buy_amount"], 2), "sell_amount": round(cyc["sell_amount"], 2),
        "gross_pnl": round(gross, 2) if gross is not None else None,
        "fees": round(fee, 2), "fees_complete": all(f is not None for f in fees),
        "net_pnl": round(gross - fee, 2) if gross is not None else None,
        "return_pct": round((gross - fee) / base * 100, 2) if gross is not None and base else None,
    }


def summarize(cycles: list[dict]) -> dict:
    closed = [c for c in cycles if c["closed"]]
    wins = [c for c in closed if c["net_pnl"] > 0]
    losses = [c for c in closed if c["net_pnl"] <= 0]
    gw = sum(c["net_pnl"] for c in wins)
    gl = -sum(c["net_pnl"] for c in losses)
    rets = [c["return_pct"] for c in closed if c["return_pct"] is not None]
    return {
        "closed_trades": len(closed), "open_positions": len(cycles) - len(closed),
        "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "gross_pnl": round(sum(c["gross_pnl"] for c in closed), 2),
        "fees": round(sum(c["fees"] for c in closed), 2),
        "net_pnl": round(sum(c["net_pnl"] for c in closed), 2),
        "profit_factor": round(gw / gl, 2) if gl > 0 else None,
        "avg_win": round(gw / len(wins), 2) if wins else None,
        "avg_loss": round(-gl / len(losses), 2) if losses else None,
        "best_return_pct": max(rets) if rets else None, "worst_return_pct": min(rets) if rets else None,
        "losses_worse_than_10pct": sum(1 for r in rets if r < -10),
        "fees_complete": all(c["fees_complete"] for c in closed),
    }


def report_md(summary: dict, cycles: list[dict], positions: list[dict], meta: dict) -> str:
    L = ["# 真实账户交易复盘（只读导出）", "",
         f"- 账户：{meta['account']}（只显示末 4 位）；区间：{meta['start']} ~ {meta['end']}；范围：{meta['code'] or '全部股票'}",
         f"- 导出时间：{meta['generated_at']}；只读：没有解锁交易，没有下单、改单、撤单", "",
         "## 总结", "",
         f"- 完整交易（买进到卖光算 1 笔）：{summary['closed_trades']} 笔，赚 {summary['wins']} 笔、亏 {summary['losses']} 笔，"
         f"胜率 {summary['win_rate_pct']}%",
         f"- 扣费前盈亏 {summary['gross_pnl']}；手续费 {summary['fees']}"
         + ("" if summary["fees_complete"] else "（部分订单查不到手续费，实际更高）")
         + f"；扣费后 **{summary['net_pnl']}**（交易币种）",
         f"- 盈亏比（总盈利 ÷ 总亏损）：{summary['profit_factor']}；平均每笔赚 {summary['avg_win']}，平均每笔亏 {summary['avg_loss']}",
         f"- 单笔最好 {summary['best_return_pct']}%，最差 {summary['worst_return_pct']}%；亏损超过 10% 的有 "
         f"{summary['losses_worse_than_10pct']} 笔（可能是止损被跳空穿过，或没有止损）",
         f"- 还没平仓：{summary['open_positions']} 笔", "",
         "## 每笔交易", "", "| 股票 | 方向 | 开始 | 结束 | 持有天数 | 成交次数 | 扣费前 | 手续费 | 扣费后 | 收益率 |",
         "|---|---|---|---|---:|---:|---:|---:|---:|---:|"]
    for c in cycles:
        L.append(f"| {c['code']} | {c['direction']} | {c['open_time']} | {c['close_time'] or '未平仓'} | {c['holding_days'] or ''} | "
                 f"{c['fills']} | {c['gross_pnl'] if c['gross_pnl'] is not None else ''} | {c['fees']} | "
                 f"{c['net_pnl'] if c['net_pnl'] is not None else ''} | {c['return_pct'] if c['return_pct'] is not None else ''} |")
    L += ["", "## 现有持仓", "", "| 股票 | 数量 | 成本价 | 现价 | 浮动盈亏 |", "|---|---:|---:|---:|---:|"]
    for p in positions:
        L.append(f"| {p['code']} | {p['qty']} | {p['cost_price']} | {p['price']} | {p['pl_val']} |")
    if not positions:
        L.append("| （无） | | | | |")
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------ 连接 OpenD（只读查询）
def _ctx(args):
    import moomoo as m

    return m, m.OpenSecTradeContext(filter_trdmarket=getattr(m.TrdMarket, args.market), host=args.host, port=args.port,
                                    security_firm=getattr(m.SecurityFirm, args.firm))


def _real_accounts(m, ctx) -> list[dict]:
    ret, df = ctx.get_acc_list()
    if ret != m.RET_OK:
        raise SystemExit(f"读取账户列表失败：{df}")
    return [r for r in df.to_dict("records") if str(r.get("trd_env", "")).upper().endswith("REAL")]


def list_accounts(args) -> int:
    m, ctx = _ctx(args)
    try:
        for r in _real_accounts(m, ctx):
            print(f"真实账户 {mask(r.get('acc_id'))}  类型 {r.get('acc_type', '')}  市场 {r.get('trdmarket_auth', '')}")
    finally:
        ctx.close()
    return 0


def export(args) -> int:
    m, ctx = _ctx(args)
    end = date.today() if not args.end else date.fromisoformat(args.end)
    start = end - timedelta(days=args.days) if not args.start else date.fromisoformat(args.start)
    try:
        accs = [r for r in _real_accounts(m, ctx) if str(r.get("acc_id", "")).endswith(args.acc_tail)]
        if len(accs) != 1:
            print(f"末 4 位 {args.acc_tail} 对应 {len(accs)} 个真实账户，请先用 --list-accounts 核对。")
            return 2
        acc_id = accs[0]["acc_id"]
        deals, seen = [], set()
        d0 = start
        while d0 <= end:  # 分段查询（每段 30 天），避免接口时间范围限制
            d1 = min(end, d0 + timedelta(days=29))
            ret, df = ctx.history_deal_list_query(code=args.code, start=f"{d0} 00:00:00", end=f"{d1} 23:59:59",
                                                  trd_env=m.TrdEnv.REAL, acc_id=acc_id)
            if ret != m.RET_OK:
                print(f"历史成交查询失败（{d0} ~ {d1}）：{df}")
                return 3
            for r in df.to_dict("records"):
                if r.get("deal_id") in seen:
                    continue
                seen.add(r.get("deal_id"))
                deals.append({"code": str(r.get("code")), "name": str(r.get("stock_name", "")), "side": side_name(r.get("trd_side")),
                              "qty": float(r.get("qty") or 0), "price": float(r.get("price") or 0),
                              "time": str(r.get("create_time"))[:19], "order_id": str(r.get("order_id"))})
            d0 = d1 + timedelta(days=1)
        fees: dict[str, float] = {}
        ids = sorted({d["order_id"] for d in deals})
        for i in range(0, len(ids), 400):
            try:
                ret, df = ctx.order_fee_query(order_id_list=ids[i:i + 400], trd_env=m.TrdEnv.REAL, acc_id=acc_id)
            except Exception as e:  # 旧版 SDK 或权限不足：手续费标为未知
                print(f"手续费查询不可用：{e}")
                break
            if ret == m.RET_OK:
                for r in df.to_dict("records"):
                    fees[str(r.get("order_id"))] = float(r.get("fee_amount") or 0)
        ret, pdf = ctx.position_list_query(code=args.code, trd_env=m.TrdEnv.REAL, acc_id=acc_id)
        positions = []
        if ret == m.RET_OK:
            for r in pdf.to_dict("records"):
                if float(r.get("qty") or 0):
                    positions.append({"code": str(r.get("code")), "qty": float(r.get("qty") or 0),
                                      "cost_price": r.get("cost_price"), "price": r.get("nominal_price"),
                                      "pl_val": r.get("pl_val")})
    finally:
        ctx.close()
    cycles = build_cycles(deals, fees)
    summary = summarize(cycles)
    meta = {"account": mask(acc_id), "start": str(start), "end": str(end), "code": args.code,
            "generated_at": datetime.now().isoformat(timespec="seconds"), "read_only_calls": READ_ONLY_CALLS}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "real_trades_review.md").write_text(report_md(summary, cycles, positions, meta), encoding="utf-8")
    (out / "real_trades_review.json").write_text(json.dumps({"meta": meta, "summary": summary, "trades": cycles,
                                                             "positions": positions}, ensure_ascii=False, indent=1,
                                                            default=str), encoding="utf-8")
    print(f"完成：{out / 'real_trades_review.md'}（{summary['closed_trades']} 笔完整交易）")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="真实账户交易复盘（只读）")
    ap.add_argument("--list-accounts", action="store_true")
    ap.add_argument("--acc-tail", default="", help="要复盘的真实账户末 4 位（由用户本人提供）")
    ap.add_argument("--code", default="", help="只看某一只，例如 US.SOXL；默认全部")
    ap.add_argument("--days", type=int, default=120)
    ap.add_argument("--start", default="")
    ap.add_argument("--end", default="")
    ap.add_argument("--market", default="US")
    ap.add_argument("--firm", default="FUTUMY")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=11111)
    ap.add_argument("--out", default="real_trades_review_out")
    args = ap.parse_args(argv)
    if args.list_accounts:
        return list_accounts(args)
    if len(args.acc_tail) != 4 or not args.acc_tail.isdigit():
        print("请用 --acc-tail 指定真实账户末 4 位（先运行 --list-accounts 查看）。不会默认选第一个账户。")
        return 2
    return export(args)


if __name__ == "__main__":
    sys.exit(main())
