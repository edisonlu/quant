"""Read-only attribution for D5 paper entries. No order endpoints or account data."""
import json
import os
import sys
import time
from scripts.review_models import PROVIDERS, judge, selection, status

import pandas as pd
import requests

from scripts.d5_paper import FILE, COINS, HOUR, candles, signal

ROOT = FILE.parent / "analysis"


def write(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value,ensure_ascii=False,allow_nan=False,indent=2),encoding="utf8")
    tmp.replace(path)


def packet(coin, daily, t):
    s = signal(daily,t)
    c = daily.loc[:t].close
    return dict(symbol=coin,asof=t.isoformat(),vote=s.four,close=s.close,
                atr_pct=round(100*s.atr/s.close,3),
                returns_pct={str(n):round(float(100*(s.close/c.iloc[-1-n]-1)),3)
                             for n in (1,10,20,60,120)})


def settle(state,ledger):
    """Attribute a whole flat-to-flat cycle at D5 size, including fees and funding."""
    for coin,s in ledger["coins"].items():
        active = state["active"].get(coin)
        if active:
            fills = s["fills"][active["offset"]:]
            if not fills:
                continue
            if fills[0]["time"]!=active["execution"] or fills[0]["delta"]*active["packet"]["vote"]<=0:
                raise ValueError("unmatched ledger")
            qty = 0.
            for i,fill in enumerate(fills):
                qty += fill["delta"]
                if abs(qty)<1e-10 and i<len(fills)-1:
                    raise ValueError("missing exit snapshot")
            if abs(qty-s["qty"])>1e-9:
                raise ValueError("quantity mismatch")
            active["pnl"] = round(s["equity"]-active["base"],6)
            if not s["qty"]:
                active["closed"] = fills[-1]["time"]
                state["closed"].append(state["active"].pop(coin))


def totals(rows):
    def compare(field, source=rows):
        valid = [r for r in source if r.get(field)]
        accepted = [r for r in valid if r[field]["decision"]=="ACCEPT"]
        return dict(n=len(valid),accepted=len(accepted),baseline=sum(r["pnl"] for r in valid),
                    pnl=sum(r["pnl"] for r in accepted))
    groups = {}
    for row in rows:
        if row.get("ai"):
            ai = row["ai"]
            label = ai.get("provider","openai")+" / "+ai.get("model","unknown")
            groups.setdefault(label,[]).append(row)
    return dict(models={k:compare("ai",v) for k,v in groups.items()},n=len(rows),pnl=sum(r["pnl"] for r in rows),
                rule=compare("rule"),ai=compare("ai"))


def refresh():
    ROOT.mkdir(exist_ok=True,parents=True)
    path = ROOT/"history.json"
    state = json.loads(path.read_text(encoding="utf8")) if path.exists() else dict(active={},closed=[])
    ledger = json.loads(FILE.read_text(encoding="utf8"))
    stamp = pd.Timestamp(ledger["asof"])
    now = pd.Timestamp.now(tz="UTC")
    day = stamp.normalize()
    provider = selection()
    mode,model = status(provider)
    key = os.getenv(PROVIDERS[provider][0],"").strip() if mode=="ready" else None
    settle(state,ledger)
    if state.get("day")!=day.isoformat():
        data = {c:packet(c,candles(c,True),day) for c in COINS}
        state.update(day=day.isoformat(),data=data)
        write(ROOT/f"{day.date()}.json",data)
    cutoff = day+HOUR
    if stamp==day and day<=now<cutoff:
        for coin,s in ledger["coins"].items():
            p = state["data"][coin]
            if s["qty"] or not p["vote"]:
                continue
            if coin not in state["active"]:
                state["active"][coin] = dict(packet=p,base=s["equity"],offset=len(s["fills"]),
                    execution=cutoff.isoformat(),rule=dict(decision="ACCEPT" if abs(p["vote"])==1 else "SKIP"))
                write(path,state)
            item = state["active"][coin]
            if key and "attempt" not in item and pd.Timestamp.now(tz="UTC")<cutoff:
                item["attempt"] = dict(provider=provider,model=model)
                write(path,state)
                try:
                    answer = judge(p,key,provider)
                    received = pd.Timestamp.now(tz="UTC")
                    if received>=cutoff:
                        raise ValueError("late review")
                    else:
                        item.update(ai=answer,received=received.isoformat())
                except (requests.RequestException,ValueError,KeyError,IndexError,TypeError,AttributeError):
                    item["error"] = True
                write(path,state)
    for c,r in list(state["active"].items()):
        if stamp>=pd.Timestamp(r["execution"]) and len(ledger["coins"][c]["fills"])==r["offset"]:
            state.setdefault("unfilled",[]).append(state["active"].pop(c))
    write(path,state)
    coins = {}
    for c,s in ledger["coins"].items():
        a = state["active"].get(c,{})
        coins[c] = dict(**state["data"][c],qty=s["qty"],equity=s["equity"],stop=s["stop"],
                        funding=s["funding"],fees=sum(f["fee"] for f in s["fills"]),
                        fills=s["fills"][-3:],rule=a.get("rule"),ai=a.get("ai"),
                        failed=a.get("error",False),entry=a.get("execution"))
    write(ROOT/"public.json",dict(asof=ledger["asof"],checked=now.isoformat(),enabled=bool(key),
        provider=provider,model=model,mode=mode,
        coins=coins,totals=totals(state["closed"]),recent=state["closed"][-5:]))


if __name__=="__main__":
    if sys.argv[1:]==["--watch"]:
        while True:
            try:
                refresh()
            except Exception as exc:
                print(pd.Timestamp.now(tz="UTC"),type(exc).__name__,flush=True)
            time.sleep(120)
    else:
        refresh()
