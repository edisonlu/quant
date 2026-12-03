"""Backtest 20% base position + 2% geometric grid + 5x leverage on OKX BTC-USDT-SWAP."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from backtest_perp_trend import load_1h_csv
from backtest_perp_trend import load_funding_csv


@dataclass
class GridLot:
    level_k: int
    qty: float
    entry_px: float
    target_px: float


@dataclass
class GridResult:
    period: str
    variant: str
    status: str
    start_usdt: float
    end_usdt: float
    net_ret_pct: float
    max_dd_pct: float
    grid_profit: float
    base_pnl: float
    total_fees: float
    net_funding: float
    grid_round_trips: int
    win_rate_pct: float


def _floor_okx_btc(raw_qty: float) -> float:
    return round(math.floor(raw_qty / 0.0001 + 1e-12) * 0.0001, 4)


def run_grid_backtest(
    period: str,
    variant: str,
    df_1h: pd.DataFrame,
    df_funding: pd.DataFrame,
    starting_usdt: float = 1_000.0,
    base_margin_pct: float = 0.20,
    grid_margin_pct: float = 0.05,
    grid_step_pct: float = 0.02,
    leverage: float = 5.0,
    max_down_grids: int = 12,
    maint_margin_rate: float = 0.005,
    stop_loss_dd_pct: float | None = None,
) -> GridResult:
    """Simulate long-biased base position + 2% buy-low/sell-high grid on 5x leverage."""
    maker_fee = 0.0002
    taker_fee = 0.0005
    slip_rate = 0.0001

    funding_map = {ts: float(r["funding_rate"]) for ts, r in df_funding.iterrows()}

    p0 = float(df_1h["close"].iloc[0])
    cash = starting_usdt

    # Open 20% base position at 5x leverage.
    base_notional = starting_usdt * base_margin_pct * leverage
    base_qty = _floor_okx_btc(base_notional / p0)
    base_entry_px = p0
    base_fee = base_qty * p0 * (taker_fee + slip_rate)
    cash -= base_fee

    anchor_px = p0
    open_lots: list[GridLot] = []

    total_fees = base_fee
    net_funding = 0.0
    grid_profit = 0.0
    grid_round_trips = 0
    winning_closes = 0
    total_closes = 0
    status = "存活"

    peak_eq = starting_usdt
    max_dd_pct = 0.0

    def equity_at(px: float) -> float:
        upnl_base = base_qty * (px - base_entry_px)
        upnl_grid = sum(lot.qty * (px - lot.entry_px) for lot in open_lots)
        return cash + upnl_base + upnl_grid

    def notional_at(px: float) -> float:
        return (base_qty + sum(lot.qty for lot in open_lots)) * px

    def entry_notional() -> float:
        return base_qty * base_entry_px + sum(lot.qty * lot.entry_px for lot in open_lots)

    halted = False
    for ts, row in df_1h.iterrows():
        if halted:
            break

        high = float(row["high"])
        low = float(row["low"])
        close = float(row["close"])

        # 1. Check maintenance-margin liquidation at bar low.
        worst_eq = equity_at(low)
        worst_notional = notional_at(low)
        if worst_notional > 0.0 and worst_eq <= worst_notional * maint_margin_rate:
            cash = 0.0
            base_qty = 0.0
            open_lots.clear()
            max_dd_pct = -100.0
            status = f"爆仓 @ {ts.strftime('%Y-%m-%d')} (${low:,.0f})"
            halted = True
            break

        # 2. Check optional account drawdown stop-loss.
        if stop_loss_dd_pct is not None and worst_eq <= starting_usdt * (1.0 - stop_loss_dd_pct):
            stop_px = low
            close_qty = base_qty + sum(lot.qty for lot in open_lots)
            close_fee = close_qty * stop_px * (taker_fee + slip_rate)
            realized_base = base_qty * (stop_px - base_entry_px)
            realized_grid = sum(lot.qty * (stop_px - lot.entry_px) for lot in open_lots)
            cash += realized_base + realized_grid - close_fee
            total_fees += close_fee
            grid_profit += realized_grid
            total_closes += len(open_lots) + (1 if base_qty > 0 else 0)
            winning_closes += sum(1 for lot in open_lots if stop_px > lot.entry_px) + (
                1 if stop_px > base_entry_px else 0
            )
            base_qty = 0.0
            open_lots.clear()
            dd_now = ((max(cash, 0.0) / peak_eq) - 1.0) * 100.0
            max_dd_pct = min(max_dd_pct, dd_now)
            status = f"触发止损 @ {ts.strftime('%Y-%m-%d')} (${stop_px:,.0f})"
            halted = True
            break

        # 3. Close any grid lots whose +2% take-profit limit target was reached.
        still_open: list[GridLot] = []
        for lot in open_lots:
            if high >= lot.target_px:
                gross = lot.qty * (lot.target_px - lot.entry_px)
                fee = lot.qty * lot.target_px * maker_fee
                cash += gross - fee
                total_fees += fee
                grid_profit += gross
                grid_round_trips += 1
                total_closes += 1
                if gross > fee:
                    winning_closes += 1
            else:
                still_open.append(lot)
        open_lots = still_open

        # 4. If no grid lots are open and price rallied >= +2% above anchor, trail anchor up.
        if not open_lots:
            while anchor_px * (1.0 + grid_step_pct) <= high:
                anchor_px *= 1.0 + grid_step_pct

        # 5. Open grid buy lots on 2% pullbacks below anchor_px (up to max_down_grids).
        active_ks = {lot.level_k for lot in open_lots}
        for k in range(1, max_down_grids + 1):
            if k in active_ks:
                continue
            buy_px = anchor_px / ((1.0 + grid_step_pct) ** k)
            if low <= buy_px:
                eq_now = equity_at(buy_px)
                used_margin = entry_notional() / leverage
                grid_margin = starting_usdt * grid_margin_pct
                if eq_now - used_margin < grid_margin:
                    continue
                qty = _floor_okx_btc((grid_margin * leverage) / buy_px)
                if qty < 0.0001:
                    continue
                fee = qty * buy_px * maker_fee
                cash -= fee
                total_fees += fee
                open_lots.append(
                    GridLot(
                        level_k=k,
                        qty=qty,
                        entry_px=buy_px,
                        target_px=buy_px * (1.0 + grid_step_pct),
                    )
                )

        # 6. Apply 8h perpetual funding cashflow.
        if ts in funding_map:
            rate = funding_map[ts]
            cf = -(base_qty + sum(lot.qty for lot in open_lots)) * close * rate
            cash += cf
            net_funding += cf

        eq_close = equity_at(close)
        if eq_close > peak_eq:
            peak_eq = eq_close
        dd_now = ((eq_close / peak_eq) - 1.0) * 100.0
        if dd_now < max_dd_pct:
            max_dd_pct = dd_now

    # Settle remaining positions at period end if still alive.
    last_close = float(df_1h["close"].iloc[-1])
    base_pnl = 0.0
    if not halted:
        close_qty = base_qty + sum(lot.qty for lot in open_lots)
        close_fee = close_qty * last_close * (taker_fee + slip_rate)
        base_pnl = base_qty * (last_close - base_entry_px)
        rem_grid_pnl = sum(lot.qty * (last_close - lot.entry_px) for lot in open_lots)
        cash += base_pnl + rem_grid_pnl - close_fee
        total_fees += close_fee
        grid_profit += rem_grid_pnl
        if base_qty > 0:
            total_closes += 1
            if base_pnl > 0:
                winning_closes += 1
        for lot in open_lots:
            total_closes += 1
            if last_close > lot.entry_px:
                winning_closes += 1
    else:
        # In liquidation / stop-loss cases, attribute remaining net change after grid_profit/fees/funding.
        base_pnl = (cash - starting_usdt) - grid_profit + total_fees - net_funding

    end_usdt = max(cash, 0.0)
    net_ret_pct = ((end_usdt - starting_usdt) / starting_usdt) * 100.0
    win_rate_pct = (winning_closes / total_closes * 100.0) if total_closes > 0 else 0.0

    return GridResult(
        period=period,
        variant=variant,
        status=status,
        start_usdt=round(starting_usdt, 2),
        end_usdt=round(end_usdt, 2),
        net_ret_pct=round(net_ret_pct, 2),
        max_dd_pct=round(max_dd_pct, 2),
        grid_profit=round(grid_profit, 2),
        base_pnl=round(base_pnl, 2),
        total_fees=round(total_fees, 2),
        net_funding=round(net_funding, 2),
        grid_round_trips=grid_round_trips,
        win_rate_pct=round(win_rate_pct, 2),
    )


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    okx_2026_fund = Path("data/OKX-BTC-SWAP-funding-2026-combined.csv")
    if not okx_2026_fund.exists():
        okx_2026_fund = Path("data/BTCUSDT-funding-2026.csv")

    datasets = [
        ("2024", load_1h_csv(Path("data/OKX-BTC-SWAP-1h-2024.csv")), load_funding_csv(Path("data/BTCUSDT-funding-2024.csv"))),
        ("2026-YTD", load_1h_csv(Path("data/OKX-BTC-SWAP-1h-2026.csv")), load_funding_csv(okx_2026_fund)),
    ]

    variants = [
        ("Grid-Standard (20%底仓 + 每格5%×5x, 无止损)", 0.05, 12, None),
        ("Grid-Conservative (20%底仓 + 每格2%×5x, 无止损)", 0.02, 12, None),
        ("Grid-WithStop (20%底仓 + 每格2.5%×5x, 20%止损)", 0.025, 12, 0.20),
    ]

    rows: list[dict] = []
    for period, df_1h, df_fund in datasets:
        for name, g_pct, max_g, stop_dd in variants:
            res = run_grid_backtest(
                period=period,
                variant=name,
                df_1h=df_1h,
                df_funding=df_fund,
                grid_margin_pct=g_pct,
                max_down_grids=max_g,
                stop_loss_dd_pct=stop_dd,
            )
            rows.append(res.__dict__)

    df_out = pd.DataFrame(rows)
    out_path = Path("output/grid_backtest_summary.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df_out.to_csv(out_path, index=False)

    cols = [
        "period", "variant", "status", "end_usdt", "net_ret_pct",
        "max_dd_pct", "grid_profit", "base_pnl", "fees_usdt" if "fees_usdt" in df_out else "total_fees",
        "net_funding", "grid_round_trips", "win_rate_pct",
    ]
    print("\n" + "=" * 124)
    print("OKX BTC-USDT-SWAP 20% Base + 2% Grid + 5x Leverage Backtest (Initial: 1,000.00 USDT)")
    print("=" * 124)
    print(df_out[cols].to_string(index=False))
    print(f"\nSaved to {out_path.resolve()}")


if __name__ == "__main__":
    main()
