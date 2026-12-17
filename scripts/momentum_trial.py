"""Frozen daily momentum experiments. Run research first, then blind."""
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from scripts.lowfreq import COINS, END, load, signals, _metrics, _reconstruct_multi_coin_equity
from scripts.momentum_data import ROOT, BLIND
from backtest_perp_trend import load_1h_csv, load_funding_csv

START = pd.Timestamp("2021-06-01", tz="UTC")
COMMON = pd.Timestamp("2023-05-01", tz="UTC")
# Tick and lot in base currency; research symbols follow the existing simulator.
SPECS = {"BTC": (.1,.0001), "ETH": (.01,.001), "SOL": (.01,.01),
         "XRP": (.0001,1), "LINK": (.001,.1), "BNB": (.01,.01), "DOGE": (.00001,10)}


@dataclass(frozen=True)
class Plan:
    risk: float = .01
    weighted: bool = False
    target: float = 0
    buffer: float = 0


PLANS = {"A": Plan(), "B15": Plan(.015), "B20": Plan(.02),
         "C0": Plan(target=.15), "C20": Plan(target=.15,buffer=.2),
         "C25": Plan(target=.15,buffer=.25), "D": Plan(weighted=True),
         "E20": Plan(weighted=True,target=.15,buffer=.20),
         "E25": Plan(weighted=True,target=.15,buffer=.25)}


def panel(px):
    frame = signals(px, "momentum", 30)
    c = frame.close
    frame["four"] = sum(np.sign(c-c.shift(n)) for n in (10,20,60,120)).fillna(0)/4
    frame["vol"] = c.pct_change().rolling(30).std()*np.sqrt(365)
    return frame


def blind_data(coin):
    px = load_1h_csv(ROOT/f"{coin}_price.csv")
    rates = load_funding_csv(ROOT/f"{coin}_funding.csv")
    for df, freq, start in [(px,"1h",COMMON-pd.Timedelta(days=120)),(rates,"8h",COMMON)]:
        grid = pd.date_range(start,END,freq=freq)
        if (df.index.has_duplicates or not df.index.is_monotonic_increasing or len(grid.difference(df.index))
                or not np.isfinite(df.to_numpy()).all()):
            raise ValueError(f"Check {coin} {freq} data before validation")
    return px.loc[:END],rates.loc[:END]


def target_qty(plan, bar, equity, qty, unit, previous, step):
    vote = bar.four if plan.weighted else bar.entry
    if not vote or equity <= 0:
        return 0., unit
    if plan.target:
        if not bar.vol > 0:
            return 0., unit
        unit = min(1.,plan.target/bar.vol)*equity/bar.close
    elif not qty:
        unit = min(equity/bar.close, equity*plan.risk/(2*bar.atr))
    elif previous == vote:
        return qty, unit
    desired = unit*vote
    if qty and qty*desired > 0 and abs(desired-qty) <= plan.buffer*abs(qty):
        return qty, unit
    lots = np.floor(abs(desired)/step+1e-10)
    target = np.sign(desired)*lots*step
    if target and abs(target-qty)*bar.close < 5:
        return qty, unit
    return target,unit


