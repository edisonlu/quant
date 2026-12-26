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


def performance(fills_path, pod_ids, ai_path=None):
    """Realized flows by posting date, round-trip results on the final fill only."""
    from fills_db import _parse_utc_dt
    from decimal import Decimal

    rows = []
    opened = {}
    if pod_ids and fills_path.exists():
        with closing(sqlite3.connect(fills_path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            marks = ",".join("?" for _ in pod_ids)
            for ts, pid, coin, action, before, after, gross, fee, net in db.execute(
                f"""SELECT ts_utc,pod_id,coin,action,pos_before,pos_after,realized_pnl_usdt,
                          fee_usdt,net_pnl_usdt FROM pod_fills WHERE pod_id IN ({marks})
                    ORDER BY ts_utc,id""", tuple(pod_ids)):
                other = action in ("FUNDING", "ADJUSTMENT")
                delta = net if other and net is not None else (gross or 0)-(fee or 0)
                item = dict(at=int(_parse_utc_dt(ts).timestamp()), pod=pid, coin=coin,
                            action=action, delta=delta)
                rows.append(item)
                key = pid,coin
                if not other and abs(before)<1e-10 and abs(after)>1e-10:
                    opened[key] = 0.
                if key in opened:
                    opened[key] += delta
                    if not other and abs(after)<1e-10:
                        item["closed"] = round(opened.pop(key), 8)
                    elif not other and before*after<0:
                        opened.pop(key)
    if ai_path:
        rounds = {}
        with closing(sqlite3.connect(ai_path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
            for at,coin,action,delta,signal,contracts in db.execute(
                    "SELECT at,coin,action,delta,signal,contracts FROM bills ORDER BY at,id"):
                item = dict(at=at,coin=coin,pod="@ai",action=action,delta=delta)
                rows.append(item)
                if signal is None:
                    continue
                group = rounds.setdefault((coin,signal), [Decimal(0),0.,None,False])
                group[1] += delta
                if action in ("开多","开空"):
                    group[0] += Decimal(contracts)
                    group[3] = True
                if action == "平仓成交":
                    group[0] -= Decimal(contracts)
                    group[2] = item
        for qty, net, last, entered in rounds.values():
            if entered and qty==0 and last:
                last["closed"] = round(net,8)
    return sorted(rows,key=lambda r:r["at"])
