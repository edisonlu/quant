"""Read-only reconciliation for one tenant's USDT swap positions."""
from collections import defaultdict
from types import SimpleNamespace
from web import active_overview
from decimal import Decimal, InvalidOperation

from pods_store import PodPortfolioConfig


def _quantity(value) -> Decimal:
    try:
        qty = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("持仓数量无效") from exc
    if not qty.is_finite():
        raise ValueError("持仓数量无效")
    return qty


def _display(qty: Decimal) -> str:
    return format(qty.normalize(), "f") if qty else "0"


def ai_snapshot(book, fingerprint, now):
    """Only bind confirmed demo contracts to the current owner's exchange key."""
    if not fingerprint or not book["coins"] or not -30 <= now-int(book["heartbeat"]) <= 180:
        raise ValueError("AI 账本未同步")
    from scripts.demo_v4 import view
    positions = {}
    for coin, row in book["coins"].items():
        t, pos = row.get("tx"), row.get("pos")
        if not t and not pos:
            continue
        inst = coin + "-USDT-SWAP"
        if not t or t.get("key") != fingerprint or t["body"]["instId"] != inst:
            raise ValueError("AI 账户或合约不匹配")
        side = t["side"]
        if (side not in (1,-1) or t["body"]["side"] != ("buy" if side==1 else "sell")
                or t["body"]["tdMode"] != "isolated" or t["body"]["posSide"] != "net"):
            raise ValueError("AI 仓位模式异常")
        note = active_overview.entry_note(book.get("events",[]),coin,t.get("signal_ts"),None) or {}
        status = str(row.get("status",""))
        qty = Decimal(0)
        issue = None
        if not pos:
            issue = "AI 订单或平仓待确认"
        else:
            ct = _quantity(t["ct"])
            if ct<=0 or pos["side"]!=side or _quantity(pos["qty"])<=0:
                raise ValueError("AI 方向或面值无效")
            qty = _quantity(pos["qty"])/ct
            seen = sum((_quantity(n) for n in t["seen"].values()),Decimal(0))
            if abs(qty-seen)>Decimal("1e-9") or seen>_quantity(t["body"]["sz"]):
                issue = "AI 成交与持仓待核对"
            if any(k in status for k in ("警告","待核对","未确认","待对账","锁定","失败","待确认")):
                issue = status
        positions[inst] = dict(qty=qty*side, issue=issue, status=status,
            costs=active_overview.trade_costs(book.get("events", []), coin, t.get("signal_ts"), len(book.get("events", [])) >= 500),
            stop=(pos or {}).get("stop"), t1=(pos or {}).get("t1"), t2=(pos or {}).get("t2"),
            stage=t.get("stage",int(bool((pos or {}).get("partial")))),
            guard=view(t), signal=t.get("signal_ts"), initial_stop=t.get("original_stop"),
            opened=t.get("open_fill_ms"),high=t.get("mark_high"),low=t.get("mark_low"),budget=t.get("risk"),
            version="V4" if t.get("guard") else "V3" if t.get("v3") else "V2", reason=note.get("reason"),risk=note.get("risk"))
    stats=active_overview.overview(book,now)
    incomplete=stats["history_partial"] and (stats["history_from"] or now)>=stats["day_start"]
    return positions,dict(cumulative=stats["cumulative"],today=None if incomplete else stats["realized_today"])


def compare_positions(cfg: PodPortfolioConfig, ledger: dict, response: dict, ai=None) -> list[dict]:
    """Compare by instrument, retaining separate pod owners and margin modes."""
    if not isinstance(response, dict) or response.get("code") != "0" or not isinstance(response.get("data"), list):
        raise ValueError("OKX 持仓查询失败")

    configured = {}
    instruments = set()
    local = defaultdict(list)
    remote = defaultdict(list)
    for pod in cfg.pods:
        for coin in pod.coins:
            inst = f"{coin}-USDT-SWAP"
            configured[pod.pod_id, inst] = pod
            if pod.enabled:
                instruments.add(inst)

    for row in ledger.values():
        inst = row["instrument_id"].removesuffix(".OKX")
        qty = _quantity(row["virtual_qty"])
        lock = row.get("reconciliation")
        pending = (row.get("rule_state") or {}).get("pending")
        if not (qty or lock or pending):
            continue
        instruments.add(inst)
        pid = row["pod_id"]
        pod = configured.get((pid, inst))
        local[inst].append((pid, pod, qty, lock, pending))

    ai_owner = SimpleNamespace(enabled=True,margin_mode="isolated")
    for inst, item in (ai or {}).items():
        instruments.add(inst)
        local[inst].append(("AI 交易员",ai_owner,item["qty"],None,None))
    for row in response["data"]:
        if not isinstance(row, dict) or not isinstance(row.get("instId"), str) or not row["instId"]:
            raise ValueError("OKX 持仓缺少合约标识")
        inst = row["instId"]
        if not inst.endswith("-USDT-SWAP"):
            continue
        qty = _quantity(row.get("pos"))
        if not qty:
            continue
        instruments.add(inst)
        remote[inst].append((qty, row.get("mgnMode"), row.get("posSide")))

    rows = []
    for inst in sorted(instruments):
        owners, positions = local[inst], remote[inst]
        item=(ai or {}).get(inst)
        issues = [item["issue"]] if item and item.get("issue") else []
        active = [(pid, pod, qty) for pid, pod, qty, _, _ in owners if qty]
        if len(active) > 1:
            issues.append("多个本地仓位持有同一合约")
        for pid, pod, qty, lock, pending in owners:
            if pod is None:
                issues.append(f"{pid} 缺少对应配置")
            elif not pod.enabled and qty:
                issues.append(f"{pid} 已停用但仍有持仓")
            if lock:
                issues.append(f"{pid} 平仓待对账 · {lock}")
            if pending:
                issues.append(f"{pid} 止盈订单待确认")
        if len(positions) > 1:
            issues.append("交易所有多条持仓")
        if any(side != "net" for _, _, side in positions):
            issues.append("交易所非单向净仓或方向未知")
        if any(mode not in ("cross", "isolated") for _, mode, _ in positions):
            issues.append("保证金模式未知")

        # Never silently net multiple owners or hedge-mode rows into a flat position.
        if len(active) <= 1 and len(positions) <= 1 and all(side == "net" for _, _, side in positions):
            here = active[0][2] if active else Decimal(0)
            there = positions[0][0] if positions else Decimal(0)
            if not here and there:
                issues.append("仅交易所有仓")
            elif here and not there:
                issues.append("仅本地有仓")
            elif here and there:
                if here * there < 0:
                    issues.append("方向相反")
                elif abs(here - there) > Decimal("1e-9"):
                    issues.append("张数不一致")
                pod = active[0][1]
                if pod and pod.margin_mode != positions[0][1]:
                    issues.append("保证金模式不一致")
        rows.append(dict(
            instrument=inst, issues=issues,
            local=[dict(pod_id=pid, qty=_display(qty), mode=pod.margin_mode if pod else None,
                        source="ai" if pod is ai_owner else "regular")
                   for pid, pod, qty, _, _ in owners],
            okx=[dict(qty=_display(qty), mode=mode, side=side) for qty, mode, side in positions],
        ))
    return sorted(rows, key=lambda row: not row["issues"])
