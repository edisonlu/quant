"""Isolated low-frequency research. Run python -m scripts.lowfreq [--fetch]."""
from contextlib import chdir
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from backtest_multitimeframe import resample_timeframe
from backtest_perp_trend import load_1h_csv, load_funding_csv, make_perp_instrument
from backtest_portfolio_trend import _reconstruct_multi_coin_equity
from backtest_pods import _metrics
from strategies.base import floor_order_qty
from scripts.phase5_external import fetch

OUT = Path("output/lowfreq")
COINS = ("BTC", "ETH", "SOL")
START = pd.Timestamp("2021-05-01", tz="UTC")
END = pd.Timestamp("2026-11-30", tz="UTC")
RULES = {"momentum": (24,30,36), "squeeze": (16,20,24), "turtle": (44,55,66)}


def load(coin):
    frames, rates = [], []
    for year in range(2021, 2027):
        root = {2021: OUT if coin=="ETH" else Path("output/phase5c"),
                2022: OUT if coin=="ETH" else Path("output/phase5c"),
                2023: Path("output/phase5b"), 2025: Path("output/phase5")}.get(year, Path(".")) / "data"
        frames.append(load_1h_csv(root / f"OKX-{coin}-SWAP-1h-{year}.csv"))
        rates.append(load_funding_csv(root / f"{coin}USDT-funding-{year}.csv"))
    px = pd.concat(frames).loc[:END]
    funding = pd.concat(rates)
    okx = load_funding_csv(Path(f"data/OKX-{coin}-SWAP-funding.csv"))
    funding = pd.concat([funding.loc[funding.index < okx.index[0]],okx]).loc[:END]
    for data, freq, start in [(px,"1h","2021-01-23"),(funding,"8h",START)]:
        expected = pd.date_range(pd.to_datetime(start,utc=True),END,freq=freq,tz="UTC")
        if not data.index.is_monotonic_increasing or data.index.has_duplicates or len(expected.difference(data.index)):
            raise ValueError(f"{coin} gaps or duplicates in {freq} cache")
        if not np.isfinite(data.to_numpy()).all():
            raise ValueError(f"Invalid {coin} values")
    return px,funding


def signals(hourly, name, n):
    bars = resample_timeframe(hourly, "4H" if name=="squeeze" else "1D")
    bars = bars.loc[:hourly.index[-1]]
    c,h,l = bars.close,bars.high,bars.low
    tr = pd.concat([h-l,(h-c.shift()).abs(),(l-c.shift()).abs()],axis=1).max(axis=1)
    atr = tr.rolling(20).mean()
    out = pd.DataFrame(dict(close=c,atr=atr),index=bars.index)
    if name == "momentum":
        votes = sum(np.sign(c-c.shift(k*n)) for k in (1,2,3))
        out["entry"] = np.sign(votes).fillna(0)
        out["long_exit"],out["short_exit"] = votes<0,votes>0
    else:
        up = c > h.shift().rolling(n).max()
        down = c < l.shift().rolling(n).min()
        if name == "squeeze":
            # A breakout must follow a recent low in normalized Bollinger width.
            width = c.rolling(20).std()/c.rolling(20).mean()
            tight = width <= width.rolling(120).quantile(.20)
            ready = tight.shift(1).rolling(6).max().eq(1)
            up,down = up & ready,down & ready
            middle = c.rolling(20).mean()
            out["long_exit"],out["short_exit"] = c<middle,c>middle
        else:
            out["long_exit"] = c < l.shift().rolling(20).min()
            out["short_exit"] = c > h.shift().rolling(20).max()
        out["entry"] = up.astype(int)-down.astype(int)
    return out


def replay(coin, hourly, rates, sig, start, end, cost=1):
    """Execute at next hour close. Stop checks only at strategy bar closes."""
    inst = make_perp_instrument("okx",coin)
    tick = float(inst.price_increment)
    cash,qty,stop = 400.,0.,0.
    fills = []
    funding = rates.loc[start:end].funding_rate
    flows = (-funding*hourly.close.reindex(funding.index)).cumsum()

    def cumulative(t):
        i = flows.index.searchsorted(t,side="left")
        return flows.iloc[i-1] if i else 0.

    def order(t, delta):
        nonlocal cash,qty,prior
        now = cumulative(t)
        cash += qty*(now-prior)
        prior = now
        price = hourly.at[t,"close"] + np.sign(delta)*cost*tick
        fee = abs(delta)*price*cost*.0005
        cash -= delta*price+fee
        qty += delta
        fills.append(dict(ts_event=t,instrument_id=coin,order_side="BUY" if delta>0 else "SELL",
                          last_qty=abs(delta),last_px=price,commission=fee))
        return price

    prior = 0.
    for bar in sig.loc[start:end].itertuples():
        t = bar.Index + pd.Timedelta(hours=1)
        if t>=end:
            break
        if qty:
            leave = (bar.long_exit or bar.close<=stop) if qty>0 else (bar.short_exit or bar.close>=stop)
            if leave:
                order(t,-qty)
            continue
        if bar.entry and bar.atr>0 and cash>0:
            raw = min(cash*.01/(2*bar.atr), cash/bar.close)
            size = floor_order_qty(raw,bar.close,inst)
            if size:
                fill = order(t,bar.entry*float(size))
                stop = fill-bar.entry*2*bar.atr
    if qty:
        order(end,-qty)
    report = pd.DataFrame(fills)
    eq,fees,carry,stats = _reconstruct_multi_coin_equity(
        400,[coin],{coin:coin},{coin:hourly},{coin:rates},report,start=start,end=end,bar_equity=True)
    if not np.isclose(cash,eq.iloc[-1],atol=1e-6,rtol=0) or eq.min()<=0:
        raise ValueError("Equity reconciliation failed or account exhausted")
    daily = eq.loc[(eq.index==eq.index.normalize()) | (eq.index==end) | (eq.index==start)]
    m = _metrics(daily)
    pnl = []
    for a,b in zip(fills[::2],fills[1::2]):
        direction = 1 if a["order_side"]=="BUY" else -1
        move = b["last_px"]-a["last_px"]+cumulative(b["ts_event"])-cumulative(a["ts_event"])
        pnl.append(direction*a["last_qty"]*move-a["commission"]-b["commission"])
    if not np.isclose(sum(pnl),cash-400,atol=1e-6):
        raise ValueError("Round-trip PnL mismatch")
    return dict(ret=m["ret_pct"], cagr=100*((cash/400)**(365.25/(end-start).days)-1) if (end-start).days else np.nan,
                dd=100*(eq/eq.cummax()-1).min(), sharpe=m["sharpe"],trades=stats[coin]["trades"],
                fees=fees, funding=carry, gains=sum(max(v,0) for v in pnl),losses=sum(max(-v,0) for v in pnl)),eq


