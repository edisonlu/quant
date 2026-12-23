"""Read-only AI trader overview fields. Never returns the internal tx object."""
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
SLOT = 400.0
BUDGET = 1200.0


def beijing_day_start(now):
    local = datetime.fromtimestamp(now, BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(local.timestamp())


def _num(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def public_trade(tx, row):
    if not isinstance(tx, dict):
        return None
    body = tx.get("body") or {}
    ct = _num(tx.get("ct"))
    contracts = _num(body.get("sz"))
    initial_qty = None if ct is None or contracts is None else abs(contracts * ct)
    opened = tx.get("open_fill_ms") or tx.get("start")
    opened_at = None if opened is None else int(opened) // 1000
    return dict(
        opened_at=opened_at,
        tier=tx.get("tier") or "standard",
        balance=_num(tx.get("balance")),
        side=tx.get("side"),
        entry=_num(tx.get("entry") or row.get("pos", {}) and row["pos"].get("entry")),
        initial_qty=initial_qty,
        signal_ts=tx.get("signal_ts"),
        immediate=bool(tx.get("immediate")),
        stop=_num(tx.get("stop")),
        t1=_num(tx.get("t1")),
        t2=_num(tx.get("t2")),
    )


def entry_note(events, coin, signal_ts, opened_at=None):
    best = None
    for event in events or []:
        if event.get("coin") != coin or event.get("action") not in ("LONG", "SHORT"):
            continue
        stamp = event.get("signal_ts") or event.get("at")
        if signal_ts and stamp and abs(int(stamp) - int(signal_ts)) > 900:
            if not opened_at or abs(int(event.get("at") or 0) - int(opened_at)) > 900:
                continue
        if best is None or abs(int(event.get("at") or 0) - int(opened_at or signal_ts or 0)) < abs(int(best.get("at") or 0) - int(opened_at or signal_ts or 0)):
            best = event
    if best:
        return dict(at=best.get("at"), reason=best.get("reason") or "", risk=best.get("risk") or "")
    return None


def floating_pnl(row):
    pos = row.get("pos") or {}
    price = _num(row.get("price"))
    entry, qty, side = _num(pos.get("entry")), _num(pos.get("qty")), pos.get("side")
    if None in (price, entry, qty) or side not in (1, -1):
        return None
    return side * qty * (price - entry)


def trade_pnl(row, trade):
    floating = floating_pnl(row) if row.get("pos") else 0.0
    realized = None
    if trade and trade.get("balance") is not None and row.get("cash") is not None:
        realized = float(row["cash"]) - float(trade["balance"])
    combined = None if realized is None or floating is None else realized + floating
    notional = None
    if trade and trade.get("entry") and trade.get("initial_qty"):
        notional = trade["entry"] * trade["initial_qty"]
    elif row.get("pos") and row["pos"].get("entry") and row["pos"].get("qty"):
        notional = float(row["pos"]["entry"]) * float(row["pos"]["qty"])
    pct = None if combined is None or not notional else combined / notional * 100
    return dict(floating=floating, realized=realized, combined=combined, pct=pct, notional=notional)


def coin_pnl(row):
    cash = _num(row.get("cash"))
    if cash is None:
        return None
    floating = floating_pnl(row) if row.get("pos") else 0.0
    if floating is None:
        return None
    return cash - SLOT + floating


def overview(book, now=None):
    now = int(now or book.get("heartbeat") or 0)
    day_start = beijing_day_start(now) if now else 0
    coins = book.get("coins") or {}
    events = book.get("events") or []
    realized_today = 0.0
    closed_today = 0
    for event in events:
        if event.get("action") == "已平仓" and event.get("delta") is not None and (event.get("at") or 0) >= day_start:
            realized_today += float(event["delta"])
            closed_today += 1
    floating = 0.0
    cumulative = 0.0
    positions = 0
    pending = 0
    for row in coins.values():
        pnl = coin_pnl(row)
        if pnl is not None:
            cumulative += pnl
        if row.get("pos"):
            positions += 1
            value = floating_pnl(row)
            if value is not None:
                floating += value
        elif row.get("plan"):
            pending += 1
    oldest = min((event.get("at") or now) for event in events) if events else None
    return dict(
        budget=BUDGET,
        equity=BUDGET + cumulative,
        cumulative=cumulative,
        realized_today=realized_today,
        closed_today=closed_today,
        floating=floating,
        positions=positions,
        slots=int(book.get("slots") or 3),
        pending=pending,
        day_start=day_start,
        day_tz="Asia/Shanghai",
        events_kept=len(events),
        events_cap=500,
        history_from=oldest,
        history_partial=len(events) >= 500,
    )


def enrich_book(book, now=None):
    events = book.get("events") or []
    for coin, row in (book.get("coins") or {}).items():
        tx = row.pop("tx", None)
        row["reserved"] = bool(tx)
        trade = public_trade(tx, row)
        if trade:
            note = entry_note(events, coin, trade.get("signal_ts"), trade.get("opened_at"))
            if note:
                trade["entry_reason"] = note.get("reason")
                trade["entry_risk"] = note.get("risk")
                trade["entry_reason_at"] = note.get("at")
            row["trade"] = trade
            row["trade_pnl"] = trade_pnl(row, trade)
        else:
            row.pop("trade", None)
            row.pop("trade_pnl", None)
        row["coin_pnl"] = coin_pnl(row)
        if row.get("pos"):
            row["price_kind"] = "mark"
        elif row.get("quote"):
            row["price_kind"] = "quote"
        elif row.get("price") is not None:
            row["price_kind"] = "last"
        else:
            row["price_kind"] = None
    book["overview"] = overview(book, now)
    return book
