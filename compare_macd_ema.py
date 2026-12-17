"""SOL MACD/EMA comparisons. Run from repo root against cached OKX close-stamped bars."""

from pathlib import Path

import pandas as pd

from backtest_macd_ema import DATA, backtest
from backtest_neural_momentum_v2 import calc_adx, load_funding, load_ohlcv
from strategies.macd_ema import indicators, signals


def historical_data():
    candles, rates = [], []
    for year, directory in [(2023, "output/phase5b/data"), (2024, "output/phase5b/data"),
                            (2025, "output/phase5/data"), (2026, "data")]:
        candles.append(load_ohlcv(Path(directory) / f"OKX-SOL-SWAP-15m-{year}.csv"))
        rates.append(load_funding(Path(directory) / f"SOLUSDT-funding-{year}.csv"))
    return pd.concat(candles), pd.concat(rates)


def prepare(raw, rates, start, end, period, minutes):
    start = pd.Timestamp(start, tz="UTC")
    end = pd.Timestamp(end, tz="UTC")
    step = pd.Timedelta(minutes=minutes)
    base_step = raw.index[1] - raw.index[0]
    warmup = max(start - max(500 * step, pd.Timedelta(days=7)), raw.index[0] - base_step)
    sample = raw.loc[(raw.index > warmup) & (raw.index <= end)]
    expected = pd.date_range(warmup + base_step, end, freq=base_step)
    if not sample.index.equals(expected):
        raise ValueError(f"Missing or duplicate candles in {period}")
    bars = sample.resample(step, closed="right", label="right").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    )
    funding = rates.loc[(rates.index > start) & (rates.index <= end)]
    if (not pd.date_range(start, end, freq="8h")[1:].isin(funding.index).all()
            or not funding.index.is_unique or funding.isna().any()
            or not funding.index.isin(sample.index).all()):
        raise ValueError(f"Check funding in {period}")
    # Some proxy settlements in 2022 are two hours apart. Position size is
    # fixed within each four-hour candle, so sum cash flows per SOL.
    payments = funding * sample.close.loc[funding.index]
    funding = payments.groupby(payments.index.ceil(step)).sum()
    funding = funding / bars.close.loc[funding.index]
    return bars, funding, start, step


def compare(raw, rates, start, end, period, minutes, source):
    bars, funding, start, step = prepare(raw, rates, start, end, period, minutes)
    frame = indicators(bars)
    active = bars.loc[bars.index > start]
    adx = calc_adx(bars).loc[active.index]
    for retests in (0, 1, 2):
        target = signals(frame, retests, start=start).target.loc[active.index]
        # Only check filters at entry. Rejecting a trade skips its entire holding window.
        entries = target.ne(target.shift(fill_value=0))
        trend = frame.structure.loc[active.index].eq(target)
        strength = adx >= 25
        filters = {"base": target.ne(0), "ema144": trend, "adx25": strength,
                   "both": trend & strength}
        for name, allowed in filters.items():
            accept = allowed.where(entries).ffill().eq(True)
            selected = target.where(accept, 0)
            stats, trades = backtest(active, selected, funding, interval=step)
            stressed, _ = backtest(active, selected, funding, interval=step, slip=0.0005)
            smaller = {}
            if minutes == 240:
                quarter, _ = backtest(active, selected, funding, interval=step, exposure=0.25)
                smaller = {"quarter_net_pct": quarter["net_pct"],
                           "quarter_drawdown_pct": quarter["drawdown_pct"]}
            yield {"period": period, "minutes": minutes, "retests": retests, "filter": name,
                   "funding_source": source, **stats, **smaller, "stress_pct": stressed["net_pct"],
                   "best_trade_usdt": max((t["net_pnl"] for t in trades), default=0)}


def datasets():
    old, proxy = historical_data()
    recent = load_ohlcv(DATA / "SOL-USDT-SWAP-3m.csv")
    cutoff = pd.Timestamp("2026-10-01", tz="UTC")
    recent_15m = recent.loc[recent.index > cutoff].resample("15min", closed="right", label="right").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    )
    combined = pd.concat([old.loc[:cutoff], recent_15m])
    funding = load_funding(DATA / "sol_funding.csv")
    early = Path("output/phase5c/data")
    hourly = pd.concat([load_ohlcv(early / f"OKX-SOL-SWAP-1h-{y}.csv") for y in (2021, 2022)])
    early_rates = pd.concat([load_funding(early / f"SOLUSDT-funding-{y}.csv") for y in (2021, 2022)]
                            + [proxy.iloc[:1]])
    continuous_rates = pd.concat([proxy.loc[:cutoff], funding.loc[funding.index > cutoff]])
    return hourly, early_rates, combined, continuous_rates, old, proxy, recent, funding


def main():
    hourly, early_rates, combined, continuous_rates, old, proxy, recent, funding = datasets()
    rows = []
    rows.extend(compare(combined, continuous_rates, "2023-03-01", "2026-12-17 08:00",
                        "continuous", 240, "Binance proxy through Sep 2026, then OKX"))
    for start, end in [("2021-05-01", "2022-01-01"), ("2022-01-01", "2023-01-01")]:
        rows.extend(compare(hourly, early_rates, start, end, start[:4], 240, "Binance proxy"))
    rows.extend(compare(load_ohlcv(DATA / "SOL-3m-09.csv"),
                        load_funding(Path("data/OKX-SOL-SWAP-funding.csv")),
                        "2026-09-01", "2026-10-01", "Sep", 3, "OKX"))
    for minutes in (3, 15, 60, 240):
        if minutes > 3:
            for start, end in [("2023-03-01", "2024-01-01"), ("2024-01-01", "2025-01-01"),
                               ("2025-01-01", "2026-01-01"), ("2026-01-01", "2026-10-01")]:
                rows.extend(compare(old, proxy, start, end, start[:4], minutes, "Binance proxy"))
        raw = recent if minutes == 3 else combined
        rows.extend(compare(raw, funding, "2026-10-01", "2026-12-17 08:00", "recent", minutes, "OKX"))
    results = pd.DataFrame(rows)
    output = Path("output/macd_ema")
    output.mkdir(parents=True, exist_ok=True)
    results.to_csv(output / "comparison.csv", index=False)
    print(results.pivot(index=["minutes", "retests", "filter"], columns="period",
                        values="net_pct").round(2).to_string())


if __name__ == "__main__":
    main()