def walk_forward(frame):
    rows = []
    for name,params in RULES.items():
        group = frame[(frame.rule==name)&(frame.cost==1)]
        for year in range(2023,2027):
            past = group[group.year.isin([year-2,year-1])]
            if len(past)!=18:
                raise ValueError("Incomplete two-year training panel")
            score = (past.ret + .5*past.dd).groupby(past.n).median()
            n = score.idxmax()
            for cost in (1,2):
                test = frame[(frame.year==year)&(frame.rule==name)&(frame.n==n)&(frame.cost==cost)]
                if len(test)!=3:
                    raise ValueError("Missing out-of-sample coin")
                loss = test.losses.sum()
                rows.append(dict(rule=name,year=year,n=n,cost=cost,ret=test.ret.mean(),
                                 positive=int((test.ret>0).sum()),trades=test.trades.sum(),
                                 pf=test.gains.sum()/loss if loss else np.nan))
    return pd.DataFrame(rows)


def main():
    (OUT/"data/raw").mkdir(exist_ok=True,parents=True)
    if "--fetch" in sys.argv:
        with chdir(OUT):
            for year in (2021,2022):
                for tf in ("1h","funding"):
                    fetch(("ETH",tf),year)
    runs, continuous, curves, segments = [], [], {}, {}
    for coin in COINS:
        px, rates = load(coin)
        for name,params in RULES.items():
            for n in params:
                sig = signals(px,name,n)
                for cost in (1,2):
                    meta = dict(coin=coin,rule=name,n=n,cost=cost)
                    if n==params[1]:
                        stats,hourly = replay(coin,px,rates,sig,START,END,cost)
                        continuous.append(dict(**meta,**stats))
                        curves[name,coin,cost] = hourly
                    for year in range(2021,2027):
                        start = max(START,pd.Timestamp(f"{year}-01-01",tz="UTC"))
                        end = min(END,pd.Timestamp(f"{year+1}-01-01",tz="UTC"))
                        stats,segment = replay(coin,px,rates,sig,start,end,cost)
                        segments[name,year,n,cost,coin] = segment
                        runs.append(dict(**meta,year=year,**stats))
            print(coin,name,flush=True)
    panel = pd.DataFrame(runs)
    panel.to_csv(OUT/"annual.csv",index=False)
    pd.DataFrame(continuous).to_csv(OUT/"continuous.csv",index=False)
    pd.concat(curves,axis=1).resample("1D").first().to_csv(OUT/"daily.csv")
    wf = walk_forward(panel)
    wf.to_csv(OUT/"walk.csv",index=False)
    summary = []
    chart = {}
    for (rule,cost), group in wf.groupby(["rule","cost"]):
        current = sum(curves[rule,c,cost] for c in COINS)
        parts = []
        capital = 1200.
        for row in group.itertuples():
            path = sum(segments[rule,row.year,row.n,cost,c] for c in COINS)*capital/1200
            parts.append(path.iloc[1:] if parts else path)
            capital = path.iloc[-1]
        for kind,series in [("fixed",current),("walk",pd.concat(parts))]:
            daily = series.resample("1D").first()
            chart[rule,kind,cost] = daily
            days = (series.index[-1]-series.index[0]).days
            summary.append(dict(rule=rule,mode=kind,cost=cost,**_metrics(daily),
                                hourly_dd=100*(series/series.cummax()-1).min(),
                                annual=100*((series.iloc[-1]/1200)**(365.25/days)-1)))
    pd.concat(chart,axis=1).to_csv(OUT/"portfolio_daily.csv")
    pd.DataFrame(summary).to_csv(OUT/"summary.csv",index=False)
    print(pd.DataFrame(summary).round(3).to_string(index=False))
    print(wf.round(3).to_string(index=False))


if __name__ == "__main__":
    main()
