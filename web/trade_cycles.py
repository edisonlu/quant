"""Read-only reconstruction of tenant fills. Preserve cash flows even for incomplete trips."""
from datetime import datetime, timezone
import math

ENGINES = {
    "PerpATRTrend": "perp_atr_trend", "PerpCandleFlip": "perp_candle_flip",
    "PerpTrendGrid": "perp_trend_grid", "PerpTSMOM": "perp_tsmom",
    "PerpMacdEma": "perp_macd_ema",
}


def stamp(row):
    if row.get("ts_ns"):
        return int(row["ts_ns"])
    t = datetime.fromisoformat(row["ts_utc"])
    return int((t if t.tzinfo else t.replace(tzinfo=timezone.utc)).timestamp() * 1e9)


def strategy(row, meta):
    sid = row["strategy_id"]
    configured = meta.get("strategy_id")
    if sid == "PerpRuleTPSL":
        return configured if (configured or "").startswith("cust_") else "legacy:" + row["pod_id"]
    return ENGINES.get(sid, sid or configured or row["pod_id"])


def reconstruct(rows, pods):
    """Return timestamp-ordered cash flows and completed trades keyed by opening fill."""
    positions, completed, flows = {}, {}, []
    for r in sorted(rows, key=lambda x: (stamp(x), x["id"])):
        pid, coin, act = r["pod_id"], r["coin"].upper(), r["action"]
        key = pid, coin
        fee = float(r["fee_usdt"] or 0)
        gross = float(r["realized_pnl_usdt"] or 0)
        if act == "ADJUSTMENT":
            positions.pop(key, None)
            continue
        if act == "FUNDING":
            owners = [k for k in positions if k[1] == coin and
                      (pid in ("", "__okx_funding__") or k[0] == pid)]
            amount = r["net_pnl_usdt"] if r["net_pnl_usdt"] is not None else gross
            if len(owners) == 1:
                key = owners[0]
                pos = positions[key]
                pos["net"] += amount
                flows.append((key[0], coin, pos["sid"], 0, 0, amount, True))
            else:
                flows.append((None, coin, None, 0, 0, amount, True))
                for owner in owners:
                    positions[owner]["valid"] = False
            continue

        before, after = r["pos_before"], r["pos_after"]
        flip = act.startswith("FLIP_TO_")
        opening = act.startswith("OPEN_")
        closing = act.startswith("CLOSE_") or act == "MANUAL_CLOSE" or flip
        sid = strategy(r, pods.get(pid, {}))
        pos = positions.get(key)
        if opening:
            pos = None
            positions.pop(key, None)
        if pos:
            sid = pos["sid"]
            if (before or after) and pos["qty"] and not math.isclose(before, pos["qty"], abs_tol=1e-9):
                pos["valid"] = False
        flows.append((pid, coin, sid, gross, fee, gross - fee, False))
        # A reversal pays one commission on both sides, split by executed quantity.
        next_fee = fee * abs(after) / (abs(before) + abs(after)) if flip and after else 0
        if pos:
            pos["net"] += gross - fee + next_fee
            pos["qty"] = after
            if act.startswith("REDUCE_") or closing:
                if r["realized_pnl_usdt"] is None:
                    pos["valid"] = False
                if act.endswith(("_LONG", "_SHORT")) and not flip and not act.endswith(pos["side"]):
                    pos["valid"] = False
            if closing:
                positions.pop(key)
                if pos["valid"] and (flip or not after):
                    completed[pos["entry"]["id"]] = dict(pos, exit=r)
        if opening or flip or (not pos and not closing):
            side = act.split("_")[-1]
            positions[key] = dict(entry=r, sid=sid, side=side, qty=after,
                                  valid=(opening and not before or flip and before * after < 0)
                                  and side in ("LONG", "SHORT"),
                                  net=-next_fee if flip else gross - fee)
    return flows, completed
