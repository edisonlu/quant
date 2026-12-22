"""Matched 24h windows for three independent liquidity hypotheses."""
from pathlib import Path
import numpy as np
import pandas as pd
from scripts.lowfreq import COINS, START, END, load
from scripts.momentum_trial import SPECS, metrics

OUT = Path("output/liquidity/trial")


def signals(px):
    c = px.close
    tr = px.high.combine(c.shift(), max) - px.low.combine(c.shift(), min)
    atr = tr.rolling(14).mean()
    volume = px.volume
    vwap = (((px.high+px.low+c)/3)*volume).rolling(24).sum()/volume.rolling(24).sum()
    move = c.diff(4)
    good = ((move.abs() >= 1.5*atr) & (move*(c-vwap)>0)
            & (volume >= volume.shift().rolling(20).mean()) & (atr>0))
    return pd.DataFrame(dict(side=np.sign(move).where(good,0), atr=atr))


def replay(coin, frame, plan, cost):
    tick, step = SPECS[coin]
    cash = 400.
    equity, records = [], []
    end = None
    for b in frame.itertuples():
        t = b.Index
        if end is not None:
            age = 24-int((end-t)/pd.Timedelta(hours=1))
            added = False
            if age <= 3 and not locked:
                for j,(price,size) in enumerate(orders):
                    if not size:
                        continue
                    if plan=="L1":
                        price = b.open + side*cost*tick
                    elif (price-b.low if side==1 else b.high-price)<tick*cost:
                        continue
                    fee = size*price*.0005*cost
                    cash -= side*size*price+fee
                    qty += size
                    added = True
                    orders[j] = (price,0)
                    rec["layers"] += 1
                    rec["fees"] += fee
            if qty:
                flow = -side*qty*b.close*b.rate
                cash += flow
                rec["funding"] += flow
                adverse,favorable = (b.low,b.high) if side==1 else (b.high,b.low)
                if side*(adverse-stop)<=0:
                    price = min(stop,b.open) if side==1 else max(stop,b.open)
                    reason = "stop"
                elif side*(favorable-target)>=0 and (plan=="L1" or not added):
                    price,reason = target,"target"
                elif t==end:
                    price,reason = b.close,"timeout"
                else:
                    price = None
                    if plan=="L3" and side*(b.close-ref)>=atr:
                        locked = True
                        stop = side*max(side*stop,side*b.close-1.5*atr)
                if price is not None:
                    fill = price-side*tick*cost
                    fee = qty*fill*.0005*cost
                    cash += side*qty*fill-fee
                    rec.update(exit=t,reason=reason,fees=rec["fees"]+fee)
                    qty = 0
                    locked = True
                rec["marked"] = True
            if t==end:
                rec["pnl"] = cash-initial
                records.append(rec)
                end = None
        equity.append(cash+(side*qty*b.close if end is not None else 0))
        if end is None and b.side and t+pd.Timedelta(hours=24)<=frame.index[-1]:
            side,ref,atr = int(b.side),b.close,b.atr
            initial = cash
            stop,target = ref-side*2*atr,ref+side*3*atr
            levels = {"L1":[(0,1)],"L2":[(.5,1)],"L3":[(.25,.4),(.75,.6)]}[plan]
            raw = min(cash/(ref+atr),cash*.01/(2*atr))
            orders = []
            for offset,weight in levels:
                price = side*np.floor(side*(ref-side*offset*atr)/tick)*tick
                size = np.floor(raw*weight/step)*step
                orders.append((price,size if size*price>=5 else 0))
            end = t+pd.Timedelta(hours=24)
            locked,qty = False,0
            rec = dict(coin=coin,plan=plan,cost=cost,time=t,side=side,layers=0,
                       reason="unfilled",fees=0.,funding=0.,marked=False)
    eq = pd.Series(equity,index=frame.index)
    assert eq.min()>0 and np.isclose(eq.iloc[-1]-400,sum(r["pnl"] for r in records))
    return eq,pd.DataFrame(records)


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    data = {}
    for coin in COINS:
        px,rates = load(coin)
        data[coin] = px.join(signals(px)).assign(rate=rates.funding_rate.reindex(px.index,fill_value=0)).loc[START:END]
    rows,logs = [],[]
    for plan in ("L1","L2","L3"):
        for cost in (1,2):
            curves = []
            for coin,frame in data.items():
                eq,log = replay(coin,frame,plan,cost)
                curves.append(eq)
                logs.append(log)
            total = sum(curves)
            log = pd.concat(logs[-3:])
            rows.append(dict(plan=plan,cost=cost,signals=len(log),filled=int(log.marked.sum()),
                             fees=log.fees.sum(),funding=log.funding.sum(),**metrics(total)))
            total.resample("1D").last().to_csv(OUT/f"{plan}_{cost}.csv")
            print(rows[-1],flush=True)
    pd.concat(logs).to_csv(OUT/"orders.csv",index=False)
    pd.DataFrame(rows).to_csv(OUT/"summary.csv",index=False)


if __name__=="__main__":
    main()
