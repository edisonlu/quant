"""Strategy B: Delta-neutral funding rate arbitrage backtests (Spot+Perp B1 & Cross-Exchange B2)."""

from __future__ import annotations

import argparse
import math
import sys
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import pandas as pd


@dataclass
class ArbBacktestResult:
    """Structured output for funding arbitrage simulations."""

    name: str
    start_equity: float
    end_equity: float
    net_pnl: float
    total_fees: float
    net_funding: float
    trades: int
    rebalances: int
    daily_equity: pd.Series


def _load_close_series(csv_path: Path) -> pd.Series:
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    return df["close"].astype(float)


def _load_funding_series(csv_path: Path) -> pd.Series:
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    return df["funding_rate"].astype(float)


def _floor_lot(raw_qty: float, lot_step: float, min_notional: float, price: float) -> float:
    if raw_qty <= 0 or price <= 0 or lot_step <= 0:
        return 0.0
    qty = math.floor(raw_qty / lot_step + 1e-12) * lot_step
    qty = round(qty, 8)
    if qty < lot_step - 1e-12 or qty * price < min_notional - 1e-9:
        return 0.0
    return qty


def _to_daily_equity(timestamps: list[pd.Timestamp], values: list[float]) -> pd.Series:
    s = pd.Series(values, index=pd.DatetimeIndex(timestamps, tz="UTC"))
    daily_grid = pd.date_range(
        start=s.index[0].ceil("1D"),
        end=s.index[-1].floor("1D"),
        freq="1D",
        tz="UTC",
    )
    eval_points = sorted({s.index[0], *daily_grid.tolist(), s.index[-1]})
    return pd.Series([float(s.asof(ts)) for ts in eval_points], index=pd.DatetimeIndex(eval_points, tz="UTC"))


