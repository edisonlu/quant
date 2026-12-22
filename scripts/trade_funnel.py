"""Passive V2 diagnostics. One observation per closed bar, fills linked to the approval."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import logging
import sqlite3
import time

from scripts import signal_review as review

SCHEMA = """
CREATE TABLE IF NOT EXISTS funnel (
 coin TEXT, at INTEGER, status TEXT, decision TEXT, PRIMARY KEY(coin,at)
);
CREATE INDEX IF NOT EXISTS funnel_time ON funnel(at);
CREATE TABLE IF NOT EXISTS execution_marks (
 coin TEXT, origin INTEGER, action TEXT, ref TEXT, delta REAL, fee REAL,
 PRIMARY KEY(coin,origin,action,ref)
);
"""
BILLS = ("开多","开空","平仓成交","资金费")
ACTIONS = BILLS + ("已平仓","委托","拒单","撤单")
PASS = ("标准仓","轻仓")


def sample(end, trace, row, blocked, events):
    status = row["status"]
    decision = None
    if trace.get("approval"):
        _, setup, _ = trace["approval"]
        decision = "轻仓" if setup.get("tier")=="trial" else "标准仓"
    elif not trace["busy"] and row.get("asked")==end:
        decision = {"WAIT":"等待","SKIP":"放弃"}.get(status,"审核异常")
    origin = trace["origin"] or (end if decision in PASS else None)
    marks = []
    for e in events:
        action = e["action"]
        if action in ACTIONS and e.get("signal_ts"):
            ref = e["reason"] if action in BILLS else ""
            marks.append((e["signal_ts"],action,ref,e.get("delta",0),e.get("fee",0)))
    if origin:
        if blocked:
            marks.append((origin,"受阻",blocked,0,0))
        if "报价未到" in status:
            marks.append((origin,"未到价","",0,0))
        if not row.get("plan") and not row.get("tx") and not marks:
            marks.append((origin,"终止",status,0,0))
    # An active order/plan is not a fresh entry scan.
    scan = None if trace["busy"] else (end, blocked or status, decision)
    return scan, marks


def record(db, coin, scan, marks):
    if scan:
        db.execute("""INSERT INTO funnel VALUES (?,?,?,?)
            ON CONFLICT(coin,at) DO UPDATE SET status=excluded.status,decision=excluded.decision
            WHERE funnel.decision IS NULL""",(coin,*scan))
    db.executemany("INSERT OR IGNORE INTO execution_marks VALUES (?,?,?,?,?,?)",
                   [(coin,*m) for m in marks])


class Recorder:
    def __init__(self):
        self.worker = ThreadPoolExecutor(1,thread_name_prefix="funnel")
        self.last = {}

    def resume(self,book,end):
        # Only recover unambiguous flat, unreviewed scans for this exact close.
        for coin,row in book["coins"].items():
            if (row.get("last")==end and not row.get("tx") and not row.get("plan")
                    and row.get("asked")!=end and row.get("status") in
                    ("观察 · 未出现入场形态","成交额或买卖价差未达标")):
                self.worker.submit(self._save,coin,(end,row["status"],None),[])

    def capture(self,coin,end,trace,row,blocked,events,before):
        try:
            changes = []
            for event in events:
                if event is before:
                    break
                changes.append(event)
            data = sample(end,trace,row,blocked,changes)
            if data != (None,[]) and self.last.get(coin)!=data:
                self.worker.submit(self._save,coin,*data)
                self.last[coin] = data
        except Exception:
            logging.exception("Funnel sample failed for %s",coin)

    @staticmethod
    def _save(coin,scan,marks):
        for attempt in range(3):
            try:
                with closing(sqlite3.connect(review.DB,timeout=10)) as db:
                    db.executescript(SCHEMA)
                    with db:
                        record(db,coin,scan,marks)
                return
            except sqlite3.Error:
                if attempt==2:
                    logging.exception("Funnel write failed for %s",coin)
                else:
                    time.sleep(1)


def reason(status):
    if "未出现入场形态" in status:
        return "趋势或量价未确认"
    if "普通策略" in status or "已有" in status:
        return "同币持仓或委托互斥"
    if "分两批" in status:
        return "最小张数不足以分批"
    if "共享仓位" in status:
        return "共享仓位或预算不足"
    if "持仓量数据" in status or "查询失败" in status:
        return "数据缺失或查询失败"
    return status


def report(db,now,days,coin=""):
    since = now-days*86400
    args = (since,now,coin,coin)
    marks = defaultdict(list)
    for m in db.execute("""SELECT * FROM execution_marks
            WHERE origin>? AND origin<=? AND (?='' OR coin=?)""",args):
        marks[m["coin"],m["origin"]].append(m)
    rows = db.execute("""SELECT f.*,s.at AS observed,s.kind,s.side,s.r1,s.r4,s.r12
        FROM funnel f LEFT JOIN scans s ON s.coin=f.coin AND s.at=f.at
        WHERE f.at>? AND f.at<=? AND (?='' OR f.coin=?) ORDER BY f.at DESC,f.coin""",args)
    counts, shapes, decisions, blocks = Counter(),Counter(),Counter(),Counter()
    groups = defaultdict(list)
    recent = []
    net = fees = funding = 0.
    first = None
    for r in rows:
        first = r["at"]
        counts["scans"] += 1
        if not r["observed"]:
            counts["missing"] += 1
        if r["kind"]:
            shapes[r["kind"]] += 1
            counts["shapes"] += 1
        d = r["decision"]
        status = reason(r["status"])
        if d:
            decisions[d] += 1
            counts["reviews"] += 1
        elif status=="趋势或量价未确认" and not r["kind"]:
            status = "无形态" if r["observed"] else "形态记录待同步"
        if not d:
            blocks[status] += 1
        outcome = d or status
        if d in PASS:
            counts["approved"] += 1
            entries = marks[r["coin"],r["at"]]
            actions = {m["action"] for m in entries}
            stops = sorted({reason(m["ref"]) for m in entries if m["action"]=="受阻"})
            blocks.update(stops)
            if "未到价" in actions:
                blocks["报价未到入场区间"] += 1
            if "委托" in actions:
                counts["orders"] += 1
            for m in entries:
                fees += m["fee"]
                if m["action"]=="资金费":
                    funding += m["delta"]
                if m["action"]=="已平仓":
                    counts["closed"] += 1
                    net += m["delta"]
            if actions.intersection(("开多","开空","已平仓")):
                counts["fills"] += 1
                continue
            if "拒单" in actions or "撤单" in actions:
                outcome = "拒单" if "拒单" in actions else "撤单"
                blocks[outcome] += 1
            elif "终止" in actions:
                outcome = reason(next(m["ref"] for m in entries if m["action"]=="终止"))
                if outcome not in stops:
                    blocks[outcome] += 1
            else:
                counts["pending"] += 1
                continue
        if r["kind"]:
            groups[outcome].append(r)
            if len(recent)<60:
                recent.append(dict(coin=r["coin"],at=r["at"],side=r["side"],kind=r["kind"],
                                   reason=outcome,r1=r["r1"],r4=r["r4"],r12=r["r12"]))
    return dict(first=first,counts=counts,shapes=shapes,decisions=decisions,
                blocks=blocks.most_common(),net=round(net,5),fees=round(fees,5),
                funding=round(funding,5),groups={k:review.stats(v) for k,v in groups.items()},
                recent=recent)


def snapshot(days,coin):
    with closing(sqlite3.connect(review.DB.as_uri()+"?mode=ro",uri=True,timeout=1)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('scans','funnel','execution_marks')").fetchone()[0]!=3:
            return {}
        return report(db,int(time.time()),days,coin)
