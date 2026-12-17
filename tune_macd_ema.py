"""Offline SOL 4h parameter selection. No exchange connection or orders."""
from itertools import product
from pathlib import Path
import json
import pandas as pd

from compare_macd_ema import datasets, prepare, calc_adx
from strategies.macd_ema import indicators, signals
from backtest_macd_ema import backtest

OUT = Path("output/macd_ema/selected")
END = "2026-12-17 08:00"
COST = dict(exposure=0.25, fee=0.0005, slip=0.0002, capital=1000)


def market():
    hourly, early_rates, combined, rates, *_ = datasets()
    newer = combined.resample("1h", closed="right", label="right").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"})
    if not combined.index.to_series().diff().dropna().eq(pd.Timedelta(minutes=15)).all():
        raise ValueError("Gap in 15m history")
    return pd.concat([hourly, newer]), pd.concat([early_rates.iloc[:-1], rates])


def evaluate(data, start, end, pairs, counts, thresholds, slip=0.0002):
    bars, funding, since, step = prepare(*data, start, end, start, 240)
    active = bars.loc[bars.index > since]
    adx = calc_adx(bars).loc[active.index]
    for fast, slow in pairs:
        frame = indicators(bars, fast=fast, slow=slow)
        for n in counts:
            target = signals(frame, n, start=since).target.loc[active.index]
            entries = target.ne(target.shift(fill_value=0))
            for threshold in thresholds:
                accept = adx.ge(threshold).where(entries).ffill().eq(True)
                selected = target.where(accept, 0) if threshold else target
                stats, trades = backtest(active, selected, funding, interval=step,
                                         **{**COST, "slip": slip})
                yield (fast, slow, n, threshold), stats, trades


def main():
    data = market()
    OUT.mkdir(parents=True, exist_ok=True)
    rows = {}
    for year in range(2021, 2025):
        start = "2021-05-01" if year == 2021 else f"{year}-01-01"
        for key, stats, _ in evaluate(data, start, f"{year+1}-01-01",
                                      list(product([10, 12, 14], [22, 26, 30])),
                                      [0, 1, 2], [0, 20, 25]):
            row = rows.setdefault(key, {"trades": 0, "worst_dd": 0})
            row[str(year)] = stats["net_pct"]
            row["trades"] += stats["trades"]
            row["worst_dd"] = min(row["worst_dd"], stats["drawdown_pct"])
    grid = pd.DataFrame.from_dict(rows, orient="index")
    grid.index.names = ["fast", "slow", "retests", "adx_min"]
    returns = grid[["2021", "2022", "2023", "2024"]]
    grid["score"] = returns.median(axis=1) + returns.min(axis=1).clip(upper=0) + grid.worst_dd
    grid = grid.sort_values("score", ascending=False)
    grid.to_csv(OUT / "training.csv")
    fast, slow, count, adx = map(int, grid[grid.trades >= 30].index[0])
    # Retain the original preset after the training winner failed validation.
    config = dict(symbol="SOL-USDT-SWAP", timeframe="4h", fast=12, slow=26,
                  signal=9, ema=21, body_fraction_gt="2/3", retests=1,
                  adx_min=0, ema144_filter=False, hold_144=False, exit="dif_zero",
                  fill="next_open", **COST)
    (OUT / "params.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    print("Training winner", fast, slow, count, adx)
    print("Retained preset", config)
    preset = tuple(config[k] for k in ("fast", "slow", "retests", "adx_min"))
    report = []
    for label, start, end in [("validation", "2025-01-01", END), ("2025", "2025-01-01", "2026-01-01"),
                              ("2026", "2026-01-01", END), ("prior_window", "2023-03-01", END),
                              ("full", "2021-05-01", END)]:
        for name, params in [("training_top", (fast, slow, count, adx)), ("preset", preset)]:
            a, b, n, t = params
            for slip in [COST["slip"], 0.0005]:
                _, stats, trades = next(evaluate(data, start, end, [(a,b)], [n], [t], slip))
                report.append(dict(period=label, start=start, end=end, variant=name, slip=slip, **stats))
                if name == "preset" and slip == COST["slip"]:
                    pd.DataFrame(trades).to_csv(OUT / f"{label}_trades.csv", index=False)
    summary = pd.DataFrame(report)
    summary.to_csv(OUT / "summary.csv", index=False)
    print(summary[["period","variant","slip","trades","win_pct","net_pct","drawdown_pct"]].round(4))


if __name__ == "__main__":
    main()
