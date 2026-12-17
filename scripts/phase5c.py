"""Fixed ER comparison. No parameter selection. Run from project root."""
from concurrent.futures import ProcessPoolExecutor
from contextlib import chdir
from copy import deepcopy
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from scripts.phase5 import COINS, evaluate, variants
from scripts.phase5b import ROOTS, OUT as PRIOR
from scripts.phase5_external import fetch

OUT = Path("output/phase5c")
KEYS = ("fa_1h_4h_be", "nm_1h_4h_be")
LEVELS = ("base", "0.50", "0.45", "0.55")
NEW = (2021, 2022)


def check_data(coin, year):
    for name, freq, end in [(f"OKX-{coin}-SWAP-1h-{year}", "1h", f"{year+1}-01-01"),
                            (f"{coin}USDT-funding-{year}", "8h", f"{year}-12-31 16:00")]:
        df = pd.read_csv(f"data/{name}.csv")
        ts = pd.DatetimeIndex(pd.to_datetime(df.timestamp, utc=True))
        expected = pd.date_range(f"{year}-02-01", end, freq=freq, tz="UTC")
        if not ts.is_monotonic_increasing or ts.has_duplicates or len(expected.difference(ts)):
            raise ValueError(f"Incomplete or duplicate records in {name}")
        if not np.isfinite(df.drop(columns="timestamp").to_numpy()).all():
            raise ValueError(f"Nonfinite data in {name}")


def load_locked(key):
    locked = json.loads((PRIOR/"locked.json").read_text(encoding="utf8"))[key]["definition"]
    base = variants(key)["base"]
    expected = dict(type="er_filter", period=14, mode="trend", threshold=.5)
    if locked != dict(base, conditions=base["conditions"]+[expected]):
        raise ValueError("The previous candidate differs from the fixed ER comparison")
    return base, locked


def cycles(fills, initial=400):
    """Closed trades only, sequential account returns after fees, before funding."""
    equity = initial
    pnl = qty = 0.
    rows = []
    for f in fills.sort_values("ts_event", kind="stable").itertuples():
        if not qty:
            entry = f.ts_event
        signed = float(f.last_qty) * (1 if f.order_side == "BUY" else -1)
        pnl -= signed * float(f.last_px) + float(str(f.commission).split()[0])
        after = qty + signed
        if abs(after) < 1e-10:
            rows.append(dict(entry=entry, exit=f.ts_event, net=pnl, ret=pnl/equity))
            equity += pnl
            qty = pnl = 0.
        elif qty * after < 0:
            raise ValueError("Reversals require separate attribution")
        else:
            qty = after
    return pd.DataFrame(rows)


def matched_control(baseline, filtered, rng, repetitions=10000):
    """Without replacement per window. This is not a simulation of skipped orders."""
    log = np.log1p(np.asarray(baseline))
    n = len(filtered)
    if not 0 < n <= len(log):
        raise ValueError("Insufficient closed trades")
    idx = np.argpartition(rng.random((repetitions,len(log))), n-1, axis=1)[:, :n]
    simulated = np.expm1(log[idx].sum(axis=1))*100
    observed = np.expm1(np.log1p(filtered).sum())*100
    return dict(n=n, observed=observed, median=np.median(simulated),
                p05=np.quantile(simulated,.05), p95=np.quantile(simulated,.95),
                beaten_pct=100*(simulated<observed).mean()), np.log1p(simulated/100)


def control_table():
    rng = np.random.default_rng(5014)
    rows = []
    for key in KEYS:
        coin = COINS[key]
        combined = np.zeros(10000)
        actual = 0.
        for year in range(2021,2027):
            baseline, filtered = [pd.read_csv(OUT/f"{coin}_{year}_{k}.csv").ret.values
                                  for k in ("base","0.50")]
            result, log = matched_control(baseline,filtered,rng)
            rows.append(dict(coin=coin,year=year,**result))
            if year in NEW:
                combined += log
                actual += np.log1p(filtered).sum()
        print(coin, "held-out geometric control percentile", 100*(combined<actual).mean())
    frame = pd.DataFrame(rows)
    frame.to_csv(OUT/"control.csv",index=False)
    print(frame.round(2).to_string(index=False))


