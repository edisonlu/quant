"""Read-only AI trader overview fields. Never returns the internal tx object."""
from datetime import datetime, timedelta, timezone

BJ = timezone(timedelta(hours=8))
SLOT = 400.0
BUDGET = 1200.0
CALLS_LIMIT = 36
ACTIVITY_LIMIT = 60
QUOTE_STALE_SEC = 900
WARN_WORDS = ("警告", "待核对", "失败", "异常")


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
        opened_at=opened_at, version="V4" if tx.get("guard") else "V3" if tx.get("v3") else "V2",
        leverage=tx.get("leverage"),stage=tx.get("stage"),risk=tx.get("risk"),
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
        linked = event.get("signal_ts") or (event.get("plan") or {}).get("signal_ts")
        if linked and signal_ts:
            if int(linked)==int(signal_ts):
                best = event
                break
            continue
        stamp = event.get("at")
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


def _key(event):
    """(coin, signal_ts) round-trip key, or None when the event carries no signal."""
    coin, signal_ts = event.get("coin"), event.get("signal_ts")
    if coin is None or signal_ts is None:
        return None
    try:
        return coin, int(signal_ts)
    except (TypeError, ValueError):
        return None


def _money(value):
    return "—" if value is None else f"{value:+.2f} U"


def trade_costs(events, coin, signal_ts, partial_window=False):
    """Fees and settled funding for one round trip, not the coin's lifetime totals."""
    if signal_ts is None:
        return None
    key = (coin, int(signal_ts))
    fees, funding, legs, seen = 0.0, 0.0, 0, False
    for event in events or []:
        if _key(event) != key:
            continue
        action = event.get("action")
        if action in ("开多", "开空", "平仓成交", "资金费"):
            seen = True
            fee = _num(event.get("fee"))
            if fee is not None:
                fees += fee
            if action == "平仓成交":
                legs += 1
        if action == "资金费":
            delta = _num(event.get("delta"))
            if delta is not None:
                funding += delta
    if not seen:
        return None
    return dict(fees=round(fees, 6), funding=round(funding, 6), total=round(fees + funding, 6),
                legs=legs, window_partial=bool(partial_window))


def price_view(row, now):
    """Where the displayed price came from, and how old it is."""
    status = str(row.get("status") or "")
    quote_at = _num(row.get("quote_at"))
    quote_age = None if not quote_at or not now else max(0, int(now - quote_at))
    if row.get("pos"):
        if any(word in status for word in ("OKX", "警告", "对账", "确认")):
            return dict(source="mark", label="交易所标记价", at=None, note="交易所标记价 · 每次对账刷新")
        return dict(source="last", label="扫描收盘价", at=row.get("last"),
                    note="扫描收盘价 · 持仓盈亏按标记价计算")
    if row.get("plan") and quote_at:
        stale = quote_age is not None and quote_age > QUOTE_STALE_SEC
        return dict(source="quote", label="盘口价", at=int(quote_at),
                    note="盘口价已超过 15 分钟未刷新" if stale else "盘口价 · 计划期内每 30 秒复查")
    if row.get("price") is not None and (row.get("last") or 0) > (quote_at or 0) and row.get("snapshot"):
        return dict(source="scan", label="扫描收盘价", at=row.get("last"), note="15 分钟扫描收盘价")
    if quote_at:
        return dict(source="quote", label="旧盘口价", at=int(quote_at),
                    note="旧盘口价 · 原计划已结束，仅供参考")
    if row.get("price") is not None:
        return dict(source="scan", label="扫描收盘价", at=row.get("last"),
                    note="15 分钟扫描收盘价")
    if (row.get("snapshot") or {}).get("asof"):
        return dict(source="scan", label="扫描收盘价", at=row.get("last"),
                    note="形态数据时间 · 尚无最新行情")
    return dict(source=None, label="暂无价格", at=None, note="等待首份行情")


def status_alert(status):
    """Synthesize the alert chip/timeline entry for an abnormal coin status."""
    if not any(word in (status or "") for word in WARN_WORDS):
        return None
    if "警告" in status:
        return dict(kind="alert", label="保护单告警", tone="loss",
                    detail="交易所保护单状态与本地记录不一致，请在币种详情核对")
    if "订单待核对" in status:
        return dict(kind="alert", label="对账异常", tone="loss",
                    detail="委托状态待人工核对，该币种已停止新入场")
    if "查询失败" in status:
        return dict(kind="alert", label="行情或账户异常", tone="loss",
                    detail="本轮查询失败，该币种已停止新入场")
    return dict(kind="alert", label="待核对", tone="warn", detail="状态需要人工确认")


