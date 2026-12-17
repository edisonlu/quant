"""Local, public-market-only D5 ledger. No exchange order or account client."""
import json
import math
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pandas as pd
import requests

from scripts.momentum_trial import COINS, SPECS, Plan, target_qty

FILE = Path(__file__).resolve().parents[1] / "output/momentum/d5_paper.json"
PLAN = Plan(.03, weighted=True)
HOUR = pd.Timedelta(hours=1)


def public(route, coin, **params):
    response = requests.get("https://www.okx.com/api/v5/" + route,
                            params=dict(instId=coin+"-USDT-SWAP", **params), timeout=15)
    response.raise_for_status()
    data = response.json()
    if data["code"] != "0":
        raise ValueError(data["code"])
    return data["data"]


def candles(coin, daily):
    rows = public("market/candles", coin, bar="1Dutc" if daily else "1H", limit=180)
    frame = pd.DataFrame([r[:5] for r in rows if r[8]=="1"],
                         columns=["ts","open","high","low","close"])
    step = 24*HOUR if daily else HOUR
    frame.index = pd.to_datetime(frame.pop("ts").astype("int64"),unit="ms",utc=True)+step
    frame = frame.astype(float).sort_index()
    if len(frame)<150 or not frame.index.to_series().diff().iloc[1:].eq(step).all() or not (
            (frame>0) & (frame<float("inf"))).all().all():
        raise ValueError("Invalid candle history")
    return frame


def signal(daily, t):
    history = daily.loc[:t]
    close = history.close
    if len(close)<121 or close.index[-1]!=t:
        raise ValueError("Incomplete warmup")
    tr = history.high.combine(close.shift(),max)-history.low.combine(close.shift(),min)
    vote = sum(int(close.iloc[-1]>close.iloc[-1-n])-int(close.iloc[-1]<close.iloc[-1-n])
               for n in (10,20,60,120))/4
    return SimpleNamespace(close=float(close.iloc[-1]), atr=float(tr.tail(20).mean()), four=vote)


def advance(s, coin, t, price, bar=None, rate=0.):
    tick,step = SPECS[coin]
    q = s["qty"]
    s["cash"] -= q*price*rate
    s["funding"] -= q*price*rate
    if bar is not None:
        if q and (bar.four*q<=0 or (bar.close-s["stop"])*q<=0):
            desired = 0.
        else:
            desired,s["unit"] = target_qty(PLAN,bar,s["cash"]+q*bar.close,q,
                                            s["unit"],s["previous"],step)
        s["previous"] = bar.four
        delta = float(desired-q)
        if abs(delta)>1e-10:
            fill = price+math.copysign(tick,delta)
            fee = abs(delta)*fill*.0005
            s["cash"] -= delta*fill+fee
            s["qty"] = float(desired)
            if not q:
                s["stop"] = fill-math.copysign(2*bar.atr,delta)
            if not desired:
                s["stop"] = None
            s["fills"].append(dict(time=t.isoformat(),delta=delta,price=fill,fee=fee))
    s["equity"] = s["cash"]+s["qty"]*price
    if s["equity"]<=0:
        raise ValueError("Paper capital exhausted")


def refresh():
    now = pd.Timestamp.now(tz="UTC").floor("h")
    state = json.loads(FILE.read_text(encoding="utf8")) if FILE.exists() else None
    if state is None:
        state = dict(start=now.isoformat(),asof=now.isoformat(),
                     coins={c:dict(qty=0.,unit=0.,cash=400.,equity=400.,stop=None,
                                   previous=0.,funding=0.,fills=[]) for c in COINS})
    elif pd.Timestamp(state["asof"])>=now:
        return
    last = pd.Timestamp(state["asof"])
    for coin in COINS:
        s = state["coins"][coin]
        daily = candles(coin,True)
        hourly = candles(coin,False)
        s["vote"] = signal(daily,now.normalize()).four
        if now not in hourly.index or last < hourly.index[0]:
            raise ValueError("Hourly feed stale or gap beyond replay window")
        rates = {pd.to_datetime(int(r["fundingTime"]),unit="ms",utc=True):
                 float(r.get("realizedRate") or r["fundingRate"])
                 for r in public("public/funding-rate-history",coin,limit=100)}
        for t,price in hourly.close.loc[last+HOUR:now].items():
            if t.hour%8==0 and s["qty"] and t not in rates:
                raise ValueError("Pending funding rate")
            bar = signal(daily,t-HOUR) if t.hour==1 and t-HOUR>pd.Timestamp(state["start"]) else None
            advance(s,coin,t,price,bar,rates.get(t,0.))
    state["asof"] = now.isoformat()
    state["equity"] = sum(s["equity"] for s in state["coins"].values())
    FILE.parent.mkdir(parents=True,exist_ok=True)
    temp = FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state,indent=2,allow_nan=False),encoding="utf8")
    temp.replace(FILE)


if __name__=="__main__":
    if sys.argv[1:]==["--watch"]:
        while True:
            try:
                refresh()
            except Exception as exc:
                print(pd.Timestamp.now(tz="UTC"),exc,flush=True)
            time.sleep(120)
    else:
        refresh()

