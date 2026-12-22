"""Print the owner-only audit extract. Run from project root on the source host."""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import time


def read(path):
    return json.loads(Path(path).read_text(encoding="utf8"))


def extract():
    fields = ("pod_id","strategy_id","coins","timeframe","leverage","initial_capital_usdt",
              "margin_mode","params","daily_loss_limit_pct")
    pods = [{k:p[k] for k in fields} for p in read("pods.json")["pods"] if p["enabled"]]
    with closing(sqlite3.connect("file:state/quant.db?mode=ro",uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        defs = {}
        for p in pods:
            sid = p["strategy_id"]
            row = db.execute("""SELECT engine_type,definition_json,updated_at FROM custom_strategies
                                WHERE user_id=1 AND strategy_id=?""",(sid,)).fetchone()
            if row:
                defs[sid] = dict(row)
        fills = [dict(r) for r in db.execute("""SELECT ts_ns,pod_id,coin,side,action,qty,price,
                 notional_usdt,fee_usdt,realized_pnl_usdt,pos_before,pos_after
                 FROM pod_fills ORDER BY ts_ns,id""")]
    b = read("output/ai_active/okx.json")
    ai = {k:[v.get("cash"),v.get("fees"),v.get("funding"),bool(v.get("pos"))]
          for k,v in b["coins"].items()}
    with closing(sqlite3.connect("file:output/ai_active/signals.sqlite3?mode=ro",uri=True)) as db:
        scans = db.execute("""SELECT coin,at,decision,side,r1,r4,r12 FROM scans
                              WHERE kind IS NOT NULL ORDER BY at,coin""").fetchall()
    records = []
    for pod in pods:
        pid = int(pod["pod_id"].split("_")[1])
        path = Path("logs")/("pod_"+pod["pod_id"]+"_console.log")
        if not path.resolve().is_relative_to(Path("logs").resolve()):
            raise ValueError("invalid log path")
        with path.open(encoding="utf8",errors="ignore") as stream:
            feed = "demo"
            for line in stream:
                line = re.sub(r'\x1b\[[0-9;]*m','',line.strip())
                marker = re.search(r'bar_source=(public|demo) execution=demo',line)
                if marker:
                    feed = marker[1]
                m = re.search(r'BarClose close=([.\d]+).*pos=([^ |]+).*?eq=[.\d-]+ \| ([^|]+)',line)
                if m:
                    records.append([pid,line[:19],float(m[1]),m[2],m[3].strip()[:35],feed])
    return dict(bars=records,end=int(time.time()),pods=pods,defs=defs,fills=fills,
                d5=read("output/momentum/d5_paper.json"),ai=ai,scans=scans)


if __name__=="__main__":
    print(json.dumps(extract(),allow_nan=False))
