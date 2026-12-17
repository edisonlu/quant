"""Compare SOL perpetual DIF/EMA entry and holding rules on OKX close-stamped data."""

import argparse
from math import floor
from pathlib import Path

import numpy as np
import pandas as pd

from backtest_neural_momentum_v2 import load_funding, load_ohlcv
from strategies.macd_ema import indicators, signals


DATA = Path("data/macd_ema")
INTERVAL = pd.Timedelta(minutes=3)


def backtest(bars, target, funding, *, capital=1000.0, fee=0.0005, slip=0.0002,
             interval=INTERVAL, exposure=1.0):
    """Fill the prior close's decision at the next open with a fraction of equity."""
    if not bars.index.equals(target.index) or not target.isin([-1, 0, 1]).all():
        raise ValueError("Targets must be aligned with candles and in {-1, 0, 1}")
    if capital <= 0 or fee < 0 or not 0 <= slip < 1 or not 0 < exposure <= 1:
        raise ValueError("Invalid capital, costs or exposure")
    cash = capital
    equity = [capital]
    trades = []
    side = 0
    rates = funding.reindex(bars.index, fill_value=0).to_numpy()
    desired = target.shift(1, fill_value=0).to_numpy()

    def close_position(price, timestamp, reason):
        nonlocal cash, side
        exit_price = price * (1 - side * slip)
        exit_fee = qty * exit_price * fee
        gross = side * qty * (exit_price - entry_price)
        cash += gross - exit_fee
        trades.append({
            "entry_utc": entry_time, "exit_utc": timestamp, "side": side,
            "qty_sol": qty, "entry": entry_price, "exit": exit_price, "reason": reason,
            "price_pnl_before_costs": side * qty * (price - entry_open),
            "slippage": qty * (price + entry_open) * slip,
            "fees": entry_fee + exit_fee, "funding": carry,
            "net_pnl": gross - entry_fee - exit_fee + carry,
        })
        side = 0

    for i, bar in enumerate(bars.itertuples()):
        timestamp = bar.Index - interval
        if side and side != desired[i]:
            close_position(bar.open, timestamp, "reverse" if desired[i] else "exit")
        if not side and desired[i] and cash > 0:
            entry_time = timestamp
            entry_open = bar.open
            entry_price = entry_open * (1 + desired[i] * slip)
            qty = floor(cash * exposure / (entry_price * (1 + fee)) * 100) / 100
            if qty > 0:
                side = int(desired[i])
                entry_fee = qty * entry_price * fee
                cash -= entry_fee
                carry = 0.0
        if side:
            # Funding is settled before orders at the next bar boundary.
            payment = -side * qty * bar.close * rates[i]
            carry += payment
            cash += payment
        equity.append(cash + (side * qty * (bar.close - entry_price) if side else 0))
    if side:
        close_position(bars.close.iloc[-1], bars.index[-1], "end")
        equity[-1] = cash
    curve = np.asarray(equity)
    net = np.array([trade["net_pnl"] for trade in trades])
    if not np.isclose(net.sum(), cash - capital):
        raise ArithmeticError("Trade ledger does not reconcile with final equity")
    metrics = {
        "trades": len(trades), "win_pct": 100 * (net > 0).mean() if trades else 0,
        "net_pct": 100 * (cash / capital - 1),
        "drawdown_pct": 100 * (curve / np.maximum.accumulate(curve) - 1).min(),
        "end_usdt": cash,
    }
    for field in ("price_pnl_before_costs", "fees", "slippage", "funding"):
        metrics[field] = sum(record[field] for record in trades)
    return metrics, trades


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bars", type=Path, default=DATA / "SOL-USDT-SWAP-3m.csv")
    parser.add_argument("--funding", type=Path, default=DATA / "sol_funding.csv")
    parser.add_argument("--start", default="2026-10-01T00:00:00Z")
    parser.add_argument("--end", default="2026-12-17T08:00:00Z")
    parser.add_argument("--output", type=Path, default=Path("output/macd_ema"))
    args = parser.parse_args()
    start = pd.to_datetime(args.start, utc=True)
    end = pd.to_datetime(args.end, utc=True)
    if start >= end or start.floor("3min") != start or end.floor("3min") != end:
        parser.error("Use an increasing interval aligned to 3-minute boundaries")
    bars = load_ohlcv(args.bars).loc[:end]
    if not bars.index.to_series().diff().dropna().eq(INTERVAL).all():
        parser.error("Expected consecutive 3-minute SOL candles, stamped at the close")
    if len(bars.loc[:start]) < 144 or bars.index[-1] != end:
        parser.error("Insufficient warmup or missing candles at the requested end")
    funding = load_funding(args.funding)
    if funding is None:
        parser.error("Funding history required")
    funding = funding.loc[(funding.index > start) & (funding.index <= end)]
    expected = pd.date_range(start.floor("8h") + pd.Timedelta(hours=8), end, freq="8h")
    if not funding.index.equals(expected) or not np.isfinite(funding).all():
        parser.error("Expected complete OKX SOL 8-hour funding history in this interval")

    # Warm up indicators only. Every variant starts flat and waits for a fresh cross.
    frame = indicators(bars)
    bars = bars.loc[bars.index > start]
    rows, ledger = [], []
    report = frame.loc[bars.index].copy()
    for retests in (0, 1, 2):
        for hold in (False, True):
            label = f"retest{retests}_{'ema144' if hold else 'dif'}"
            decisions = signals(frame, retests, hold, start=start).loc[bars.index]
            metrics, trades = backtest(bars, decisions.target, funding)
            frictionless, _ = backtest(bars, decisions.target, funding, fee=0, slip=0)
            metrics["zero_fee_slip_pct"] = frictionless["net_pct"]
            rows.append({"variant": label, **metrics})
            ledger.extend({"variant": label, **trade} for trade in trades)
            report[label] = decisions.target
            if hold:
                report[f"{label}_review"] = decisions.review
    args.output.mkdir(parents=True, exist_ok=True)
    summary = pd.DataFrame(rows)
    summary.to_csv(args.output / "summary.csv", index=False)
    pd.DataFrame(ledger).to_csv(args.output / "trades.csv", index=False)
    report.to_csv(args.output / "signals.csv", index_label="close_utc")
    print(f"{start} to {end}, {len(bars)} bars, {len(funding)} funding settlements")
    print(summary.round(3).to_string(index=False))


if __name__ == "__main__":
    main()