def simulate(coin, px, rates, frame, start, end, plan, cost):
    tick,step = SPECS[coin]
    funding = rates.loc[start:end].funding_rate
    accrued = (-funding*px.close.reindex(funding.index)).cumsum()
    def carry(t):
        i = accrued.index.searchsorted(t,side="left")
        return accrued.iloc[i-1] if i else 0.

    fills = []
    cash,qty,prior,unit,stop,previous = 400.,0.,0.,0.,0.,0.
    adjustments = 0
    def order(t, target):
        nonlocal cash,qty,prior,adjustments
        delta = target-qty
        if qty and target:
            adjustments += 1
        price = px.at[t,"close"]+np.sign(delta)*tick*cost
        fee = abs(delta)*price*.0005*cost
        now = carry(t)
        cash += qty*(now-prior)-delta*price-fee
        qty,prior = target,now
        fills.append(dict(ts_event=t,instrument_id=coin,order_side="BUY" if delta>0 else "SELL",
                          last_qty=abs(delta),last_px=price,commission=fee))
        return price

    for bar in frame.loc[start:end].itertuples():
        t = bar.Index+pd.Timedelta(hours=1)
        if t >= end:
            break
        vote = bar.four if plan.weighted else bar.entry
        if qty and (vote*qty<=0 or (bar.close-stop)*qty<=0):
            order(t,0.)
            previous = 0
            continue
        if not qty and not vote:
            continue
        equity = cash+qty*(bar.close+carry(t)-prior)
        desired,unit = target_qty(plan,bar,equity,qty,unit,previous,step)
        previous = vote
        if abs(desired-qty)>1e-10:
            opening = not qty
            fill = order(t,desired)
            if opening:
                stop = fill-np.sign(qty)*2*bar.atr
    if qty:
        order(end,0.)
    eq,fees,carry_pnl,stats = _reconstruct_multi_coin_equity(
        400,[coin],{coin:coin},{coin:px},{coin:rates},pd.DataFrame(fills),start=start,end=end,bar_equity=True)
    if not np.isclose(eq.iloc[-1],cash,rtol=0,atol=1e-5) or eq.min()<=0:
        raise ValueError("Ledger mismatch or exhausted capital")
    return eq,dict(fees=fees,funding=carry_pnl,trades=stats[coin]["trades"],adjustments=adjustments)


def metrics(eq):
    daily = eq.resample("1D").first()
    return dict(**_metrics(daily),hourly_dd=100*(eq/eq.cummax()-1).min(),
                annual=100*((eq.iloc[-1]/eq.iloc[0])**(365.25/(eq.index[-1]-eq.index[0]).days)-1),
                vol=daily.pct_change().std()*np.sqrt(365)*100)


def batch(data, start, tag):
    frames = {coin:panel(px) for coin,(px,_) in data.items()}
    rows,groups,curves = [],[],{}
    for name,plan in PLANS.items():
        for cost in (1,2):
            balances = []
            for coin,(px,rates) in data.items():
                eq,stats = simulate(coin,px,rates,frames[coin],start,END,plan,cost)
                balances.append(eq)
                rows.append(dict(plan=name,cost=cost,coin=coin,**stats,**metrics(eq)))
            total = sum(balances)
            curves[name,cost] = total.resample("1D").first()
            group = pd.DataFrame(rows[-len(data):])
            groups.append(dict(plan=name,cost=cost,**metrics(total),positive=int((group.annual>0).sum()),
                               **group[["trades","adjustments","fees","funding"]].sum().to_dict()))
    pd.DataFrame(rows).to_csv(ROOT/f"{tag}_coins.csv",index=False)
    pd.concat(curves,axis=1).to_csv(ROOT/f"{tag}_daily.csv")
    result = pd.DataFrame(groups)
    result.to_csv(ROOT/f"{tag}.csv",index=False)
    print(tag,result.round(3).to_string(index=False),flush=True)
    return result


def protocol():
    return dict(plans={k:asdict(v) for k,v in PLANS.items()},
                sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())


def main():
    ROOT.mkdir(exist_ok=True,parents=True)
    lock = ROOT/"frozen.json"
    if sys.argv[1:] == ["research"]:
        data = {coin:load(coin) for coin in COINS}
        all_runs = batch(data,START,"research")
        batch(data,COMMON,"common")
        # Select on the long research panel only. Require drawdown within
        # 20% under both cost regimes, then maximize stressed annual return.
        eligible = all_runs.groupby("plan").hourly_dd.min() >= -20
        stressed = all_runs[all_runs.cost==2].set_index("plan")
        selected = stressed.loc[eligible[eligible].index,"annual"].idxmax()
        lock.write_text(json.dumps(dict(**protocol(),selected=selected),indent=2),encoding="utf8")
        print("Frozen:",selected)
    elif sys.argv[1:] == ["blind"]:
        saved = json.loads(lock.read_text(encoding="utf8"))
        selected = saved.pop("selected")
        if saved != protocol():
            raise ValueError("Research protocol changed")
        print("Preselected:",selected)
        batch({coin:blind_data(coin) for coin in BLIND},COMMON,"blind")
    else:
        raise SystemExit("Pass research or blind")


if __name__=="__main__":
    main()
