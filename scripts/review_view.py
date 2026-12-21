"""Read-only view of the active review and a separate pre-upgrade archive."""
from contextlib import closing
from datetime import datetime
import json
import math
import sqlite3

from scripts import signal_review as live

ARCHIVE = live.ROOT/"pre_upgrade_review.json"


def snapshot():
    try:
        with closing(sqlite3.connect(live.DB.as_uri()+"?mode=ro",uri=True,timeout=0.35)) as db:
            db.row_factory=sqlite3.Row
            db.execute("BEGIN")
            end=db.execute("SELECT max(at) FROM scans").fetchone()[0]
            if not end:
                return None
            data=live.report(db,end)
            first,total=db.execute("SELECT min(at),count(*) FROM scans WHERE at>?",(end-30*86400,)).fetchone()
            data.update(first=first,total=total)
            # Include sparse reverse candidates even after 120 newer ordinary signals.
            if len(data["recent"])==120:
                for conflict in (0,1):
                    data["recent"].extend(dict(r) for r in db.execute(
                        """SELECT * FROM scans WHERE at>? AND conflict=? AND kind IS NOT NULL
                           ORDER BY at DESC,coin LIMIT 120""",(end-30*86400,conflict)))
                data["recent"]=sorted({(r["at"],r["coin"]):r for r in data["recent"]}.values(),
                                      key=lambda r:-r["at"])
    except sqlite3.Error:
        try:
            data=json.loads(live.REPORT.read_text(encoding="utf8"))
        except (OSError,ValueError):
            return None
    try:
        data["archive"]=json.loads(ARCHIVE.read_text(encoding="utf8"))
    except (OSError,ValueError):
        pass
    return data


def prior(events,first,prices):
    """Only logged decisions, with direction from the structured setup, never inferred from prose."""
    out=[]
    for e in events:
        if e["at"]>=first or e["action"] not in ("WAIT","SKIP","LONG","SHORT"):
            continue
        setup=e.get("setup") or {}
        ts=(e.get("snapshot") or {}).get("asof")
        row=dict(coin=e["coin"],at=e["at"],action=e["action"],reason=e["reason"])
        if ts and setup.get("side") in (1,-1):
            end=int(datetime.fromisoformat(ts).timestamp())
            if end%live.STEP or not 0<=e["at"]-end<live.STEP:
                raise ValueError("signal timestamp mismatch")
            close=prices[e["coin"]]
            row.update(setup=setup,price=close[end])
            for h in live.HOURS:
                row[f"r{h}"]=round(setup["side"]*(close[end+3600*h]/close[end]-1)*100,6)
        out.append(row)
    return out


def archive_prior():
    from scripts.demo_gate import DEMO
    with closing(sqlite3.connect(live.DB.as_uri()+"?mode=ro",uri=True)) as db:
        first=db.execute("SELECT min(at) FROM scans").fetchone()[0]
    events=json.loads(DEMO.read_text(encoding="utf8"))["events"]
    prices={}
    for coin in {e["coin"] for e in events if e["at"]<first and e.get("setup")}:
        res=live.requests.get("https://www.okx.com/api/v5/market/candles",
                              params=dict(instId=coin+"-USDT-SWAP",bar="15m",limit=300),timeout=10)
        res.raise_for_status()
        prices[coin]={int(x[0])//1000+live.STEP:float(x[4]) for x in res.json()["data"]
                      if x[8]=="1" and 0<float(x[4])<math.inf}
    rows=prior(events,first,prices)
    if rows:
        live.write(ARCHIVE,rows)
    print("previous decisions",len(rows),"with known direction",sum("setup" in r for r in rows))


if __name__=="__main__":
    archive_prior()
