"""Prospective shadow reviews. No order submission or position-management imports."""
from contextlib import closing
import json
import logging
import time

from scripts import review_models, review_store
from web import platform_hub as hub
from web.trade_cycles import reconstruct, stamp, strategy

LOG = logging.getLogger(__name__)
DAY_LIMIT = 12
PROMPT = ("只审核普通永续模拟交易的入场质量。依据方向、入场价及开仓前已收盘的4小时行情，"
          "判断做多或做空的趋势、波动风险与不确定性。不得假设未来行情。只输出JSON，"
          "decision为ACCEPT或SKIP，reason和risk分别为简短中文依据和风险。")


def credentials():
    spec, key = review_store.resolve(review_store.read(), "deepseek")
    if not key:
        raise ValueError("missing key")
    return spec, key


def init(db):
    db.init_db()
    with closing(db._connect()) as c, c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS shadow_options(
            uid INTEGER PRIMARY KEY, enabled_since REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS shadow_entries(
            uid INTEGER, entry_id INTEGER, created REAL NOT NULL, timeframe TEXT,
            sid TEXT, snapshot TEXT, rule TEXT, decision TEXT, reason TEXT, risk TEXT,
            model TEXT, finished REAL, state TEXT NOT NULL,
            PRIMARY KEY(uid,entry_id));
        """)


def toggle(db, uid, enabled):
    init(db)
    with closing(db._connect()) as c, c:
        c.execute("INSERT OR REPLACE INTO shadow_options VALUES (?,?)",
                  (uid, time.time() if enabled else 0))


def claim(db, uid, since, entry, pod):
    # Serialize deduplication and the per-account UTC budget across web workers.
    now = time.time()
    ts = stamp(entry) / 1e9
    if not max(since, now - 180) <= ts <= now:
        return False
    with closing(db._connect()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM shadow_options WHERE uid=? AND enabled_since=? AND enabled_since>0",
                         (uid, since)).fetchone():
            return False
        count = c.execute("SELECT count(*) FROM shadow_entries WHERE uid=? AND created>=? AND state!='limit'",
                          (uid, now // 86400 * 86400)).fetchone()[0]
        state = "pending" if count < DAY_LIMIT else "limit"
        cur = c.execute("""INSERT OR IGNORE INTO shadow_entries(uid,entry_id,created,timeframe,sid,state)
                           VALUES(?,?,?,?,?,?)""",
                        (uid, entry["id"], now, pod.timeframe,
                         strategy(entry, {"strategy_id": pod.strategy_id}), state))
        return bool(cur.rowcount) and state == "pending"


def review(db, uid, entry, pod):
    result, rule, data = {}, {}, {}
    state = "market_error"
    try:
        coin = entry["coin"].upper()
        side = entry["action"].split("_")[-1]
        cutoff = stamp(entry) // 1_000_000
        interval = 14_400_000
        candles = [r for r in hub._fetch_closed_4h_candles(coin) if r["ts_ms"] + interval <= cutoff]
        if len(candles) < 50 or cutoff - candles[-1]["ts_ms"] >= 2 * interval:
            raise ValueError("missing closed bars")
        regime = hub.classify_regime_from_candles(coin, candles)
        data = dict(coin=coin, side=side, timeframe=pod.timeframe, price=entry["price"],
                    regime=regime, bars_4h=candles[-8:])
        rule = hub.evaluate_bypass_deterministic(data, regime)
        state = "model_error"
        spec, key = credentials()
        result = review_models.structured(data, key, "deepseek", spec, review_models.FIELDS,
                                          PROMPT, "shadow_entry", 450)
        state = "ready"
    except Exception as exc:
        LOG.warning("Shadow review unavailable (%s, %s)", state, type(exc).__name__)
    with closing(db._connect()) as c, c:
        c.execute("""UPDATE shadow_entries SET snapshot=?,rule=?,decision=?,reason=?,risk=?,
                     model=?,finished=?,state=? WHERE uid=? AND entry_id=?""",
                  (json.dumps(data), rule.get("decision"),
                   {"ACCEPT":"APPROVE","SKIP":"REJECT"}.get(result.get("decision")),
                   result.get("reason"), result.get("risk"), result.get("model"),
                   time.time(), state, uid, entry["id"]))


def scan(db, uid, pods):
    init(db)
    with closing(db._connect()) as c:
        opt = c.execute("SELECT enabled_since FROM shadow_options WHERE uid=?", (uid,)).fetchone()
        if not opt or not opt[0]:
            return
        rows = c.execute("""SELECT f.* FROM pod_fills f WHERE f.action IN
            ('OPEN_LONG','OPEN_SHORT','FLIP_TO_LONG','FLIP_TO_SHORT')
            AND f.ts_ns>=? AND NOT EXISTS(
                SELECT 1 FROM shadow_entries s WHERE s.uid=? AND s.entry_id=f.id)
            ORDER BY f.ts_ns""", (int(max(opt[0], time.time()-180)*1e9), uid)).fetchall()
    for r in rows:
        entry = dict(r)
        pod = pods.get(entry["pod_id"])
        if pod and entry["coin"] in pod.coins and claim(db, uid, opt[0], entry, pod):
            review(db, uid, entry, pod)


def stats(pnls):
    return dict(trades=len(pnls), net_pnl_usdt=round(sum(pnls), 4),
                win_rate_pct=round(100 * sum(p > 0 for p in pnls)/len(pnls), 1) if pnls else None)


def scorecard(db, uid):
    init(db)
    with closing(db._connect()) as c:
        opt = c.execute("SELECT enabled_since FROM shadow_options WHERE uid=?", (uid,)).fetchone()
        audits = c.execute("SELECT * FROM shadow_entries WHERE uid=? ORDER BY created DESC", (uid,)).fetchall()
        fills = [dict(r) for r in c.execute("SELECT * FROM pod_fills")] if audits else []
    # Rebuild on read so late OKX funding bills are reflected in all three arms.
    _, trips = reconstruct(fills, {})
    entries = {f["id"]: f for f in fills}
    records, raw, rules, ai = [], [], [], []
    breakdown = {}
    for a in audits:
        entry = entries.get(a["entry_id"])
        if not entry:
            continue
        trip = trips.get(a["entry_id"])
        state = a["state"]
        if state == "pending" and time.time() - a["created"] > 120:
            state = "timeout"
        if state == "ready":
            state = "open"
            if trip:
                state = "late" if stamp(trip["exit"]) <= a["finished"] * 1e9 else "settled"
        if state == "settled":
            regime = json.loads(a["snapshot"])["regime"]["label"]
            group = (a["sid"], entry["coin"], a["timeframe"], regime, a["model"] or "DeepSeek")
            segment = breakdown.setdefault(group, dict(n=0, raw=0., rule=0., ai=0.))
            segment["n"] += 1
            segment["raw"] += trip["net"]
            if a["rule"] == "APPROVE":
                segment["rule"] += trip["net"]
            if a["decision"] == "APPROVE":
                segment["ai"] += trip["net"]
            raw.append(trip["net"])
            if a["rule"] == "APPROVE":
                rules.append(trip["net"])
            if a["decision"] == "APPROVE":
                ai.append(trip["net"])
        records.append(dict(coin=entry["coin"], timeframe=a["timeframe"], strategy_id=a["sid"],
                            signal_side=entry["action"].split("_")[-1], created_at=entry["ts_utc"],
                            status=state, rule=a["rule"], ai_decision=a["decision"],
                            ai_reason=a["reason"] or "", ai_risk=a["risk"] or "", model_label=a["model"],
                            realized_pnl_usdt=trip["net"] if state == "settled" else None))
    return dict(enabled=bool(opt and opt[0]), records=records[:80],
                summary=dict(segments=[dict(label=" · ".join(k), **v) for k, v in breakdown.items()],
                             total_records=len(records), settled_records=len(raw), raw=stats(raw),
                             rule=stats(rules), filtered=stats(ai), daily_limit=DAY_LIMIT))