def run(job):
    key, year, level = job
    base, locked = load_locked(key)
    rule = deepcopy(base if level == "base" else locked)
    if level != "base":
        rule["conditions"][-1]["threshold"] = float(level)
    end = f"{year+1}-01-01" if year < 2026 else "2026-11-30"
    start = f"{year}-03-01" if year in NEW else f"{year}-02-01"
    with chdir(OUT if year in NEW else ROOTS[year]):
        row, eq = evaluate((key,level,"new" if year in NEW else "prior",(start,end)),
                           definition=rule,include_fills=True)
    fills = row.pop("fills")
    if level in ("base", "0.50"):
        closed = cycles(fills)
        if len(closed) != row["trades"]:
            raise ValueError("Closed trade count mismatch")
        closed.to_csv(OUT/f"{COINS[key]}_{year}_{level}.csv",index=False)
    turnover = (fills.last_px.astype(float)*fills.last_qty.astype(float)).sum() if len(fills) else 0
    row["turnover"] = round(turnover,2)
    row["gross"] = round(eq.iloc[-1]-400+row["fees"]-row["funding"],2)
    row["no_funding_pct"] = round((eq.iloc[-1]-400-row["funding"])/4,3)
    row["extra_2bp_pct"] = round((eq.iloc[-1]-400-turnover*.0002)/4,3)
    return row,eq


def monthly(eq):
    # A midnight observation marks the end of the preceding trading day.
    return (eq.iloc[1:].groupby((eq.index[1:]-pd.Timedelta(seconds=1)).strftime("%Y-%m"))
            .last().pipe(lambda x: x/x.shift(fill_value=eq.iloc[0])-1)*100)


def interval(values):
    """Paired circular two-month block bootstrap within each held-out year."""
    rng = np.random.default_rng(5014)
    samples = []
    for v in values:
        v = np.asarray(v)
        starts = rng.integers(0,len(v),size=(10000,len(v)//2))
        samples.append((v[starts]+v[(starts+1)%len(v)])/2)
    return np.quantile(np.concatenate(samples,axis=1).mean(axis=1),[.025,.975])


def summarize(metrics, curves):
    comparisons, months = [], []
    for key in KEYS:
        for year in range(2021,2027):
            subset = metrics[(metrics.strategy==key)&(metrics.period==str(year))].set_index("variant")
            a,b = subset.loc["base"],subset.loc["0.50"]
            comparisons.append(dict(coin=COINS[key],year=year,stage=a.stage,
                gain_pp=round(b.ret_pct-a.ret_pct,2),dd_change_pp=round(b.bar_dd_pct-a.bar_dd_pct,2),
                gross_change=round(b.gross-a.gross,2),fee_saved=round(a.fees-b.fees,2),
                funding_change=round(b.funding-a.funding,2),net_change=round(b.end_usdt-a.end_usdt,2)))
            pair = pd.DataFrame({k:monthly(curves[key,year,k]) for k in LEVELS})
            pair["delta"] = pair["0.50"]-pair["base"]
            pair["coin"] = COINS[key]
            pair["year"] = year
            months.append(pair)
    summary = pd.DataFrame(comparisons)
    summary.to_csv(OUT/"attribution.csv",index=False)
    m = pd.concat(months)
    m.to_csv(OUT/"monthly.csv",index_label="month")
    stats = []
    for coin,g in m[m.year.isin(NEW)].groupby("coin"):
        low,high = interval([part.delta.values for _,part in g.groupby("year")])
        stats.append(dict(coin=coin,months=len(g),wins=int((g.delta>0).sum()),mean_pp=g.delta.mean(),
                          median_pp=g.delta.median(),low=low,high=high,
                          excluding_best=g.delta.sort_values().iloc[:-1].mean()))
    pd.DataFrame(stats).to_csv(OUT/"paired.csv",index=False)
    print(summary.to_string(index=False))
    print(pd.DataFrame(stats).round(3).to_string(index=False))


def main():
    (OUT/"data/raw").mkdir(parents=True,exist_ok=True)
    with chdir(OUT):
        for year in NEW:
            for coin in ("SOL","BTC"):
                if "--fetch" in sys.argv:
                    for tf in ("funding","1h"):
                        try:
                            fetch((coin,tf),year)
                        except ValueError as exc:
                            # Short January history and funding intervals below 8h
                            # are acceptable only if the research window is complete.
                            if "Incomplete or duplicate data:" not in str(exc):
                                raise
                check_data(coin,year)
    jobs = [(key,year,level) for key in KEYS for year in range(2021,2027) for level in LEVELS]
    with ProcessPoolExecutor(6) as pool:
        results = dict(zip(jobs,pool.map(run,jobs)))
    metrics = pd.DataFrame([r for r,c in results.values()])
    metrics.to_csv(OUT/"metrics.csv",index=False)
    curves = {k:c for k,(_,c) in results.items()}
    pd.concat(curves,names=["strategy","year","variant","utc"]).rename("equity").to_csv(OUT/"curves.csv")
    summarize(metrics,curves)
    control_table()


if __name__ == "__main__":
    main()
