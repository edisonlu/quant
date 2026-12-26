"""Read-only comparison of V3 exits with two protective overlays. Times in UTC seconds."""
import asyncio
from contextlib import closing
import json
import logging
import sqlite3
import time

import requests


def votes(side, bars, flow, market):
    # Last completed 5m against the preceding 15m. Mirror prices for shorts.
    prior = bars[-20:-5]
    last = bars[-5:]
    low = min(min(side*b[1], side*b[2]) for b in prior)
    lower = max(max(side*b[1], side*b[2]) for b in last) < max(
        max(side*b[1], side*b[2]) for b in prior)
    close = side*last[-1][3]
    flags = []
    if close < low or (lower and close < side*prior[-1][3]):
        flags.append("结构")
    nets = [(flow.get(k) or {}).get("15m", {}).get("net") for k in ("spot", "swap")]
    if all(v is not None and side*v < 0 for v in nets):
        flags.append("资金")
    if len(market) == 2 and all(side*v <= -.005 for v in market):
        flags.append("大盘")
    return flags, None not in nets and len(market) == 2


def replay(x, bars, feed, bills):
    """Keep actual exits for remaining units. Only synthetic sales incur modeled slippage."""
    entry, side, qty = x["entry"], x["side"], x["qty"]
    risk = side*(entry-x["stop"])
    fee = x["fee"]
    opens = [r for r in bills if r[1] in ("开多", "开空")]
    contracts = sum(float(r[3]) for r in opens)
    if not contracts or risk <= 0:
        raise ValueError("missing entry")
    start = (max(r[0] for r in opens)//60+1)*60
    end = x.get("closed", 0)//1000
    if end and (abs(sum(r[2] for r in bills)-x["actual"]) > .0001 or
                abs(sum(float(r[3]) for r in bills if r[1]=="平仓成交")-contracts) > 1e-6):
        raise ValueError("incomplete bills")
    # Signed break-even including both fees and 3bp adverse execution.
    be = entry*(1+side*fee)/((1-side*fee)*(1-side*.0003))
    actions = {"B": [], "C": []}
    armed = False
    peak = checks = gaps = 0
    queue = {}
    history = []
    for t, bar in sorted(bars.items()):
        if t < start or (end and t >= end//60*60):
            continue
        if t != start+60*len(history):
            raise ValueError("minute gap")
        op, hi, lo, close = bar
        history.append(bar)
        best = max(side*(hi-entry), side*(lo-entry))
        peak = max(peak, best/risk)
        # Decisions use only closed candles. No same-bar protection at activation.
        if armed:
            for name, steps in actions.items():
                if steps and steps[-1][1] == 1:
                    continue
                if name=="C" and t in queue:
                    flags = queue[t]
                    if len(flags)==3 or (len(flags)==2 and not steps):
                        steps.append((t, 1 if len(flags)==3 else .5, op, "+".join(flags)))
                        if steps[-1][1]==1:
                            continue
                if (name=="B" or steps) and min(side*(lo-be), side*(hi-be)) <= 0:
                    steps.append((t, 1, op if side*(op-be)<0 else be, "保本"))
        armed |= best >= risk-1e-10
        cut = t+60
        if armed and cut%300==0 and len(history)>=20 and not (actions["C"] and actions["C"][-1][1]==1):
            seen, flow, market = feed.get(cut, (cut, {}, []))
            if seen > cut+300:
                flow, market = {}, []
            flags, full = votes(side, history, flow, market)
            checks += 1
            gaps += int(not full)
            if len(flags)>=2:
                queue[max(cut,(seen//60+1)*60)] = flags

    def settle(steps):
        # Weight actual partial fills and funding by the fraction still following A.
        result = 0.
        scale = 1.
        remaining = qty
        events = [(r[0], 0, r) for r in bills] + [(r[0], 1, r) for r in steps]
        for at, synthetic, r in sorted(events, key=lambda e:e[:2]):
            if not synthetic:
                result += scale*r[2]
                if r[1]=="平仓成交":
                    remaining -= qty*float(r[3])/contracts
            else:
                price = r[2]*(1-side*.0003)
                result += scale*remaining*r[1]*(side*(price-entry)-fee*price)
                scale *= 1-r[1]
        return round(result, 6)

    out = dict(coin=x["coin"], signal=x["signal"], opened=start, closed=end,
               peak=round(peak,3), checks=checks, gaps=gaps, actions=actions)
    if end:
        out.update(A=x["actual"], B=settle(actions["B"]), C=settle(actions["C"]))
    return out


def report(rows):
    result = {}
    for key in "ABC":
        net = high = dd = wins = losses = saved = missed = 0
        def when(r):
            steps = r["actions"].get(key, [])
            return steps[-1][0] if steps and steps[-1][1]==1 else r["closed"]
        for r in sorted(rows, key=when):
            val = r[key]
            net += val
            high = max(high, net)
            dd = max(dd, high-net)
            wins += max(0, val)
            losses += min(0, val)
            saved += int(r["peak"]>=1 and r["A"]<0 and val>=0)
            missed += int(r["A"]>0 and val<r["A"]-.0001)
        result[key] = dict(net=net, dd=dd, saved=saved, missed=missed,
                           win=wins/max(1,sum(r[key]>0 for r in rows)),
                           loss=losses/max(1,sum(r[key]<0 for r in rows)))
    return result


def candles(db, coin, start, end):
    cached = dict(db.execute("SELECT stamp,body FROM bars WHERE coin=? AND stamp>=? AND stamp<?",
                             (coin,start,end)))
    bars = {t:json.loads(body) for t,body in cached.items()}
    cursor = end
    while cursor>start:
        if cursor-60 in bars:
            cursor -= 60
            continue
        res = requests.get("https://www.okx.com/api/v5/market/history-candles",
            headers={"x-simulated-trading":"1"}, timeout=8,
            params=dict(instId=coin+"-USDT-SWAP",bar="1m",after=cursor*1000,limit=300))
        res.raise_for_status()
        batch = {int(a[0])//1000:list(map(float,a[1:5])) for a in res.json()["data"]
                 if a[8]=="1" and start<=int(a[0])//1000<cursor}
        if cursor-60 not in batch:
            raise ValueError("missing candle")
        with db:
            db.executemany("INSERT OR IGNORE INTO bars VALUES(?,?,?)",
                           [(coin,t,json.dumps(v)) for t,v in batch.items()])
        bars.update(batch)
        cursor = min(batch)
    if len(bars)!=(end-start)//60:
        raise ValueError("incomplete path")
    return bars


def evaluate(x, db, ledger, flow, now):
    coin = x["coin"]
    bills = ledger.execute("SELECT at,action,delta,contracts FROM bills WHERE coin=? AND signal=? ORDER BY at",
                           (coin,x["signal"])).fetchall()
    start = (max(r[0] for r in bills if r[1] in ("开多","开空"))//60+1)*60
    end = (x["closed"]//1000 if x.get("closed") else now-65)//60*60
    bars = candles(db, coin, start, end)
    prices = {(c,t):v for c,t,v in flow.execute(
        "SELECT coin,end,price FROM prices WHERE coin IN ('BTC','ETH') AND end BETWEEN ? AND ?",
        (start-900,end))}
    feed = {}
    for t,seen,body in flow.execute("SELECT end,seen,body FROM flow WHERE coin=? AND end BETWEEN ? AND ?",
                                    (coin,start,end)):
        market = [prices[c,t]/prices[c,t-900]-1 for c in ("BTC","ETH")
                  if (c,t) in prices and (c,t-900) in prices]
        feed[t] = seen,json.loads(body),market
    return replay(x,bars,feed,bills)


def sync(root, demo):
    if not demo.exists():
        return
    book = json.loads(demo.read_text(encoding="utf8"))
    path = root/"state/exit_compare.json"
    now = int(time.time())
    old = json.loads(path.read_text(encoding="utf8")) if path.exists() else {"since":now,"rows":[]}
    done = {(r["coin"],r["signal"]):r for r in old["rows"] if r.get("closed")}
    rows = []
    with closing(sqlite3.connect(root/"state/exit_bars.sqlite3")) as db, \
         closing(sqlite3.connect((root/"state/ai_history.sqlite3").as_uri()+"?mode=ro",uri=True)) as ledger, \
         closing(sqlite3.connect((demo.parent/"flow.sqlite3").as_uri()+"?mode=ro",uri=True)) as flow:
        db.execute("CREATE TABLE IF NOT EXISTS bars(coin TEXT,stamp INTEGER,body TEXT,PRIMARY KEY(coin,stamp))")
        for x in book.get("shadow",[]):
            try:
                row = done.get((x["coin"],x["signal"])) or evaluate(x,db,ledger,flow,now)
            except Exception:
                logging.exception("exit comparison pending %s",x["coin"])
                row = dict(coin=x["coin"],signal=x["signal"],error=True)
            rows.append(row)
    groups = {}
    for name,forward in (("forward",True),("history",False)):
        sample = [r for r in rows if r.get("closed") and (r["signal"]>=old["since"])==forward]
        groups[name] = dict(n=len(sample),stats=report(sample))
    data = dict(since=old["since"],asof=now,rows=rows,groups=groups)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,allow_nan=False),encoding="utf8")
    tmp.replace(path)


async def loop(root):
    from scripts.demo_gate import DEMO
    while True:
        try:
            await asyncio.to_thread(sync,root,DEMO)
        except Exception:
            logging.exception("exit comparison unavailable")
        await asyncio.sleep(90)
