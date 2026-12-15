"""Reconcile OKX Demo USDT realized equity against local SQLite pod_fills ledger.

Usage:
    PYTHONPATH=. .venv/bin/python scripts/reconcile_fills.py [--user-id 1] [--initial-balance 5000] [--apply]
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import sqlite3
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from fills_db import FillsDB  # noqa: E402
from web import state as st  # noqa: E402
from web.routers.desk import fetch_okx_funding_bills  # noqa: E402
from web.routers.desk import sync_okx_funding_bills  # noqa: E402

MANUAL_SOL_TRADE_ID = "reconcile_manual_sol_4185013753535492097"
LEGACY_DELTA_TRADE_ID = "reconcile_legacy_pre_1211"


def _fetch_okx_usdt_eq_upl(user_id: int) -> tuple[float, float]:
    res = st.okx_demo_signed_request(
        user_id,
        "GET",
        "/api/v5/account/balance?ccy=USDT",
        None,
        timeout=8.0,
    )
    if str(res.get("code") or "0") != "0":
        raise RuntimeError(res.get("msg") or f"OKX balance error code={res.get('code')}")
    for row in res.get("data") or []:
        for det in row.get("details") or []:
            if str(det.get("ccy") or "").upper() == "USDT":
                return float(det.get("eq") or 0.0), float(det.get("upl") or 0.0)
    raise RuntimeError("OKX 账户余额返回中未找到 USDT 明细")


def _query_base_net_pnl(db_path: Path) -> tuple[float, set[str]]:
    if not db_path.exists():
        return 0.0, set()
    with sqlite3.connect(str(db_path), timeout=10.0) as conn:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(COALESCE(net_pnl_usdt, COALESCE(realized_pnl_usdt, 0.0) - fee_usdt)), 0.0)
            FROM pod_fills
            WHERE COALESCE(trade_id, '') NOT IN (?, ?);
            """,
            (MANUAL_SOL_TRADE_ID, LEGACY_DELTA_TRADE_ID),
        ).fetchone()
        funding_rows = conn.execute(
            "SELECT trade_id FROM pod_fills WHERE trade_id LIKE 'okx_funding_%';"
        ).fetchall()
    return float(row[0] or 0.0) if row else 0.0, {str(r[0]) for r in funding_rows if r and r[0]}


