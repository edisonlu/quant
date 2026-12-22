"""Platform V2 routers: market regimes, 5-state lifecycle, diagnostics, and AI bypass audit."""

from __future__ import annotations

import asyncio
import logging
from web import shadow_review as shadow
from web.ai_replay import Replay
from pathlib import Path
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from pydantic import BaseModel

from fills_db import FillsDB
from pods_store import load_pods_config
from pods_store import read_all_pod_ledgers
from strategies.registry import list_registered_strategies
from users_store import UserRecord
from web import platform_hub as hub
from web import state as st

router = APIRouter()


class LifecycleUpdatePayload(BaseModel):
    status: Literal["draft", "sim", "candidate", "paused", "retired"]
    note: str = ""


class BypassAuditPayload(BaseModel):
    pod_id: str


def _lifecycle_store() -> hub.LifecycleStore:
    return hub.LifecycleStore(st.ROOT_DIR / "state" / "quant.db")


class ShadowSettings(BaseModel):
    enabled: bool


def _scan_owner():
    owner = next((u for u in st.users_db.list_users()
                  if u.is_legacy_owner and u.is_active and u.role == "admin"), None)
    if owner:
        ws = st.tenant_ws(owner)
        db = FillsDB(ws.fills_db_path)
        cfg = load_pods_config(ws.pods_path, create_if_missing=False)
        shadow.scan(db, owner.id, {p.pod_id: p for p in cfg.pods})


async def shadow_loop():
    while True:
        try:
            await asyncio.to_thread(_scan_owner)
        except Exception as exc:
            logging.getLogger(__name__).warning("Shadow scan failed (%s)", type(exc).__name__)
        await asyncio.sleep(20)


def _read_doc(rel_path: str) -> str:
    p = st.ROOT_DIR / rel_path
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


