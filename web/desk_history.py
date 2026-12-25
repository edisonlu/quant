"""Archive signed OKX cash flows independently of the rotating activity feed."""
import asyncio
from contextlib import closing
import json
import logging
import math
import sqlite3

from web.active_overview import SLOT


def archive(path, book, read=True):
    records = []
    for e in book.get("events", []):
        prefix = "OKX 账单 "
        reason = e.get("reason") or ""
        if e["action"] not in ("开多", "开空", "平仓成交", "资金费") or not reason.startswith(prefix):
            continue
        bill = reason[len(prefix):].strip()
        if bill:
            records.append((bill, int(e["at"]), e["coin"], e["action"], float(e["delta"]),
                            e.get("signal_ts"), e.get("fee"), e.get("fill"), e.get("contracts")))
    path.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS bills(
            id TEXT PRIMARY KEY, at INTEGER, coin TEXT, action TEXT, delta REAL,
            signal INTEGER, fee REAL, price TEXT, contracts TEXT)""")
        db.executemany("INSERT OR IGNORE INTO bills VALUES (?,?,?,?,?,?,?,?,?)", records)
        if not read:
            return
        points = []
        net = 0.
        for at, delta in db.execute("SELECT at, SUM(delta) FROM bills GROUP BY at ORDER BY at"):
            net += delta
            points.append(dict(at=at, pnl=round(net, 6)))
        expected = sum(float(r["cash"]) - SLOT for r in book["coins"].values())
        if not math.isclose(net, expected, abs_tol=1e-5):
            return None
        return points


async def history_loop(root):
    from scripts.demo_gate import DEMO

    def sync():
        if DEMO.exists():
            archive(root / "state/ai_history.sqlite3", json.loads(DEMO.read_text(encoding="utf8")), False)

    while True:
        try:
            await asyncio.to_thread(sync)
        except Exception:
            logging.exception("AI history sync failed")
        await asyncio.sleep(20)