def run_b1_spot_perp(
    name: str,
    spot_1h_path: Path,
    perp_1h_path: Path,
    funding_path: Path,
    filtered: bool = False,
    starting_usdt: float = 1_000.0,
    lot_step: float = 0.001,
    min_notional: float = 100.0,
) -> ArbBacktestResult:
    """Simulate Spot Long + Perp Short delta-neutral funding arbitrage (500U + 500U)."""
    spot = _load_close_series(spot_1h_path)
    perp = _load_close_series(perp_1h_path)
    funding = _load_funding_series(funding_path)

    # Restrict to verified funding window (+8h after last settlement) so missing months don't skew metrics.
    end_limit = min(spot.index[-1], perp.index[-1], funding.index[-1] + pd.Timedelta(hours=8))
    start_limit = max(spot.index[0], perp.index[0], funding.index[0])

    df = pd.DataFrame({"spot": spot, "perp": perp}).dropna()
    df = df.loc[(df.index >= start_limit) & (df.index <= end_limit)]
    if df.empty:
        raise ValueError("No overlapping timestamps for B1 spot+perp backtest")

    funding_sub = funding.loc[(funding.index >= df.index[0]) & (funding.index <= df.index[-1])]
    funding_map = {ts: float(rate) for ts, rate in funding_sub.items()}

    spot_cost_rate = 0.0010 + 0.0001  # Spot 0.10% taker + 1bp slip
    perp_cost_rate = 0.0005 + 0.0001  # Perp 0.05% taker + 1bp slip

    spot_cash = starting_usdt * 0.5
    perp_cash = starting_usdt * 0.5
    qty = 0.0
    perp_entry_px = 0.0
    anchor_px = 0.0
    total_fees = 0.0
    net_funding = 0.0
    trades = 0
    rebalances = 0
    trailing_rates: deque[float] = deque(maxlen=6)

    eq_ts: list[pd.Timestamp] = []
    eq_vals: list[float] = []

    def total_equity(spot_px: float, perp_px: float) -> float:
        spot_eq = spot_cash + qty * spot_px
        perp_eq = perp_cash + (qty * (perp_entry_px - perp_px) if qty > 0 else 0.0)
        return spot_eq + perp_eq

    def open_position(spot_px: float, perp_px: float) -> None:
        nonlocal spot_cash, perp_cash, qty, perp_entry_px, anchor_px, total_fees, trades
        tot = total_equity(spot_px, perp_px)
        spot_cash = tot * 0.5
        perp_cash = tot * 0.5
        # Leave 0.5% margin/fee buffer inside the 50% leg allocation.
        q_new = _floor_lot((spot_cash * 0.995) / spot_px, lot_step, min_notional, spot_px)
        if q_new <= 0:
            return
        s_fee = q_new * spot_px * spot_cost_rate
        p_fee = q_new * perp_px * perp_cost_rate
        spot_cash -= q_new * spot_px + s_fee
        perp_cash -= p_fee
        total_fees += s_fee + p_fee
        qty = q_new
        perp_entry_px = perp_px
        anchor_px = perp_px
        trades += 1

    def close_position(spot_px: float, perp_px: float) -> None:
        nonlocal spot_cash, perp_cash, qty, perp_entry_px, anchor_px, total_fees, trades
        if qty <= 0:
            return
        s_fee = qty * spot_px * spot_cost_rate
        p_fee = qty * perp_px * perp_cost_rate
        spot_cash += qty * spot_px - s_fee
        perp_cash += qty * (perp_entry_px - perp_px) - p_fee
        total_fees += s_fee + p_fee
        qty = 0.0
        perp_entry_px = 0.0
        anchor_px = 0.0
        trades += 1

    first_ts = df.index[0]
    first_spot = float(df["spot"].iloc[0])
    first_perp = float(df["perp"].iloc[0])
    eq_ts.append(first_ts - pd.Timedelta(seconds=1))
    eq_vals.append(starting_usdt)
    if not filtered:
        open_position(first_spot, first_perp)

    for ts, row in df.iterrows():
        spot_px = float(row["spot"])
        perp_px = float(row["perp"])

        if ts in funding_map:
            rate = funding_map[ts]
            trailing_rates.append(rate)
            if qty > 0:
                cf = qty * perp_px * rate
                perp_cash += cf
                net_funding += cf

            if filtered:
                if qty == 0 and len(trailing_rates) >= 3:
                    mean_3 = sum(list(trailing_rates)[-3:]) / 3.0
                    if mean_3 > 0.0001:
                        open_position(spot_px, perp_px)
                elif qty > 0 and len(trailing_rates) >= 6:
                    mean_6 = sum(trailing_rates) / 6.0
                    if mean_6 < 0.0:
                        close_position(spot_px, perp_px)

        if qty > 0 and anchor_px > 0 and abs(perp_px / anchor_px - 1.0) >= 0.25:
            # Realize perp PnL and equalize 50/50 capital between Spot and Perp before adjusting qty.
            tot = total_equity(spot_px, perp_px)
            perp_cash = perp_cash + qty * (perp_entry_px - perp_px)
            perp_entry_px = perp_px
            spot_cash = tot * 0.5 - qty * spot_px
            perp_cash = tot * 0.5
            q_target = _floor_lot((tot * 0.5 * 0.995) / spot_px, lot_step, min_notional, spot_px)
            dq = round(q_target - qty, 8)
            if abs(dq) >= lot_step:
                s_fee = abs(dq) * spot_px * spot_cost_rate
                p_fee = abs(dq) * perp_px * perp_cost_rate
                spot_cash -= dq * spot_px + s_fee
                perp_cash -= p_fee
                total_fees += s_fee + p_fee
                qty = q_target
                rebalances += 1
            anchor_px = perp_px

        eq_ts.append(ts)
        eq_vals.append(total_equity(spot_px, perp_px))

    if qty > 0:
        last_spot = float(df["spot"].iloc[-1])
        last_perp = float(df["perp"].iloc[-1])
        close_position(last_spot, last_perp)
        eq_vals[-1] = total_equity(last_spot, last_perp)

    daily_equity = _to_daily_equity(eq_ts, eq_vals)
    end_equity = float(daily_equity.iloc[-1])
    return ArbBacktestResult(
        name=name,
        start_equity=starting_usdt,
        end_equity=end_equity,
        net_pnl=end_equity - starting_usdt,
        total_fees=total_fees,
        net_funding=net_funding,
        trades=trades,
        rebalances=rebalances,
        daily_equity=daily_equity,
    )