ACTIVITY_LABELS = {
    "LONG": ("approve", "profit", "AI 批准做多"),
    "SHORT": ("approve", "loss", "AI 批准做空"),
    "WAIT": ("wait", "info", "AI 等待复测"),
    "SKIP": ("skip", "warn", "AI 放弃信号"),
    "跳过": ("skip", "warn", "复审未通过"),
    "委托": ("order", "info", "提交委托"),
    "开多": ("fill", "info", "开多成交"),
    "开空": ("fill", "info", "开空成交"),
    "平仓成交": ("close", "info", "平仓成交"),
    "撤单": ("cancel", "warn", "撤单"),
    "拒单": ("reject", "loss", "下单被拒"),
    "已平仓": ("closed", "info", "平仓结算"),
    "资金费": ("funding", "muted", "资金费结算"),
    "撤销": ("expire", "warn", "计划撤销"),
}
EXPIRED_WORDS = ("过期", "到期")


def _cancel_label(reason):
    text = str(reason or "")
    if "币种不可用" in text or "账户未启用" in text:
        return "币种不可用"
    if any(word in text for word in EXPIRED_WORDS):
        return "计划过期"
    if "暂停" in text or "配置" in text:
        return "计划撤销"
    return "信号失效"


def activity_entry(event, *, partial=False):
    action = event.get("action")
    meta = ACTIVITY_LABELS.get(action)
    if meta is None:
        return None
    kind, tone, label = meta
    setup = event.get("setup") or {}
    tier = event.get("tier") or setup.get("tier")
    size = "轻仓" if tier == "trial" else "标准仓" if tier else None
    setup_label = KINDS.get(setup.get("kind"), setup.get("kind"))
    side = 1 if action in ("LONG", "开多") else -1 if action in ("SHORT", "开空") else None
    title, detail, value, value_label = "", "", None, None
    if kind == "approve":
        title = event.get("reason") or "AI 批准入场"
        bits = [bit for bit in (setup_label, size) if bit]
        if event.get("risk"):
            bits.append("风险 · " + str(event["risk"]))
        detail = " · ".join(bits)
    elif kind == "wait":
        title = event.get("reason") or "AI 要求等待复测"
        detail = " · ".join(bit for bit in ("等待关键位复测", size) if bit)
    elif kind == "skip":
        title = event.get("reason") or "AI 放弃该信号"
        detail = " · ".join(bit for bit in (setup_label, size) if bit) or "该信号不再跟踪"
    elif kind == "order":
        title = "已提交模拟委托"
        detail = " · ".join(bit for bit in (
            setup_label, size,
            None if event.get("px") is None else "委托价 " + str(event.get("px")),
            None if event.get("ask") is None else "盘口 " + str(event.get("ask"))) if bit)
        value = _num(event.get("px"))
        value_label = "委托价"
    elif kind == "fill":
        title = "开仓成交" + (" · " + setup_label if setup_label else "")
        detail = " · ".join(bit for bit in (size, "开仓成交价") if bit)
        value = _num(event.get("fill") or event.get("px"))
        value_label = "成交价"
    elif kind == "close":
        title = "减仓成交" if partial else "平仓成交"
        value = _num(event.get("fill"))
        value_label = "成交价"
        bits = [None if event.get("contracts") is None else "数量 " + str(event.get("contracts")),
                "含手续费"]
        detail = " · ".join(bit for bit in bits if bit)
    elif kind == "closed":
        title = "平仓结算 · 本轮到账"
        detail = "含手续费与已结资金费"
        value = _num(event.get("delta"))
        value_label = "净盈亏"
    elif kind == "cancel":
        title = "撤单 · " + str(event.get("cancel_source") or "未全额成交")
        detail = " · ".join(bit for bit in (
            event.get("cancel_reason"),
            None if event.get("cancel_ms") is None else str(int(event["cancel_ms"])) + " ms") if bit)
    elif kind == "reject":
        title = "下单被交易所拒绝"
        detail = str(event.get("reason") or "")
        value_label = None
    elif kind == "funding":
        title = "资金费结算"
        detail = "持仓期资金费，计入本笔净盈亏"
        value = _num(event.get("delta"))
        value_label = "结算"
    elif kind == "expire":
        label = _cancel_label(event.get("reason"))
        title = label
        detail = str(event.get("reason") or "")
    if value is not None and kind in ("closed", "funding"):
        tone = "profit" if value > 0 else "loss" if value < 0 else tone
    return dict(at=event.get("at"), coin=event.get("coin"), kind=kind, label=label, tone=tone,
                title=title, detail=detail, value=value, value_label=value_label, side=side,
                tier="trial" if tier == "trial" else ("standard" if tier else None),
                signal_ts=event.get("signal_ts"), setup=setup_label)