@router.get("/api/platform/regimes")
async def api_platform_regimes(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    coins = sorted({"BTC", "ETH", "SOL", *[c for p in cfg.pods for c in p.coins]})
    regimes = await asyncio.to_thread(hub.compute_market_regimes, coins)
    return {"regimes": regimes}


@router.get("/api/strategies/lifecycle")
def api_strategies_lifecycle(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    proc_map = (st.get_proc_mgr(ws).status().get("pods") or {})
    ledger = read_all_pod_ledgers(ws.state_dir)
    stored_map = _lifecycle_store().list_map(user.id)
    fills_db = FillsDB(ws.fills_db_path)
    pod_name_map = {
        p.pod_id: {"name": p.name, "strategy_id": p.strategy_id, "coin": "/".join(p.coins)}
        for p in cfg.pods
    }
    diag = hub.build_diagnostics(fills_db, pod_name_map, st.OUTPUT_DIR)
    strat_perf = {x["key"]: x for x in diag["live"]["by_strategy"]}
    offline = diag.get("offline") or {}

    frozen = hub.frozen_config(st.OUTPUT_DIR) if user.is_legacy_owner else ([], {})
    all_strats = list_registered_strategies(user_id=user.id, db_path=st.strategies_db.db_path)
    items: list[dict[str, Any]] = []
    for s in all_strats:
        sid = str(s.get("strategy_id") or "")
        matching_pods = [p for p in cfg.pods if p.strategy_id == sid]
        running_cnt = sum(1 for p in matching_pods if (proc_map.get(p.pod_id) or {}).get("running"))
        enabled_cnt = sum(1 for p in matching_pods if p.enabled)
        rec = stored_map.get(sid) or {}
        eff_status = hub.LifecycleStore.derive_status(rec.get("status"), running_cnt, enabled_cnt)
        perf = strat_perf.get(sid) or {}

        # Sum ledger equity delta across matching pods
        init_sum = 0.0
        realized_sum = 0.0
        fees_sum = 0.0
        for p in matching_pods:
            init_sum += float(p.initial_capital_usdt)
            for c in p.coins:
                ls = ledger.get(f"{p.pod_id}::{c}-USDT-SWAP.OKX") or {}
                realized_sum += float(ls.get("realized_pnl_usdt") or 0.0)
                fees_sum += float(ls.get("total_fees_usdt") or 0.0)

        items.append(
            {
                "strategy_id": sid,
                "name": s.get("name") or sid,
                "description": s.get("description") or "",
                "source": "custom" if sid.startswith("cust_") else "builtin",
                "default_timeframe": s.get("default_timeframe") or "4H",
                "status": eff_status,
                "status_label": hub.LIFECYCLE_LABELS[eff_status],
                "note": rec.get("note") or "",
                "updated_at": rec.get("updated_at") or "",
                "pod_count": len(matching_pods),
                "enabled_pods": enabled_cnt,
                "running_pods": running_cnt,
                "allocated_usdt": round(init_sum, 2),
                "closed_trades": int(perf.get("closes") or 0),
                "win_rate_pct": perf.get("win_rate_pct"),
                "net_pnl_usdt": round(float(perf.get("net") if perf else (realized_sum - fees_sum)), 2),
                "fees_usdt": round(float(perf.get("fees") if perf else fees_sum), 4),
                "profit_factor": perf.get("profit_factor"),
                "offline_diag": hub.match_offline_for_strategy(s, matching_pods, offline, frozen),
                "pods": [
                    {
                        "pod_id": p.pod_id,
                        "name": p.name,
                        "coins": p.coins,
                        "timeframe": p.timeframe,
                        "running": bool((proc_map.get(p.pod_id) or {}).get("running")),
                        "enabled": p.enabled,
                        "capital_usdt": p.initial_capital_usdt,
                    }
                    for p in matching_pods
                ],
            }
        )

    counts = {k: sum(1 for it in items if it["status"] == k) for k in hub.LIFECYCLE_ORDER}
    return {
        "counts": counts,
        "labels": hub.LIFECYCLE_LABELS,
        "order": list(hub.LIFECYCLE_ORDER),
        "strategies": items,
    }


@router.put("/api/strategies/lifecycle/{strategy_id}")
def api_update_strategy_lifecycle(
    strategy_id: str,
    payload: LifecycleUpdatePayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    try:
        saved = _lifecycle_store().upsert(user.id, strategy_id, payload.status, payload.note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "lifecycle": saved}


@router.get("/api/research/diagnostics")
def api_research_diagnostics(
    scope: Literal["active", "all"] = "active",
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    proc_map = (st.get_proc_mgr(ws).status().get("pods") or {})
    pod_name_map = {
        p.pod_id: {"name": p.name, "strategy_id": p.strategy_id, "coin": "/".join(p.coins)}
        for p in cfg.pods
    }
    active_ids: set[str] | None = None
    if scope == "active":
        active_ids = {p.pod_id for p in cfg.pods if p.enabled or (proc_map.get(p.pod_id) or {}).get("running")}
    diag = hub.build_diagnostics(FillsDB(ws.fills_db_path), pod_name_map, st.OUTPUT_DIR, active_pod_ids=active_ids)
    names = {s["strategy_id"]: s["name"] for s in list_registered_strategies(
        user_id=user.id, db_path=st.strategies_db.db_path)}
    for bucket in diag["live"]["by_strategy"]:
        bucket["label"] = names.get(bucket["key"], bucket["label"])
    return {
        "scope": scope,
        **diag,
    }


@router.get("/api/ai/audit")
def api_ai_audit(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    return {**shadow.scorecard(FillsDB(ws.fills_db_path), user.id),
            "can_enable": user.is_legacy_owner and user.role == "admin"}


@router.put("/api/ai/audit/settings")
def set_shadow(payload: ShadowSettings, user: UserRecord = Depends(st.require_admin)):
    if not user.is_legacy_owner:
        raise HTTPException(403, "仅初始管理员可开启模型旁路")
    if payload.enabled:
        try:
            shadow.credentials()
        except Exception:
            raise HTTPException(400, "请先在系统设置中保存有效的 DeepSeek 密钥") from None
    shadow.toggle(FillsDB(st.tenant_ws(user).fills_db_path), user.id, payload.enabled)
    return {"enabled": payload.enabled}


@router.post("/api/ai/audit/evaluate")
async def api_ai_audit_evaluate(
    payload: BypassAuditPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    target = next((p for p in cfg.pods if p.pod_id == payload.pod_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"未找到仓位: {payload.pod_id}")
    ledger = read_all_pod_ledgers(ws.state_dir)
    coin = target.coins[0] if target.coins else "BTC"
    ls = ledger.get(f"{target.pod_id}::{coin}-USDT-SWAP.OKX") or {}
    v_qty = float(ls.get("virtual_qty") or 0.0)
    side = "LONG" if v_qty > 1e-12 else ("SHORT" if v_qty < -1e-12 else "FLAT")
    regimes = await asyncio.to_thread(hub.compute_market_regimes, [coin])
    regime = regimes[0] if regimes else {}

    pod_row = {
        "pod_id": target.pod_id,
        "strategy_id": target.strategy_id,
        "coin": coin,
        "timeframe": target.timeframe,
        "side": side,
    }
    verdict = hub.evaluate_bypass_deterministic(pod_row, regime)
    return {"ok": True, "preview": verdict, "side": side}


@router.post("/api/ai/diagnose")
async def api_ai_diagnose(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    pod_name_map = {p.pod_id: {"name": p.name, "strategy_id": p.strategy_id} for p in cfg.pods}
    diag = hub.build_diagnostics(FillsDB(ws.fills_db_path), pod_name_map, st.OUTPUT_DIR)
    coins = sorted({"BTC", "ETH", "SOL", *[c for p in cfg.pods for c in p.coins]})
    regimes = await asyncio.to_thread(hub.compute_market_regimes, coins)
    report = hub.generate_researcher_diagnosis(diag, regimes)
    return {"ok": True, "report": report}

class ReplayBatch(BaseModel):
    limit: Literal[0, 1, 10, 100]
    size: Literal[100, 0]
    version: str


def _replay(user, size):
    if not user.is_legacy_owner:
        raise HTTPException(403, "仅主管理员可使用历史回放")
    try:
        return Replay(st.OUTPUT_DIR, st.tenant_ws(user).state_dir / "ai_replay.db", user.id, size)
    except FileNotFoundError:
        raise HTTPException(503, "尚未生成历史回放数据，请先运行 scripts.build_ai_replay") from None
    except (ValueError, KeyError, TypeError):
        raise HTTPException(503, "历史回放数据或模型配置有误") from None


@router.get("/api/ai/replay")
def replay_report(scope: Literal["sample", "all"] = "sample", user: UserRecord = Depends(st.require_admin)):
    return _replay(user, 100 if scope == "sample" else 0).report()


@router.post("/api/ai/replay/start")
def replay_start(payload: ReplayBatch, user: UserRecord = Depends(st.require_admin)):
    replay = _replay(user, payload.size)
    try:
        replay.start(payload.version, payload.limit or len(replay.rows))
    except (ValueError, OSError, KeyError, TypeError) as exc:
        detail = str(exc) if str(exc) in ("已有后台任务运行中", "已经全部完成", "数据或模型已改变，请刷新") else "请核对 DeepSeek 密钥和模型配置"
        raise HTTPException(409, detail) from None
    return replay.job()


@router.get("/api/ai/replay/job")
def replay_job(user: UserRecord = Depends(st.require_admin)):
    return _replay(user, 100).job()


@router.post("/api/ai/replay/pause")
def replay_pause(user: UserRecord = Depends(st.require_admin)):
    replay = _replay(user, 100)
    replay.pause()
    return replay.job()
