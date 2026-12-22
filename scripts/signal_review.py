"""Forward-only signal review. No trading client, model calls, or order permissions."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import sqlite3
import time

import requests

from scripts import entry_signals as signals, market_review
from scripts.active_paper import ROOT, STEP, write

DB = ROOT/"signals.sqlite3"
REPORT = ROOT/"review.json"
HOURS = (1,4,12)
SCHEMA = """
CREATE TABLE IF NOT EXISTS scans (
 coin TEXT NOT NULL, at INTEGER NOT NULL, price REAL NOT NULL,
 kind TEXT, side INTEGER, level REAL, trend4h TEXT, conflict INTEGER,
 decision TEXT, reason TEXT, model TEXT,
 r1 REAL, r4 REAL, r12 REAL, PRIMARY KEY(coin,at)
);
CREATE INDEX IF NOT EXISTS scan_time ON scans(at);
"""


def classify(frames, status, setup, reason, model):
    """One candidate per closed bar. Actual model input takes priority."""
    actual = setup is not None
    shape = setup or signals.candidate(frames) or signals.candidate(frames,shape_only=True)
    if not shape:
        return None
    if actual and setup.get("policy")=="V2" and status in ("LONG","SHORT","SKIP","WAIT"):
        tier = {"trial":"轻仓","standard":"标准仓"}.get(setup.get("tier"),"")
        reason = "V2 " + tier + " · " + reason
    decision = status if actual and status in ("LONG","SHORT","WAIT","SKIP") else "FILTER"
    if decision=="FILTER":
        reason = status
        if status=="观察 · 未出现入场形态":
            reason="15m / 1H 趋势或量加权价未确认"
        model = None
    f4 = frames["4H"]["trend"]
    return (shape["kind"],shape["side"],shape["level"],f4,
            int(signals.conflict_4h(frames,shape["side"])),decision,reason,model)


def insert(db,coin,end,frames,status,setup=None,reason="",model=None):
    f=frames["15m"]
    if datetime.fromisoformat(f["asof"]).timestamp()!=end or not 0<f["close"]<math.inf:
        raise ValueError("invalid signal reference")
    fields=classify(frames,status,setup,reason,model)
    db.execute("""INSERT OR IGNORE INTO scans
        (coin,at,price,kind,side,level,trend4h,conflict,decision,reason,model)
        VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(coin,end,f["close"],*(fields or (None,)*8)))


def price_at(coin,target):
    # When a scan was missed, recover only the exact completed target candle.
    reply=requests.get("https://www.okx.com/api/v5/market/history-candles",
                       params=dict(instId=coin+"-USDT-SWAP",bar="15m",after=str(target*1000),limit=3),timeout=7)
    reply.raise_for_status()
    for x in reply.json()["data"]:
        if x[8]=="1" and int(x[0])==(target-STEP)*1000 and 0<float(x[4])<math.inf:
            return float(x[4])
    return None


def settle(db,coin,end):
    missing={}
    for h in HOURS:
        column=f"r{h}"
        pending=db.execute(f"""SELECT at,price,side FROM scans WHERE coin=? AND kind IS NOT NULL
                     AND {column} IS NULL AND at<=? ORDER BY at DESC""",(coin,end-h*3600)).fetchall()
        for at,base,side in pending:
            target=at+h*3600
            match=db.execute("SELECT price FROM scans WHERE coin=? AND at=?",(coin,target)).fetchone()
            if match:
                close=match[0]
            else:
                if target not in missing and len(missing)<5:
                    missing[target]=price_at(coin,target)
                close=missing.get(target)
            if close is not None:
                value=round(side*(close/base-1)*100,6)
                db.execute(f"UPDATE scans SET {column}=? WHERE coin=? AND at=?",(value,coin,at))


def stats(rows):
    result={"n":len(rows)}
    for h in HOURS:
        values=[r[f"r{h}"] for r in rows if r[f"r{h}"] is not None]
        result[str(h)]=dict(n=len(values),positive=sum(v>0 for v in values),
                            mean=round(sum(values)/len(values),4) if values else None)
    pairs=[r for r in rows if r["r4"] is not None and r["r12"] is not None]
    result["sustained"]=dict(n=len(pairs),positive=sum(r["r4"]>0 and r["r12"]>0 for r in pairs))
    return result


def report(db,end):
    since=end-30*86400
    rows=[dict(r) for r in db.execute("""SELECT * FROM scans WHERE at>? AND at<=? AND kind IS NOT NULL
            ORDER BY at DESC,coin""",(since,end))]
    # Compare signal close against the next close, with a common 4h exit.
    for r in rows:
        if r["decision"] in ("LONG","SHORT") and r["r4"] is not None:
            nxt=db.execute("SELECT price FROM scans WHERE coin=? AND at=?",(r["coin"],r["at"]+STEP)).fetchone()
            if nxt and nxt[0]>0:
                end_price=r["price"]*(1+r["side"]*r["r4"]/100)
                r["delayed4"]=round(r["side"]*(end_price/nxt[0]-1)*100,6)
    groups={}
    for name,conflict in (("all",None),("conflict",1),("regular",0)):
        subset=[r for r in rows if conflict is None or r["conflict"]==conflict]
        groups[name]={label:stats([r for r in subset if r["decision"] in choices])
                      for label,choices in (("pass",("LONG","SHORT")),("wait",("WAIT",)),
                                            ("skip",("SKIP",)),("filter",("FILTER",)))}
    scans={r[0]:r[1] for r in db.execute("SELECT coin,max(at) FROM scans GROUP BY coin")}
    return dict(asof=end,scans=scans,groups=groups,recent=rows[:120])


def observe(coin,end,frames,status,setup,reason,model):
    if frames is None:
        frames=market_review.market(coin,datetime.fromtimestamp(end,timezone.utc))
    with closing(sqlite3.connect(DB)) as db:
        db.row_factory=sqlite3.Row
        db.executescript(SCHEMA)
        with db:
            insert(db,coin,end,frames,status,setup,reason,model)
        with db:
            settle(db,coin,end)
        write(REPORT,report(db,end))


class Observer:
    """Keep public market requests and review failures off the order path."""
    def __init__(self):
        self.worker=ThreadPoolExecutor(1,thread_name_prefix="review")
        self.scheduled={}

    def capture(self,coin,end,trace,row,blocked,model):
        if self.scheduled.get(coin)==end:
            return
        frames=trace.get("frames")
        state=blocked or row["status"]
        setup=row.get("setup") if frames and not blocked and row["last"]==end else None
        # Immediate submission may already have changed the execution status.
        state,setup,reason=trace.get("approval",(state,setup,row.get("reason","")))
        args=(coin,end,frames,state,setup,reason,model)
        self.worker.submit(self._record,args)
        self.scheduled[coin]=end

    @staticmethod
    def _record(args):
        for attempt in range(3):
            try:
                observe(*args)
                return
            except Exception as exc:
                print("review",args[0],args[1],type(exc).__name__)
                if attempt<2:
                    time.sleep(5)