def _open_keys(coins):
    keys = set()
    for coin, row in (coins or {}).items():
        trade = row.get("trade") or {}
        if trade.get("signal_ts") is not None and (row.get("pos") or row.get("reserved")):
            keys.add((coin, int(trade["signal_ts"])))
    return keys


def activity_feed(book, coins, now, history_partial=False):
    """Meaningful AI events only: decisions, fills, exits, fees, alerts. Never each scan."""
    events = book.get("events") or []
    open_keys = _open_keys(coins)
    close_legs = {}
    for event in events:
        if event.get("action") == "平仓成交":
            close_legs.setdefault(_key(event), []).append(event.get("at") or 0)
    last_leg = {key: max(stamps) for key, stamps in close_legs.items() if key}
    entries = []
    for event in events:
        key = _key(event)
        partial = False
        if event.get("action") == "平仓成交" and key in close_legs:
            partial = key in open_keys or len(close_legs[key]) > 1 and (event.get("at") or 0) != last_leg.get(key)
        entry = activity_entry(event, partial=partial)
        if entry:
            entries.append(entry)
    for coin, row in (coins or {}).items():
        alert = status_alert(row.get("status"))
        if alert:
            hold = None
            if row.get("pos"):
                hold = "持" + ("多" if row["pos"].get("side") == 1 else "空")
            elif row.get("plan"):
                hold = "待入场"
            entries.append(dict(at=int(now or 0), coin=coin, kind="alert", label=alert["label"],
                                tone=alert["tone"], title=str(row.get("status") or ""),
                                detail=alert["detail"], value=None, value_label=None,
                                side=None, tier=None, signal_ts=None, setup=hold))
    def stamp(entry):
        at = entry.get("at")
        return int(at) if isinstance(at, (int, float)) else 0
    entries.sort(key=stamp, reverse=True)
    return dict(entries=entries[:ACTIVITY_LIMIT], total=len(entries),
                generated=int(now or 0), history_partial=bool(history_partial))


def distinct_entries(events):
    """One opening order may have multiple OKX fills."""
    return {_key(e) for e in events if e.get("action") in ("开多", "开空") and _key(e)}


def today_stats(events, coins, day_start, now):
    """Today's activity and realized split, so partial exits and cross-day trades are explicit."""
    approved = waits = skips = orders = fills = closes = partials = 0
    cancels = rejects = expiries = funding_n = 0
    fees = 0.0
    today = [e for e in events if day_start <= (e.get("at") or 0) <= now]
    fills = len(distinct_entries(today))
    for event in today:
        action = event.get("action")
        if action in ("LONG", "SHORT"):
            approved += 1
        elif action == "WAIT":
            waits += 1
        elif action in ("SKIP", "跳过"):
            skips += 1
        elif action == "委托":
            orders += 1
        elif action == "平仓成交":
            partials += 1
        elif action == "已平仓":
            closes += 1
        elif action == "撤单":
            cancels += 1
        elif action == "拒单":
            rejects += 1
        elif action == "撤销":
            expiries += 1
        elif action == "资金费":
            funding_n += 1
        fee = _num(event.get("fee"))
        if fee is not None and action in ("开多", "开空", "平仓成交"):
            fees += fee
    utc_day = (int(now or 0)) // 86400 if now else 0
    calls = 0
    for row in (coins or {}).values():
        if row.get("day") == utc_day:
            calls += int(row.get("calls") or 0)
    return dict(approved=approved, wait=waits, skip=skips, orders=orders, fills=fills,
                closes=closes, partials=partials, cancels=cancels, rejects=rejects,
                expiries=expiries, funding_n=funding_n, fees=round(fees, 6), calls=calls,
                calls_limit=CALLS_LIMIT, calls_day="UTC")


