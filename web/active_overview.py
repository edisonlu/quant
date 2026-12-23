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
    book["trades"] = trade_records(book, now)
    book["execution"] = execution_stats(book)
    return book


KINDS = {
    "breakout": "放量突破",
    "pullback": "趋势回调",
    "sweep": "扫高低点反转",
    "retest": "关键位复测",
}


def _trade_key(event):
    if event.get("signal_ts") is None:
        return None
    return event.get("coin"), int(event["signal_ts"])


def trade_records(book, now=None):
    now = int(now or book.get("heartbeat") or 0)
    events = list(reversed(book.get("events") or []))
    grouped = {}
    decisions = [e for e in events if e.get("action") in ("LONG", "SHORT")]
    for event in events:
        key = _trade_key(event)
        if not key or event.get("action") not in (
            "LONG", "SHORT", "委托", "开多", "开空", "平仓成交", "资金费", "已平仓", "撤单", "拒单"
        ):
            continue
        grouped.setdefault(key, []).append(event)
    for (coin, signal_ts), items in grouped.items():
        if any(e.get("action") in ("LONG", "SHORT") for e in items):
            continue
        opened = next((e.get("at") for e in items if e.get("action") in ("开多", "开空", "委托")), signal_ts)
        nearby = [e for e in decisions if e.get("coin")==coin and abs(int(e.get("at") or 0)-int(opened or signal_ts))<=900]
        if nearby:
            items.insert(0, min(nearby, key=lambda e: abs(int(e.get("at") or 0)-int(opened or signal_ts))))
    live = {}
    for coin, row in (book.get("coins") or {}).items():
        trade = row.get("trade") or {}
        if trade.get("signal_ts") is not None and (row.get("pos") or row.get("reserved")):
            live[(coin, int(trade["signal_ts"]))] = row
    records = []
    for (coin, signal_ts), items in grouped.items():
        opens = [e for e in items if e.get("action") in ("开多", "开空")]
        closes = [e for e in items if e.get("action") == "平仓成交" and e.get("fill")]
        done = next((e for e in items if e.get("action") == "已平仓"), None)
        decision = next((e for e in items if e.get("action") in ("LONG", "SHORT")), None)
        order = next((e for e in items if e.get("action") == "委托"), None)
        if not opens and not done and (coin, signal_ts) not in live:
            continue
        row = live.get((coin, signal_ts)) or {}
        side = 1 if any(e.get("action") in ("LONG", "开多") for e in items) else -1
        if decision:
            side = 1 if decision.get("action") == "LONG" else -1
        opened_at = opens[0]["at"] if opens else (order or {}).get("at")
        closed_at = done.get("at") if done else None
        entry = None
        if opens and opens[0].get("fill"):
            entry = _num(opens[0].get("fill"))
        elif row.get("pos"):
            entry = _num(row["pos"].get("entry"))
        exit_px = None
        if closes:
            qty = sum(_num(e.get("contracts")) or 0 for e in closes)
            if qty:
                exit_px = sum((_num(e.get("fill")) or 0) * (_num(e.get("contracts")) or 0) for e in closes) / qty
        setup = (decision or {}).get("setup") or row.get("setup") or {}
        pnl = None
        if done and done.get("delta") is not None:
            pnl = float(done["delta"])
        elif row.get("trade_pnl"):
            pnl = row["trade_pnl"].get("combined")
        status = "持仓中" if (coin, signal_ts) in live and row.get("pos") else ("已平仓" if done else "未完成")
        records.append(dict(
            id=f"{coin}-{signal_ts}",
            coin=coin,
            signal_ts=signal_ts,
            side=side,
            tier=(order or {}).get("tier") or (row.get("trade") or {}).get("tier"),
            kind=setup.get("kind"),
            kind_label=KINDS.get(setup.get("kind"), setup.get("kind") or "—"),
            opened_at=opened_at,
            closed_at=closed_at,
            hold_sec=None if not opened_at else (closed_at or now) - opened_at,
            entry=entry,
            exit=None if status == "持仓中" else exit_px,
            exit_label="部分平仓" if status == "持仓中" and closes else (None if exit_px is None else exit_px),
            pnl=pnl,
            status=status,
            exit_reason="持仓中" if status == "持仓中" else "待核实",
            entry_reason=(decision or {}).get("reason") or (row.get("trade") or {}).get("entry_reason"),
            mfe_pct=None if not done else done.get("mfe_pct"),
            mae_pct=None if not done else done.get("mae_pct"),
            capture_pct=None if not done else done.get("capture_pct"),
            giveback_pct=None if not done else done.get("giveback_pct"),
            path_complete=None if not done else done.get("path_complete"),
            realized_pct=None if not done else done.get("realized_pct"),
            net_pct=None if not done else done.get("net_pct"),
            timeline=[dict(at=e.get("at"), action=e.get("action"), reason=e.get("reason"),
                           fill=e.get("fill"), contracts=e.get("contracts"), delta=e.get("delta"),
                           px=e.get("px"), bid=e.get("bid"), ask=e.get("ask"),
                           cancel_source=e.get("cancel_source"), cancel_reason=e.get("cancel_reason"),
                           cancel_ms=e.get("cancel_ms")) for e in items],
        ))
    records.sort(key=lambda r: r.get("opened_at") or 0, reverse=True)
    return records


