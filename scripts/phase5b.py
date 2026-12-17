"""Second screen. python -m scripts.phase5b [--fetch] from project root."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import chdir
from functools import partial
import json
from pathlib import Path
import sys

import pandas as pd

from scripts.phase5 import COINS, PRESETS, evaluate, variants
from scripts.phase5_external import fetch
from strategies_store import normalize_definition

OUT = Path("output/phase5b")
ETH = "dip_4h_1d_hwr"
GRID = "grid_15m_wide"
ROOTS = {2023: OUT, 2024: Path("."), 2025: Path("output/phase5"), 2026: Path(".")}


def cases(key):
    base = variants(key)["base"]
    changes = {"base": {}}
    if key == ETH:
        changes["regime"] = dict(exit_on_regime_flip=True)
        changes["1x"] = dict(margin_fraction=.20)
        for n in (6, 12, 18, 24, 36):
            changes[f"time{n}"] = dict(max_hold_bars=n)
            changes[f"time{n}_1x"] = dict(max_hold_bars=n, margin_fraction=.20)
            changes[f"time{n}_cool"] = dict(max_hold_bars=n, cooldown_bars=6, margin_fraction=.20)
        for mult in (2, 3, 4):
            changes[f"atr{mult}"] = dict(sl_mode="atr", sl_value=mult, margin_fraction=.20)
            changes[f"atr{mult}_time12"] = dict(sl_mode="atr", sl_value=mult, max_hold_bars=12, margin_fraction=.20)
    elif key == GRID:
        for threshold in (.12, .18, .24):
            for cooldown in (4, 32):
                changes[f"er{threshold}_{cooldown}"] = dict(er_pause_threshold=threshold, cooldown_bars=cooldown)
        changes["cool32"] = dict(cooldown_bars=32)
        changes["ema100"] = dict(ema_period=100)
    else:
        for mode in ("trend", "range"):
            for threshold in (.2, .35, .5):
                cond = dict(type="er_filter", period=14, mode=mode, threshold=threshold)
                changes[f"{mode}{threshold}"] = dict(conditions=base["conditions"] + [cond])
        changes["cool12"] = dict(cooldown_bars=12)
        changes["cool24"] = dict(cooldown_bars=24)
    return {name: normalize_definition(PRESETS[key]["engineType"], {**base, **delta})
            for name, delta in changes.items()}


def paired_trades(fills, expected):
    """ETH presets have one entry and one full exit. Never infer pairs for grid or scaled exits."""
    ordered = fills.sort_values("ts_event", kind="stable")
    if len(ordered) not in (2*expected, 2*expected+1):
        raise ValueError("Unexpected split fills")
    a = ordered.iloc[:2*expected:2].reset_index(drop=True)
    b = ordered.iloc[1:2*expected:2].reset_index(drop=True)
    if (a.order_side == b.order_side).any() or not a.last_qty.equals(b.last_qty):
        raise ValueError("Not a sequence of fully closed positions")
    return pd.DataFrame(dict(entry=a.ts_event, exit=b.ts_event, side=a.order_side,
        hours=(b.ts_event-a.ts_event).dt.total_seconds()/3600,
        price_return_pct=(b.last_px.astype(float)/a.last_px.astype(float)-1)*a.order_side.map({"BUY":100,"SELL":-100})))


def run(job):
    key, name, year = job
    window = (f"{year}-02-01", "2026-11-30" if year == 2026 else f"{year+1}-01-01")
    with chdir(OUT if year == 2024 and key == GRID else ROOTS[year]):
        row, curve = evaluate((key, name, str(year), window), definition=cases(key)[name], include_fills=True)
    fills = row.pop("fills")
    turnover = (fills.last_px.astype(float)*fills.last_qty.astype(float)).sum() if len(fills) else 0
    # Fixed fills, extra 2 bp of notional cost per execution, no resizing.
    row["extra_2bp_ret"] = round((curve.iloc[-1] - 400 - turnover*.0002)/4, 3)
    if key == ETH:
        paired_trades(fills, row["trades"]).to_csv(OUT / f"trades_{year}_{name}.csv", index=False)
    return row, curve


def screen(df):
    if not set(df.period.astype(int)).issubset({2024, 2025, 2026}):
        raise ValueError("Reserved data cannot be ranked")
    result = df.groupby(["strategy","variant"]).agg(
        median=("ret_pct","median"), worst=("ret_pct","min"), dd=("bar_dd_pct","min"),
        positives=("ret_pct",lambda x:int((x>0).sum())), n=("period","nunique"),
        min_trades=("trades","min")).reset_index()
    result["eligible"] = (result.min_trades >= 10) & (result.n == result.strategy.map(lambda k:2 if k==GRID else 3))
    result["score"] = .5 * (result["median"]+result.worst) + .5 * result.dd
    return result.sort_values(["strategy","eligible","score","variant"],ascending=[True,False,False,True])


def main():
    (OUT/"data/raw").mkdir(parents=True,exist_ok=True)
    if "--fetch" in sys.argv:
        tasks = [("SOL","15m")] + [(c,t) for c in ("ETH","BTC","SOL") for t in ("1h","funding")]
        with chdir(OUT), ThreadPoolExecutor(4) as pool:
            list(pool.map(partial(fetch,year=2023),tasks))
            list(pool.map(partial(fetch,year=2024), [("SOL", t) for t in ("15m","1h","funding")]))
    jobs = [(key,name,year) for key in COINS for name in cases(key)
            for year in (2024,2025,2026) if not (year == 2024 and key == GRID)]
    with ProcessPoolExecutor(6) as pool:
        results = dict(zip(jobs, pool.map(run, jobs)))
        train = pd.DataFrame([r for r,c in results.values()])
        train.to_csv(OUT/"exploration.csv",index=False)
        ranking = screen(train)
        ranking.to_csv(OUT/"ranking.csv",index=False)
        picks = {}
        for key in COINS:
            options = ranking[(ranking.strategy==key) & ranking.eligible & (ranking.variant!="base")]
            name = options.iloc[0].variant
            picks[key] = dict(name=name, definition=cases(key)[name])
            print(options.head(3).to_string(index=False),flush=True)
        (OUT/"locked.json").write_text(json.dumps(picks,indent=2,ensure_ascii=False),encoding="utf8")
        paired = [(key,name) for key in COINS for name in dict.fromkeys(
            ["base",picks[key]["name"]] + (["1x","regime"] if key==ETH else []))]
        hold = [(k,n,2023) for k,n in paired]
        hold += [(k,n,2024) for k,n in paired if k == GRID]
        results.update(zip(hold, pool.map(run,hold)))
    chosen = {job:value for job,value in results.items() if job[:2] in paired}
    comparison = pd.DataFrame([row for row,curve in chosen.values()])
    comparison.to_csv(OUT/"comparison.csv",index=False)
    pd.concat({job:c for job,(_,c) in chosen.items()},
              names=["strategy","variant","year","utc"]).rename("equity").to_csv(OUT/"curves.csv")
    print(comparison[comparison.period=="2023"][["strategy","variant","ret_pct","bar_dd_pct","trades","extra_2bp_ret"]])


if __name__ == "__main__":
    main()