def overview(book, now=None):
    now = int(now or book.get("heartbeat") or 0)
    day_start = beijing_day_start(now) if now else 0
    coins = book.get("coins") or {}
    events = book.get("events") or []
    # Only cash flows are daily P&L. The settlement event repeats the whole trade.
    parts = dict(closed=0.0, opening=0.0, funding=0.0)
    counts = dict(closed=0, exits=0, funding=0)
    fees_today = 0.0
    bills = {_key(e) for e in events if e.get("action")=="平仓成交" and _key(e)}
    for event in events:
        if not day_start <= (event.get("at") or 0) <= now:
            continue
        action = event.get("action")
        delta = _num(event.get("delta")) or 0.0
        if action == "已平仓":
            counts["closed"] += 1
            # Legacy settlements can lack individual bills.
            if _key(event) not in bills and len(events)<500 and not event.get("close_fill_ms"):
                parts["closed"] += delta
        elif action == "平仓成交":
            parts["closed"] += delta
            counts["exits"] += 1
        elif action in ("开多","开空"):
            parts["opening"] += delta
        elif action == "资金费":
            parts["funding"] += delta
            counts["funding"] += 1
        if action in ("开多","开空","平仓成交"):
            fees_today += _num(event.get("fee")) or 0.0
    realized_today = sum(parts.values())
    closed_today = counts["closed"]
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
    history_partial = len(events) >= 500
    return dict(
        dynamic=book.get("policy")=="V3",
        budget=(book.get("funds") or {}).get("budget") if book.get("policy")=="V3" else BUDGET,
        equity=(book.get("funds") or {}).get("budget") if book.get("policy")=="V3" else BUDGET + cumulative,
        cumulative=cumulative,
        realized_today=realized_today,
        closed_today=closed_today,
        realized_today_parts=dict(parts, **{"n_" + key: value for key, value in counts.items()}),
        realized_today_note="按北京时间当天的开仓费用、平仓净额和资金费统计，含部分平仓。",
        fees_today=round(fees_today, 6),
        floating=floating,
        positions=positions,
        slots=int(book.get("slots") or 3),
        pending=pending,
        day_start=day_start,
        day_tz="Asia/Shanghai",
        events_kept=len(events),
        events_cap=500,
        history_from=oldest,
        history_partial=history_partial,
    )


def enrich_book(book, now=None):
    now = int(now or book.get("heartbeat") or 0)
    events = book.get("events") or []
    history_partial = len(events) >= 500
    coins = book.get("coins") or {}
    for coin, row in coins.items():
        tx = row.pop("tx", None)
        row["reserved"] = bool(tx)
        trade = public_trade(tx, row)
        if trade:
            note = entry_note(events, coin, trade.get("signal_ts"), trade.get("opened_at"))
            if note:
                trade["entry_reason"] = note.get("reason")
                trade["entry_risk"] = note.get("risk")
                trade["entry_reason_at"] = note.get("at")
            cost = trade_costs(events, coin, trade.get("signal_ts"), partial_window=history_partial)
            if cost:
                trade["cost"] = cost
            initial, remain = trade.get("initial_qty"), _num((row.get("pos") or {}).get("qty"))
            if initial and remain is not None:
                remaining_pct = min(1.0, max(0.0, remain / initial))
                trade["remaining_pct"] = remaining_pct * 100
                trade["reduced_pct"] = (1 - remaining_pct) * 100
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
        row["price_view"] = price_view(row, now)
        row["alert"] = status_alert(row.get("status"))
    book["overview"] = overview(book, now)
    book["overview"]["occupied"] = sum(bool(r.get("reserved") or r.get("pos")) for r in coins.values())
    book["activity"] = activity_feed(book, coins, now, history_partial)
    book["today"] = today_stats(events, coins, book["overview"]["day_start"], now)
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
    return _key(event) or _key(dict(event, signal_ts=(event.get("plan") or {}).get("signal_ts")))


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
        nearby = [e for e in decisions if not _trade_key(e) and e.get("coin")==coin and abs(int(e.get("at") or 0)-int(opened or signal_ts))<=900]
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
        size = sum(_num(e.get("contracts")) or 0 for e in opens)
        if size and all(_num(e.get("fill")) for e in opens):
            entry = sum(float(e["fill"]) * float(e["contracts"]) for e in opens) / size
        elif opens and opens[0].get("fill"):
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
    opens = distinct_entries(events)
    paired = opens & {_key(e) for e in orders}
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
        fill_rate=None if not orders else len(paired) / len(orders) * 100,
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