def main() -> int:
    parser = argparse.ArgumentParser(description="对账并校准 pod_fills 与 OKX 账户净盈亏")
    parser.add_argument("--user-id", type=int, default=1, help="用户 ID（默认 1）")
    parser.add_argument("--initial-balance", type=float, default=5000.0, help="账户初始本金 USDT（默认 5000）")
    parser.add_argument("--manual-sol-pnl", type=float, default=2.74, help="手动平旧逐仓 SOL 净盈亏（默认 2.74）")
    parser.add_argument("--apply", action="store_true", help="确认写入数据库（默认仅预览 dry-run）")
    args = parser.parse_args()

    st.users_db.init_db()
    user = st.users_db.get_user_by_id(args.user_id)
    if user is None:
        print(f"错误: 未找到用户 id={args.user_id}", file=sys.stderr)
        return 1
    ws = st.tenant_ws(user)
    db = FillsDB(ws.fills_db_path)
    db.init_db()

    eq, upl = _fetch_okx_usdt_eq_upl(user.id)
    realized_eq = round(eq - upl, 4)
    target_net_pnl = round(realized_eq - float(args.initial_balance), 4)

    if args.apply:
        funding_stats = sync_okx_funding_bills(user.id, ws.fills_db_path)
        base_net_pnl, _ = _query_base_net_pnl(ws.fills_db_path)
        pending_funding_pnl = 0.0
    else:
        bills = fetch_okx_funding_bills(user.id)
        base_net_pnl, existing_funding_ids = _query_base_net_pnl(ws.fills_db_path)
        new_cnt = 0
        skip_cnt = 0
        pending_funding_pnl = 0.0
        total_funding_pnl = 0.0
        for row in bills:
            bid = str(row.get("billId") or "").strip()
            if not bid:
                continue
            raw_chg = row.get("balChg")
            if raw_chg in (None, ""):
                raw_chg = row.get("pnl")
            bal_chg = float(raw_chg or 0.0)
            if abs(bal_chg) <= 1e-9:
                continue
            total_funding_pnl += bal_chg
            if f"okx_funding_{bid}" in existing_funding_ids:
                skip_cnt += 1
            else:
                new_cnt += 1
                pending_funding_pnl += bal_chg
        funding_stats = {
            "fetched": len(bills),
            "inserted": new_cnt,
            "skipped": skip_cnt,
            "inserted_pnl_usdt": round(pending_funding_pnl, 4),
            "total_funding_usdt": round(total_funding_pnl, 4),
        }

    effective_base = round(base_net_pnl + pending_funding_pnl, 4)
    manual_sol_pnl = round(float(args.manual_sol_pnl), 4)
    legacy_delta = round(target_net_pnl - (effective_base + manual_sol_pnl), 4)

    mode_label = "执行写入 (--apply)" if args.apply else "预览模式 (dry-run，未改库)"
    print(f"=== Quant Lab 账本对账 [{mode_label}] | user={user.id} ({user.username}) ===")
    print(f"1. OKX USDT 总权益: {eq:.4f} U | 未实现浮盈: {upl:+.4f} U | 已实现权益: {realized_eq:.4f} U")
    print(f"2. 初始本金: {args.initial_balance:.2f} U -> 目标净盈亏: {target_net_pnl:+.4f} U")
    print(
        f"3. 8h 资金费率账单: 拉取 {funding_stats['fetched']} 条 | "
        f"{'新增' if args.apply else '待新增'} {funding_stats['inserted']} 笔 ({funding_stats['inserted_pnl_usdt']:+.4f} U) | "
        f"已有 {funding_stats['skipped']} 笔"
    )
    print(f"4. 除校准项外的账本净盈亏: {effective_base:+.4f} U")
    print(f"5. 校准项 A (手动平旧逐仓 SOL #4185013753535492097): {manual_sol_pnl:+.4f} U")
    print(f"6. 校准项 B (12-11前旧多仓均价差与期初盈余调整): {legacy_delta:+.4f} U")

    if not args.apply:
        projected = round(effective_base + manual_sol_pnl + legacy_delta, 4)
        print(f"预览结果: 写入后总净盈亏将为 {projected:+.4f} U（与目标差值 {projected - target_net_pnl:+.4f} U）")
        print("如需正式写入，请追加 --apply 参数运行。")
        return 0

    sol_ts_utc = "2026-12-14T05:18:00+00:00"
    legacy_ts_utc = "2026-12-10T16:00:00+00:00"
    st_a = db.upsert_adjustment(
        {
            "ts_utc": sol_ts_utc,
            "ts_ns": int(datetime.fromisoformat(sol_ts_utc).timestamp() * 1_000_000_000),
            "pod_id": "__reconcile__",
            "pod_name": "账户对账校准",
            "coin": "SOL",
            "instrument_id": "SOL-USDT-SWAP",
            "strategy_id": "reconcile",
            "side": "ADJUST",
            "action": "ADJUSTMENT",
            "reason": "手动平旧逐仓SOL遗留单 (OKX #4185013753535492097)",
            "order_type": "RECONCILE",
            "liquidity": "",
            "qty": 0.0,
            "price": 0.0,
            "notional_usdt": 0.0,
            "fee_usdt": 0.0,
            "realized_pnl_usdt": manual_sol_pnl,
            "net_pnl_usdt": manual_sol_pnl,
            "pos_before": 0.0,
            "pos_after": 0.0,
            "entry_price_after": None,
            "equity_after": None,
            "venue_order_id": "",
            "trade_id": MANUAL_SOL_TRADE_ID,
            "source": "reconcile",
        }
    )
    st_b = db.upsert_adjustment(
        {
            "ts_utc": legacy_ts_utc,
            "ts_ns": int(datetime.fromisoformat(legacy_ts_utc).timestamp() * 1_000_000_000),
            "pod_id": "__reconcile__",
            "pod_name": "账户对账校准",
            "coin": "",
            "instrument_id": "USDT",
            "strategy_id": "reconcile",
            "side": "ADJUST",
            "action": "ADJUSTMENT",
            "reason": "12-11前旧多仓均价差与期初账本对账校准",
            "order_type": "RECONCILE",
            "liquidity": "",
            "qty": 0.0,
            "price": 0.0,
            "notional_usdt": 0.0,
            "fee_usdt": 0.0,
            "realized_pnl_usdt": legacy_delta,
            "net_pnl_usdt": legacy_delta,
            "pos_before": 0.0,
            "pos_after": 0.0,
            "entry_price_after": None,
            "equity_after": None,
            "venue_order_id": "",
            "trade_id": LEGACY_DELTA_TRADE_ID,
            "source": "reconcile",
        }
    )
    summary = db.query_fills(limit=5, group_orders=True)["summary"]
    diff = round(float(summary["net_pnl_usdt"]) - target_net_pnl, 4)
    print(f"写入状态: SOL校准={st_a}, 历史校准={st_b}")
    print(
        f"核对结果: 交易 {summary['total_fills']} 笔 (胜率 {summary['win_rate_pct']}%) | "
        f"已实现毛利 {summary['realized_pnl_usdt']:+.4f} U | "
        f"手续费 -{summary['total_fees_usdt']:.4f} U | "
        f"资金费率/校准 {summary['adjust_pnl_usdt']:+.4f} U ({summary['adjust_count']} 笔) | "
        f"总净盈亏 {summary['net_pnl_usdt']:+.4f} U | 差值 {diff:+.4f} U"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
