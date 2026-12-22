"""Read-only attribution. Freeze information at signal or first regular fill."""
import json
import logging
import sqlite3
import time
from bisect import bisect_right
from contextlib import closing
from collections import defaultdict

from scripts import flow_data as f


def labels(body, side):
    yield "全部已匹配"
    spot = body.get("spot",{}).get("1h",{}).get("net")
    swap = body.get("swap",{}).get("1h",{}).get("net")
    if spot:
        yield "现货同向" if spot*side>0 else "现货反向"
        if swap:
            yield "现货合约背离" if swap*spot<0 else "现货合约一致"
    oi = [x["1h"] for x in body["oi"].values()]
    if len(oi)==3:
        yield "三所增仓" if min(oi)>0 else "三所减仓" if max(oi)<0 else "三所分化"
    p = body.get("fund",{}).get("p30")
    if p is not None:
        yield "费率高位" if p>=90 else "费率低位" if p<=10 else "费率中间区间"
    if "accounts" in body and "topPositions" in body:
        if (body["accounts"]-1)*(body["topPositions"]-1)<0:
            yield "账户与大户持仓分歧"


def summarize(events, history, times):
    groups = defaultdict(list)
    missing = 0
    recent = []
    for coin,at,side,source,returns in events:
        i = bisect_right(times[coin],at)-1
        if i<0 or at-history[coin][i]["end"]>600:
            missing += 1
            continue
        body = history[coin][i]
        tags = list(labels(body,side))
        for tag in tags:
            groups[tag].append(returns)
        if len(recent)<8:
            recent.append(dict(coin=coin,at=at,side=side,source=source,tags=tags[1:],end=body["end"]))
    rows = []
    for tag,items in groups.items():
        stats = []
        for col in zip(*items):
            valid = [v for v in col if v is not None]
            n = len(valid)
            stats.append(dict(n=n,mean=round(sum(valid)/n,4),win=round(100*sum(x>0 for x in valid)/n,1)) if n else None)
        rows.append(dict(tag=tag,count=len(items),stats=stats))
    return dict(rows=rows,missing=missing,recent=recent)


def snapshot(fills):
    now = int(time.time())
    start = now-30*86400
    history,times = defaultdict(list),defaultdict(list)
    try:
        with closing(f.read(f.DB)) as db:
            for coin,seen,body in db.execute("SELECT coin,seen,body FROM flow WHERE end>=? ORDER BY seen",(start-600,)):
                history[coin].append(json.loads(body))
                times[coin].append(seen)
            prices = {(c,t):p for c,t,p in db.execute("SELECT coin,end,price FROM prices WHERE end>=?",(start,))}
    except (sqlite3.Error,OSError,ValueError):
        return None
    result = dict(now=now,coins={c:items[-1] for c,items in history.items() if items})
    try:
        with closing(f.read(f.DB)) as db:
            result["feedGap"] = {coin:json.loads(body) for coin,body in db.execute(
                "SELECT coin,body FROM feed_gap WHERE end=?",(now//14400*14400,))}
    except (sqlite3.Error,OSError,ValueError):
        result["feedGap"] = {}
    try:
        with closing(f.read(f.ROOT/"signals.sqlite3")) as db:
            rows = db.execute("""SELECT coin,at,side,decision,r1,r4,r12 FROM scans
                WHERE kind IS NOT NULL AND at>=? ORDER BY at DESC""",(start,))
            result["ai"] = summarize(((c,t,s,d,(a,b,h)) for c,t,s,d,a,b,h in rows),history,times)
    except (sqlite3.Error,OSError):
        logging.warning("flow: AI review unavailable")
    try:
        with closing(f.read(fills)) as db:
            rows = db.execute("""SELECT coin,ts_ns,action,strategy_id,price FROM pod_fills
                WHERE ts_ns>=? AND action IN ('OPEN_LONG','OPEN_SHORT') AND abs(pos_before)<1e-9
                AND price>0 ORDER BY ts_ns DESC""",(start*10**9,))
            events = []
            for c,ns,act,strategy,price in rows:
                if c not in f.COINS:
                    continue
                side = 1 if act=="OPEN_LONG" else -1
                t = ns//10**9
                values = []
                for hours in (1,4,12):
                    close = prices.get((c,((ns+300*10**9-1)//(300*10**9))*300+hours*3600))
                    values.append(side*100*(close/price-1) if close else None)
                events.append((c,t,side,strategy,values))
            result["regular"] = summarize(events,history,times)
    except (sqlite3.Error,OSError):
        logging.warning("flow: regular fills unavailable")
    return result
