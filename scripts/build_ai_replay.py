"""Build private replay inputs locally: python -m scripts.build_ai_replay."""
import json
import math
from pathlib import Path

import pandas as pd

from scripts import lowfreq
from web import platform_hub as hub

ROOT = Path("output/research")
RUNS = {"BTC": "fractal4h", "ETH": "fractal4h", "SOL": "atr4h"}


def snapshot(bars, entry, coin, side, price):
    # Both arrays are indexed by close time, unlike OKX REST open timestamps.
    window = bars.loc[:entry].tail(80)
    expected = pd.date_range(end=entry.floor("4h"), periods=80, freq="4h")
    if not window.index.equals(expected):
        raise ValueError(f"{coin}: missing candles before {entry}")
    candles = [dict(o=b.open, h=b.high, l=b.low, c=b.close) for b in window.itertuples()]
    regime = hub.classify_regime_from_candles(coin, candles)
    regime.pop("asof", None)
    return dict(coin=coin, side=side, price=price, timeframe="4H",
                regime=regime, bars_4h=candles[-8:])


def build():
    trades = pd.read_csv(ROOT / "trades.csv")
    summary = pd.read_csv(ROOT / "summary.csv")
    rows = []
    for coin, name in RUNS.items():
        key = f"history-{coin}-{name}"
        group = trades[(trades.key == key) & trades.closed & (trades.source == "history")]
        ref = summary[(summary.source == "history") & (summary.coin == coin) & (summary.strategy == name)]
        if len(ref) != 1 or len(group) != ref.n.iloc[0] or not math.isclose(
                group.net.sum(), ref.net.iloc[0], abs_tol=0.01):
            raise ValueError(f"{key}: inconsistent trade summary")
        hourly, _ = lowfreq.load(coin)
        bars = lowfreq.resample_timeframe(hourly, "4H")
        for t in group.itertuples():
            entry, end = pd.Timestamp(t.entry), pd.Timestamp(t.exit)
            if end <= entry or t.side not in (-1, 1) or t.price <= 0:
                raise ValueError(f"invalid trade {entry}")
            data = snapshot(bars, entry, coin, "LONG" if t.side == 1 else "SHORT", t.price)
            rows.append(dict(entry=entry.isoformat(), exit=end.isoformat(), strategy=name,
                             net=t.net, data=data))
    target = ROOT / "ai_replay.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf8")
    tmp.replace(target)
    print(f"{target}: {len(rows)} trades")


if __name__ == "__main__":
    build()