def run_b2_cross_exchange(
    name: str,
    bin_perp_1h_path: Path,
    okx_swap_1h_path: Path,
    bin_funding_path: Path,
    okx_funding_path: Path,
    fee_mode: str = "maker",
    starting_usdt: float = 1_000.0,
    lot_step: float = 0.001,
    min_notional: float = 100.0,
) -> ArbBacktestResult:
    """Simulate Binance <-> OKX cross-exchange perpetual funding spread arbitrage."""
    bin_px_s = _load_close_series(bin_perp_1h_path)
    okx_px_s = _load_close_series(okx_swap_1h_path)
    bin_fund = _load_funding_series(bin_funding_path)
    okx_fund = _load_funding_series(okx_funding_path)

    fund_df = pd.DataFrame({"bin_rate": bin_fund, "okx_rate": okx_fund}).dropna()
    px_df = pd.DataFrame({"bin_px": bin_px_s, "okx_px": okx_px_s}).dropna()
    if fund_df.empty or px_df.empty:
        raise ValueError("No overlapping data for B2 cross-exchange funding arbitrage")

    start_ts = max(fund_df.index[0], px_df.index[0])
    end_ts = min(fund_df.index[-1] + pd.Timedelta(hours=8), px_df.index[-1])
    px_df = px_df.loc[(px_df.index >= start_ts) & (px_df.index <= end_ts)]
    fund_df = fund_df.loc[(fund_df.index >= px_df.index[0]) & (fund_df.index <= px_df.index[-1])]
    fund_map = {ts: (float(r["bin_rate"]), float(r["okx_rate"])) for ts, r in fund_df.iterrows()}

    if fee_mode == "maker":
        leg_cost_rate = 0.0002  # 0.02% maker, 0 slip
    elif fee_mode == "taker":
        leg_cost_rate = 0.0005 + 0.0001  # 0.05% taker + 1bp slip
    else:
        raise ValueError(f"Unsupported fee_mode: {fee_mode}")

    bin_cash = starting_usdt * 0.5
    okx_cash = starting_usdt * 0.5
    qty = 0.0
    bin_side = 0  # +1 long, -1 short, 0 flat
    okx_side = 0
    bin_entry_px = 0.0
    okx_entry_px = 0.0
    anchor_px = 0.0
    total_fees = 0.0
    net_funding = 0.0
    trades = 0
    rebalances = 0
    spread_hist: deque[float] = deque(maxlen=3)

    eq_ts: list[pd.Timestamp] = []
    eq_vals: list[float] = []

    def total_equity(b_px: float, o_px: float) -> float:
        b_eq = bin_cash + (bin_side * qty * (b_px - bin_entry_px) if qty > 0 else 0.0)
        o_eq = okx_cash + (okx_side * qty * (o_px - okx_entry_px) if qty > 0 else 0.0)
        return b_eq + o_eq

    def open_pair(b_side: int, o_side: int, b_px: float, o_px: float) -> None:
        nonlocal bin_cash, okx_cash, qty, bin_side, okx_side, bin_entry_px, okx_entry_px
        nonlocal anchor_px, total_fees, trades
        tot = total_equity(b_px, o_px)
        bin_cash = tot * 0.5
        okx_cash = tot * 0.5
        mid_px = 0.5 * (b_px + o_px)
        q_new = _floor_lot((tot * 0.5 * 0.99) / mid_px, lot_step, min_notional, mid_px)
        if q_new <= 0:
            return
        b_fee = q_new * b_px * leg_cost_rate
        o_fee = q_new * o_px * leg_cost_rate
        bin_cash -= b_fee
        okx_cash -= o_fee
        total_fees += b_fee + o_fee
        qty = q_new
        bin_side = b_side
        okx_side = o_side
        bin_entry_px = b_px
        okx_entry_px = o_px
        anchor_px = mid_px
        trades += 1

    def close_pair(b_px: float, o_px: float) -> None:
        nonlocal bin_cash, okx_cash, qty, bin_side, okx_side, bin_entry_px, okx_entry_px
        nonlocal anchor_px, total_fees, trades
        if qty <= 0:
            return
        b_fee = qty * b_px * leg_cost_rate
        o_fee = qty * o_px * leg_cost_rate
        bin_cash += bin_side * qty * (b_px - bin_entry_px) - b_fee
        okx_cash += okx_side * qty * (o_px - okx_entry_px) - o_fee
        total_fees += b_fee + o_fee
        qty = 0.0
        bin_side = 0
        okx_side = 0
        bin_entry_px = 0.0
        okx_entry_px = 0.0
        anchor_px = 0.0
        trades += 1

    for ts, row in px_df.iterrows():
        b_px = float(row["bin_px"])
        o_px = float(row["okx_px"])
        mid_px = 0.5 * (b_px + o_px)

        if ts in fund_map:
            b_rate, o_rate = fund_map[ts]
            if qty > 0:
                b_cf = -bin_side * qty * b_px * b_rate
                o_cf = -okx_side * qty * o_px * o_rate
                bin_cash += b_cf
                okx_cash += o_cf
                net_funding += b_cf + o_cf

            spread_hist.append(b_rate - o_rate)
            if len(spread_hist) >= 3:
                s_mean = sum(spread_hist) / 3.0
                if qty == 0:
                    if s_mean >= 0.00012:
                        open_pair(-1, 1, b_px, o_px)
                    elif s_mean <= -0.00012:
                        open_pair(1, -1, b_px, o_px)
                else:
                    if (bin_side == -1 and s_mean <= 0.0) or (bin_side == 1 and s_mean >= 0.0):
                        close_pair(b_px, o_px)

        if qty > 0 and anchor_px > 0 and abs(mid_px / anchor_px - 1.0) >= 0.25:
            # Close and re-enter same direction to reset margin/collateral across both venues.
            prev_b_side, prev_o_side = bin_side, okx_side
            close_pair(b_px, o_px)
            open_pair(prev_b_side, prev_o_side, b_px, o_px)
            rebalances += 1

        eq_ts.append(ts)
        eq_vals.append(total_equity(b_px, o_px))

    if qty > 0:
        b_last = float(px_df["bin_px"].iloc[-1])
        o_last = float(px_df["okx_px"].iloc[-1])
        close_pair(b_last, o_last)
        eq_vals[-1] = total_equity(b_last, o_last)

    daily_equity = _to_daily_equity(eq_ts, eq_vals)
    end_equity = float(daily_equity.iloc[-1])
    return ArbBacktestResult(
        name=name,
        start_equity=starting_usdt,
        end_equity=end_equity,
        net_pnl=end_equity - starting_usdt,
        total_fees=total_fees,
        net_funding=net_funding,
        trades=trades,
        rebalances=rebalances,
        daily_equity=daily_equity,
    )


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Run Strategy B funding rate arbitrage backtests")
    parser.add_argument("--year", choices=["2024", "2026"], default="2024")
    args = parser.parse_args()

    if args.year == "2024":
        res = run_b1_spot_perp(
            name="B1-Hold (2024)",
            spot_1h_path=Path("data/BTCUSDT-1h.csv"),
            perp_1h_path=Path("data/BTCUSDT-PERP-1h-2024.csv"),
            funding_path=Path("data/BTCUSDT-funding-2024.csv"),
            filtered=False,
        )
    else:
        res = run_b1_spot_perp(
            name="B1-Hold (2026 YTD)",
            spot_1h_path=Path("data/BTCUSDT-1h-2026.csv"),
            perp_1h_path=Path("data/BTCUSDT-PERP-1h-2026.csv"),
            funding_path=Path("data/BTCUSDT-funding-2026.csv"),
            filtered=False,
        )

    ret_pct = (res.net_pnl / res.start_equity) * 100.0
    max_dd = ((res.daily_equity / res.daily_equity.cummax()) - 1.0).min() * 100.0
    print(f"{res.name}: {res.start_equity:.2f} -> {res.end_equity:.2f} ({ret_pct:+.2f}%), "
          f"MaxDD={max_dd:.2f}%, Fees={res.total_fees:.2f}, Funding={res.net_funding:+.2f}")


if __name__ == "__main__":
    main()