def execution_stats(book):
    events = book.get("events") or []
    orders = [e for e in events if e.get("action") == "委托"]
    opens = [e for e in events if e.get("action") in ("开多", "开空")]
    cancels = [e for e in events if e.get("action") == "撤单"]
    rejects = [e for e in events if e.get("action") == "拒单"]
    closed = [e for e in events if e.get("action") == "已平仓" and e.get("delta") is not None]
    complete = [e for e in closed if e.get("path_complete") and e.get("mfe_pct") is not None]
    slippages = [e.get("slippage") for e in closed if e.get("slippage") is not None]
    cancel_ms = [e.get("cancel_ms") for e in cancels if e.get("cancel_ms") is not None]
    trades = book.get("trades") or trade_records(book)
    by_kind = {}
    for trade in trades:
        if trade.get("status") != "已平仓" or trade.get("pnl") is None:
            continue
        key = trade.get("kind") or "unknown"
        row = by_kind.setdefault(key, dict(kind=key, label=trade.get("kind_label") or "未标注", n=0, wins=0, net=0.0, win_sum=0.0, loss_sum=0.0, losses=0))
        row["n"] += 1
        row["net"] += trade["pnl"]
        if trade["pnl"] > 0:
            row["wins"] += 1
            row["win_sum"] += trade["pnl"]
        elif trade["pnl"] < 0:
            row["losses"] += 1
            row["loss_sum"] += trade["pnl"]
    kinds = []
    for row in by_kind.values():
        avg_win = None if not row["wins"] else row["win_sum"] / row["wins"]
        avg_loss = None if not row["losses"] else row["loss_sum"] / row["losses"]
        kinds.append(dict(
            kind=row["kind"], label=row["label"], n=row["n"],
            win_pct=None if not row["n"] else row["wins"] / row["n"] * 100,
            net=row["net"], avg_win=avg_win, avg_loss=avg_loss,
            payoff=None if not avg_win or not avg_loss else abs(avg_win / avg_loss),
        ))
    def avg(xs):
        return None if not xs else sum(xs) / len(xs)
    return dict(
        orders=len(orders),
        fills=len(opens),
        cancels=len(cancels),
        rejects=len(rejects),
        fill_rate=None if not orders else len(opens) / len(orders) * 100,
        cancel_rate=None if not orders else len(cancels) / len(orders) * 100,
        avg_cancel_ms=avg(cancel_ms),
        avg_slippage=avg(slippages),
        closed=len(closed),
        complete_paths=len(complete),
        path_summary=book.get("path_summary") or {},
        kinds=kinds,
        history_partial=len(events) >= 500,
        events_kept=len(events),
    )
