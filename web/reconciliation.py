"""Read-only reconciliation for one tenant's USDT swap positions."""
from collections import defaultdict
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


def compare_positions(cfg: PodPortfolioConfig, ledger: dict, response: dict) -> list[dict]:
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
        issues = []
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
            local=[dict(pod_id=pid, qty=_display(qty), mode=pod.margin_mode if pod else None)
                   for pid, pod, qty, _, _ in owners],
            okx=[dict(qty=_display(qty), mode=mode, side=side) for qty, mode, side in positions],
        ))
    return sorted(rows, key=lambda row: not row["issues"])
