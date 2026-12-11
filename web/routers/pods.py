"""Multi-Pod configuration, lifecycle control, isolated backtest, and one-click close endpoints."""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime
from datetime import timezone
from decimal import Decimal
from decimal import ROUND_DOWN
import hashlib
import hmac
import json
import subprocess
import sys
import time
from typing import Any
from typing import Literal
import uuid

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import Field
import requests

from backtest_pods import run_all_pods_backtest
from config_store import resolve_proxy_url
from fills_db import FillsDB
from pods_store import PodConfig
from pods_store import PodPortfolioConfig
from pods_store import PodStateStore
from pods_store import load_pods_config
from pods_store import pod_state_file
from pods_store import save_pods_config
from users_store import TenantWorkspace
from users_store import UserRecord
from web import state as st

router = APIRouter()
_HTTP_SESSION = requests.Session()


def _sync_pod_ledger_capital(ws: TenantWorkspace, pod: PodConfig) -> None:
    """Sync pod configured capital to any persisted ledger files for its coins."""
    stores: list[PodStateStore] = [PodStateStore(pod_state_file(pod.pod_id, ws.state_dir))]
    if ws.is_legacy_owner:
        legacy_path = ws.state_dir / "pods_state.json"
        if legacy_path.exists():
            stores.append(PodStateStore(legacy_path))
    per_coin = float(pod.initial_capital_usdt) / max(1, len(pod.coins))
    for store in stores:
        for coin in pod.coins:
            store.sync_initial_capital(pod.pod_id, f"{coin}-USDT-SWAP.OKX", per_coin)


class PodItemPayload(BaseModel):
    pod_id: str
    name: str
    enabled: bool = True
    account: str = "default"
    initial_capital_usdt: float = Field(default=100.0, gt=0.0)
    margin_mode: Literal["isolated", "cross"] = "isolated"
    leverage: int = Field(default=3, ge=1, le=100)
    strategy_id: str = "perp_atr_trend"
    timeframe: Literal["5M", "15M", "1H", "4H", "1D"] = "4H"
    coins: list[str] = Field(default_factory=lambda: ["BTC"])
    daily_loss_limit_pct: float = Field(default=0.0, ge=0.0, le=0.5)
    params: dict[str, Any] = Field(default_factory=dict)


class PodsPortfolioPayload(BaseModel):
    version: int = 1
    region: Literal["global", "eea", "us"] = "global"
    close_on_stop: bool = False
    total_budget_usdt: float = Field(default=1000.0, gt=0.0)
    pods: list[PodItemPayload] = Field(default_factory=list)


class BudgetUpdatePayload(BaseModel):
    total_budget_usdt: float = Field(gt=0.0)


class PodsBacktestPayload(BaseModel):
    exchange: Literal["okx", "binance"] = "okx"


class ActivatePodPayload(BaseModel):
    start: bool = False


@router.get("/api/okx/instruments")
async def api_okx_instruments(
    refresh: bool = False,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    return await asyncio.to_thread(st.fetch_okx_account_capabilities, user.id, bool(refresh))


@router.get("/api/pods")
def api_get_pods(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.pods_snapshot(st.tenant_ws(user))


@router.post("/api/pods")
def api_save_pods(
    payload: PodsPortfolioPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    try:
        old_cfg = load_pods_config(ws.pods_path, create_if_missing=True)
        old_map = {p.pod_id: p for p in old_cfg.pods}
        new_pods = [PodConfig(**item.model_dump()).normalized() for item in payload.pods]
        for npod in new_pods:
            st.validate_user_strategy_id(user.id, npod.strategy_id)
        new_map = {p.pod_id: p for p in new_pods}

        proc_st = st.get_proc_mgr(ws).status()
        running_ids = {pid for pid, s in (proc_st.get("pods") or {}).items() if s.get("running")}
        for pid in running_ids:
            if pid not in new_map:
                raise HTTPException(status_code=400, detail=f"独立仓 {pid} 正在运行中，禁止删除，请先停止。")
            npod = new_map[pid]
            if not npod.enabled:
                raise HTTPException(status_code=400, detail=f"独立仓 {pid} 正在运行中，禁止取消启用，请先停止。")
            opd = old_map.get(pid)
            if opd is not None and st.trading_fields_changed(opd, npod) and st.pod_open_position_qty(ws, pid) > 1e-9:
                raise HTTPException(
                    status_code=409,
                    detail=f"独立仓 {pid} 当前仍有未平持仓，为保护移动止损与保证金已拦截交易参数修改；请平仓停止后再调参。",
                )

        cfg = PodPortfolioConfig(
            version=payload.version,
            region=payload.region,
            close_on_stop=payload.close_on_stop,
            total_budget_usdt=payload.total_budget_usdt,
            pods=new_pods,
        )
        save_pods_config(cfg, ws.pods_path)
        for npod in cfg.pods:
            _sync_pod_ledger_capital(ws, npod)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return st.pods_snapshot(ws)


@router.post("/api/pods/create")
def api_create_pod(
    payload: PodItemPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    try:
        cfg = load_pods_config(ws.pods_path, create_if_missing=True)
        new_pod = PodConfig(**payload.model_dump()).normalized()
        st.validate_user_strategy_id(user.id, new_pod.strategy_id)
        if new_pod.enabled:
            active_coins = {
                c for p in cfg.pods if p.enabled and p.account == new_pod.account for c in p.coins
            }
            dups = [c for c in new_pod.coins if c in active_coins]
            if dups:
                raise HTTPException(
                    status_code=400,
                    detail=f"币种 {', '.join(dups)} 已有当前激活方案，请以待命备选方案添加（或在卡片内点击「+ 方案」）。",
                )
        cfg.pods.append(new_pod)
        save_pods_config(cfg, ws.pods_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return st.pods_snapshot(ws)


@router.patch("/api/pods/budget")
def api_update_pods_budget(
    payload: BudgetUpdatePayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    try:
        cfg = load_pods_config(ws.pods_path, create_if_missing=True)
        cfg.total_budget_usdt = float(payload.total_budget_usdt)
        save_pods_config(cfg, ws.pods_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return st.pods_snapshot(ws)


@router.put("/api/pods/{pod_id}")
def api_update_single_pod(
    pod_id: str,
    payload: PodItemPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    mgr = st.get_proc_mgr(ws)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    idx = next((i for i, p in enumerate(cfg.pods) if p.pod_id == pod_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")

    old_pod = cfg.pods[idx]
    try:
        raw = payload.model_dump()
        raw["pod_id"] = pod_id
        new_pod = PodConfig(**raw).normalized()
        st.validate_user_strategy_id(user.id, new_pod.strategy_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if new_pod.enabled:
        other_active_coins = {
            c
            for i, p in enumerate(cfg.pods)
            if i != idx and p.enabled and p.account == new_pod.account
            for c in p.coins
        }
        dups = [c for c in new_pod.coins if c in other_active_coins]
        if dups:
            raise HTTPException(
                status_code=400,
                detail=f"币种 {', '.join(dups)} 已有当前激活方案，请点击卡片上的「设为当前」或「切换并启动」完成互斥切换。",
            )

    is_running = bool(mgr.pod_status(pod_id).get("running"))
    trading_changed = st.trading_fields_changed(old_pod, new_pod)

    pref_res: dict[str, Any] = {}
    if is_running:
        if not new_pod.enabled:
            raise HTTPException(status_code=400, detail="该仓位正在运行中，禁止取消启用，请先停止。")
        if trading_changed and st.pod_open_position_qty(ws, pod_id) > 1e-9:
            raise HTTPException(
                status_code=409,
                detail="该仓位当前仍有未平持仓，为保护移动止损与保证金已拦截交易参数修改；仅允许修改仓位名称，或平仓停止后再调参。",
            )
        if trading_changed:
            mgr._check_coin_conflict(cfg, new_pod)
            pref_res = mgr._preflight_okx_before_pod_start(new_pod)
            if pref_res.get("effective_leverage"):
                new_pod = st.clamp_pod_leverage(new_pod, int(pref_res["effective_leverage"]))

    cfg.pods[idx] = new_pod
    try:
        save_pods_config(cfg, ws.pods_path)
        _sync_pod_ledger_capital(ws, new_pod)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    restarted = False
    if is_running and trading_changed:
        if st.pod_open_position_qty(ws, pod_id) > 1e-9:
            cfg.pods[idx] = old_pod
            save_pods_config(cfg, ws.pods_path)
            raise HTTPException(
                status_code=409,
                detail="保存瞬间检测到该仓刚刚开仓，已自动回滚并拦截重启以保护持仓。",
            )
        mgr.stop_pod(pod_id)
        mgr.start_pod(pod_id)
        restarted = True

    snap = st.pods_snapshot(ws)
    snap["restarted"] = restarted
    if pref_res.get("notice"):
        snap["leverage_notice"] = pref_res["notice"]
    return snap


@router.delete("/api/pods/{pod_id}")
def api_delete_pod(
    pod_id: str,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    idx = next((i for i, p in enumerate(cfg.pods) if p.pod_id == pod_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")

    if st.get_proc_mgr(ws).pod_status(pod_id).get("running"):
        raise HTTPException(status_code=400, detail="该仓位正在运行中，请先停止后再删除。")
    if st.pod_open_position_qty(ws, pod_id) > 1e-9:
        raise HTTPException(status_code=400, detail="该仓位账本仍有未平持仓，请先平仓后再删除。")

    cfg.pods.pop(idx)
    try:
        save_pods_config(cfg, ws.pods_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return st.pods_snapshot(ws)


@router.post("/api/pods/backtest")
async def api_pods_backtest(
    payload: PodsBacktestPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    user_proxy = st.users_db.get_raw_credentials(user.id).get("proxy_url", "")

    def _run() -> dict[str, Any]:
        cfg = load_pods_config(ws.pods_path, create_if_missing=True)
        skipped_pods = [
            f"{p.pod_id} ({p.timeframe})"
            for p in cfg.enabled_pods()
            if p.timeframe.strip().upper() in ("5M", "5MIN", "15M", "15MIN")
        ]
        bt_coins = [
            c
            for p in cfg.enabled_pods()
            if p.timeframe.strip().upper() not in ("5M", "5MIN", "15M", "15MIN")
            for c in p.coins
        ]
        downloaded = st.ensure_backtest_data_locked(
            bt_coins,
            payload.exchange,
            ["2024", "2026"],
            proxy_url=user_proxy,
        )
        run_all_pods_backtest(
            ws.pods_path,
            exchange=payload.exchange,
            output_dir=ws.output_dir,
            db_path=st.strategies_db.db_path,
        )
        snap = st.pods_snapshot(ws)
        snap["skipped_pods"] = skipped_pods
        snap["downloaded_files"] = downloaded
        return snap

    try:
        return await asyncio.to_thread(_run)
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"自动下载历史行情失败: {exc}") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/pods/demo/check")
async def api_pods_demo_check(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    mgr = st.get_proc_mgr(ws)

    def _run_check() -> dict[str, Any]:
        env = mgr.build_child_env()
        proc = subprocess.run(
            [
                sys.executable,
                str(st.ROOT_DIR / "run_okx_demo.py"),
                "--check",
                "--pods-config",
                str(ws.pods_path),
            ],
            cwd=str(st.ROOT_DIR),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        output = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        return {"exit_code": proc.returncode, "output": st.ANSI_RE.sub("", output).strip()}

    return await asyncio.to_thread(_run_check)


@router.post("/api/pods/demo/start")
def api_pods_demo_start(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).start_all_enabled()


@router.post("/api/pods/start-all")
def api_pods_start_all(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).start_all_enabled()


@router.post("/api/pods/stop-all")
def api_pods_stop_all(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).stop_all()


@router.post("/api/pods/{pod_id}/start")
def api_pod_start(pod_id: str, user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).start_pod(pod_id)


@router.post("/api/pods/{pod_id}/activate")
def api_activate_pod_profile(
    pod_id: str,
    payload: ActivatePodPayload | None = None,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    """Atomically switch a coin's active profile (1 active per coin), optionally starting it."""
    ws = st.tenant_ws(user)
    mgr = st.get_proc_mgr(ws)
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    idx = next((i for i, p in enumerate(cfg.pods) if p.pod_id == pod_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail=f"未找到方案: {pod_id}")

    target = cfg.pods[idx]
    want_start = bool(payload.start) if payload else False
    target_coins = set(target.coins)
    peers = [
        p
        for p in cfg.pods
        if p.pod_id != target.pod_id and p.account == target.account and (set(p.coins) & target_coins)
    ]
    peer_ids = {p.pod_id for p in peers}

    for peer in peers:
        if st.pod_open_position_qty(ws, peer.pod_id) > 1e-9:
            raise HTTPException(
                status_code=409,
                detail=f"币种 {','.join(target.coins)} 的当前方案「{peer.name}」仍有未平持仓，为防单向持仓串账已拦截切换；请先平仓后再切换。",
            )

    other_enabled_sum = sum(
        p.initial_capital_usdt
        for p in cfg.pods
        if p.enabled and p.pod_id != target.pod_id and p.pod_id not in peer_ids
    )
    if other_enabled_sum + target.initial_capital_usdt > cfg.total_budget_usdt + 1e-6:
        raise HTTPException(
            status_code=400,
            detail=(
                f"切换至「{target.name}」后总分配资金 ({other_enabled_sum + target.initial_capital_usdt:.2f} U) "
                f"将超出总资金上限 ({cfg.total_budget_usdt:.2f} U)，请先调低资金或提高总上限。"
            ),
        )

    pref_res: dict[str, Any] = {}
    if want_start:
        pref_res = mgr._preflight_okx_before_pod_start(target)
        if pref_res.get("effective_leverage"):
            target = st.clamp_pod_leverage(target, int(pref_res["effective_leverage"]))

    stopped_peers: list[str] = []
    for peer in peers:
        if mgr.pod_status(peer.pod_id).get("running"):
            mgr.stop_pod(peer.pod_id)
            stopped_peers.append(peer.pod_id)

    for i, p in enumerate(cfg.pods):
        if p.pod_id in peer_ids:
            cfg.pods[i] = PodConfig(**{**p.__dict__, "enabled": False}).normalized()
        elif p.pod_id == target.pod_id:
            cfg.pods[i] = PodConfig(**{**target.__dict__, "enabled": True}).normalized()

    try:
        save_pods_config(cfg, ws.pods_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    started_now = False
    if want_start and not mgr.pod_status(target.pod_id).get("running"):
        start_res = mgr.start_pod(target.pod_id)
        started_now = True
        if not pref_res.get("notice") and start_res.get("leverage_notice"):
            pref_res["notice"] = start_res["leverage_notice"]

    snap = st.pods_snapshot(ws)
    snap["activated_pod_id"] = target.pod_id
    snap["started"] = started_now
    snap["stopped_peers"] = stopped_peers
    if pref_res.get("notice"):
        snap["leverage_notice"] = pref_res["notice"]
    return snap


@router.post("/api/pods/{pod_id}/stop")
def api_pod_stop(pod_id: str, user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return st.get_proc_mgr(st.tenant_ws(user)).stop_pod(pod_id)


def _okx_demo_signed_request(
    user_id: int,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute a signed OKX Demo REST request (always locked to simulated trading)."""
    return st.okx_demo_signed_request(user_id, method, path, body=body)


def _floor_qty_str(qty: float, lot_sz_str: str) -> tuple[Decimal, str]:
    """Floor contract qty down to OKX lotSz step and return (Decimal, plain string)."""
    step = Decimal(str(lot_sz_str or "0.01"))
    if step <= 0:
        step = Decimal("0.01")
    units = (Decimal(str(abs(qty))) / step).to_integral_value(rounding=ROUND_DOWN)
    floored = (units * step).quantize(step, rounding=ROUND_DOWN)
    text = format(floored.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".") or "0"
    return floored, text


def _close_pod_sync(ws: TenantWorkspace, pod_id: str) -> dict[str, Any]:
    """Stop one pod, cancel its safe orders, close only its virtual qty on OKX Demo, and settle ledger."""
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    pod = next((p for p in cfg.pods if p.pod_id == pod_id), None)
    if pod is None:
        raise HTTPException(status_code=404, detail=f"未找到独立仓: {pod_id}")

    mgr = st.get_proc_mgr(ws)
    was_running = bool(mgr.pod_status(pod_id).get("running"))
    if was_running:
        mgr.stop_pod(pod_id)

    warnings: list[str] = []
    canceled_orders = 0

    proc_pods = mgr.status().get("pods") or {}
    pod_insts = [f"{c.strip().upper()}-USDT-SWAP" for c in pod.coins if c.strip()]
    for inst_id in pod_insts:
        other_grid = any(
            p.pod_id != pod_id
            and st.is_grid_strategy_id(p.strategy_id)
            and bool((proc_pods.get(p.pod_id) or {}).get("running"))
            and inst_id in [f"{c.strip().upper()}-USDT-SWAP" for c in p.coins if c.strip()]
            for p in cfg.pods
        )
        if other_grid:
            warnings.append(f"同合约 {inst_id} 仍有其他网格仓运行中，已跳过撤单以避免误撤。")
            continue
        if st.is_grid_strategy_id(pod.strategy_id):
            pending_res = _okx_demo_signed_request(ws.user_id, "GET", f"/api/v5/trade/orders-pending?instId={inst_id}")
            for ord_item in pending_res.get("data") or []:
                ord_id = str(ord_item.get("ordId") or "")
                if not ord_id:
                    continue
                c_res = _okx_demo_signed_request(
                    ws.user_id,
                    "POST",
                    "/api/v5/trade/cancel-order",
                    {"instId": inst_id, "ordId": ord_id},
                )
                c_data = (c_res.get("data") or [{}])[0]
                if c_res.get("code") == "0" and c_data.get("sCode") == "0":
                    canceled_orders += 1

    stores: list[PodStateStore] = [PodStateStore(pod_state_file(pod_id, ws.state_dir))]
    if ws.is_legacy_owner:
        legacy_path = ws.state_dir / "pods_state.json"
        if legacy_path.exists():
            stores.append(PodStateStore(legacy_path))

    closed_positions: list[dict[str, Any]] = []
    for store in stores:
        all_rows = store.read_all()
        for key, raw in list(all_rows.items()):
            if not isinstance(raw, dict) or raw.get("pod_id") != pod_id:
                continue
            v_qty = float(raw.get("virtual_qty") or 0.0)
            if abs(v_qty) <= 1e-9:
                continue

            nautilus_inst = str(raw.get("instrument_id") or key.split("::", 1)[-1])
            inst_id = nautilus_inst.replace(".OKX", "")
            coin = inst_id.split("-")[0].upper()

            pos_res = _okx_demo_signed_request(ws.user_id, "GET", f"/api/v5/account/positions?instId={inst_id}")
            pos_rows = pos_res.get("data") or []
            okx_pos = 0.0
            actual_mgn_mode = pod.margin_mode
            for pr in pos_rows:
                p_val = float(pr.get("pos") or 0.0)
                if abs(p_val) > 1e-12:
                    okx_pos = p_val
                    actual_mgn_mode = str(pr.get("mgnMode") or pod.margin_mode)
                    break

            inst_res = _okx_demo_signed_request(ws.user_id, "GET", f"/api/v5/public/instruments?instType=SWAP&instId={inst_id}")
            inst_meta = (inst_res.get("data") or [{}])[0]
            lot_sz = str(inst_meta.get("lotSz") or "0.01")
            min_sz = str(inst_meta.get("minSz") or "0.01")
            ct_val = float(inst_meta.get("ctVal") or st.get_swap_ct_val(coin))

            if okx_pos * v_qty > 0.0:
                exec_dec, sz_str = _floor_qty_str(min(abs(v_qty), abs(okx_pos)), lot_sz)
            else:
                exec_dec, sz_str = Decimal("0"), "0"

            ledger_st = store.load_or_init(pod_id, nautilus_inst, float(pod.initial_capital_usdt) / max(1, len(pod.coins)))
            if exec_dec >= Decimal(min_sz):
                side = "sell" if v_qty > 0.0 else "buy"
                cl_ord_id = "cls" + uuid.uuid4().hex[:20]
                order_res = _okx_demo_signed_request(
                    ws.user_id,
                    "POST",
                    "/api/v5/trade/order",
                    {
                        "instId": inst_id,
                        "tdMode": actual_mgn_mode,
                        "side": side,
                        "ordType": "market",
                        "sz": sz_str,
                        "reduceOnly": True,
                        "clOrdId": cl_ord_id,
                    },
                )
                o_data = (order_res.get("data") or [{}])[0]
                if order_res.get("code") != "0" or o_data.get("sCode") != "0":
                    raise HTTPException(
                        status_code=502,
                        detail=f"OKX 平仓下单失败 ({inst_id}): {o_data.get('sMsg') or order_res.get('msg') or o_data.get('sCode')}",
                    )
                ord_id = str(o_data.get("ordId") or "")
                od: dict[str, Any] = {}
                fill_px = 0.0
                for _ in range(4):
                    time.sleep(0.25)
                    q_res = _okx_demo_signed_request(ws.user_id, "GET", f"/api/v5/trade/order?instId={inst_id}&ordId={ord_id}")
                    od = (q_res.get("data") or [{}])[0]
                    if od.get("avgPx"):
                        fill_px = float(od["avgPx"])
                        break
                if fill_px <= 0.0:
                    tkr_res = _okx_demo_signed_request(ws.user_id, "GET", f"/api/v5/market/ticker?instId={inst_id}")
                    fill_px = float(((tkr_res.get("data") or [{}])[0]).get("last") or 0.0)

                entry_px = ledger_st.entry_price
                sign = 1.0 if v_qty > 0.0 else -1.0
                realized = (
                    sign * float(exec_dec) * ct_val * (fill_px - float(entry_px))
                    if entry_px is not None and fill_px > 0.0
                    else 0.0
                )
                fee_raw = float(od.get("fee") or 0.0)
                fee_usdt = -fee_raw if fee_raw < 0.0 else 0.0

                ledger_st.realized_pnl_usdt += realized
                ledger_st.total_fees_usdt += fee_usdt
                ledger_st.virtual_qty = 0.0
                ledger_st.entry_price = None
                ledger_st.extreme_price = None
                ledger_st.trades_count += 1
                if realized > 0.0:
                    ledger_st.wins_count += 1
                store.save(ledger_st)

                try:
                    FillsDB(ws.fills_db_path).record_fill(
                        {
                            "ts_utc": datetime.now(timezone.utc).isoformat(),
                            "ts_ns": time.time_ns(),
                            "pod_id": pod_id,
                            "pod_name": pod.name,
                            "coin": coin,
                            "instrument_id": nautilus_inst,
                            "strategy_id": pod.strategy_id,
                            "side": side.upper(),
                            "action": "MANUAL_CLOSE",
                            "reason": "工作台一键平仓",
                            "order_type": "MARKET",
                            "liquidity": "TAKER",
                            "qty": float(exec_dec),
                            "price": fill_px,
                            "notional_usdt": float(exec_dec) * ct_val * fill_px,
                            "fee_usdt": fee_usdt,
                            "realized_pnl_usdt": realized,
                            "net_pnl_usdt": realized - fee_usdt,
                            "pos_before": v_qty,
                            "pos_after": 0.0,
                            "entry_price_after": None,
                            "equity_after": ledger_st.equity_usdt(),
                            "venue_order_id": ord_id,
                            "trade_id": f"manual_{ord_id or int(time.time() * 1000)}",
                            "source": "manual_close",
                        }
                    )
                except Exception:
                    pass

                closed_positions.append(
                    {
                        "inst_id": inst_id,
                        "side": side,
                        "qty": float(exec_dec),
                        "fill_px": fill_px,
                        "realized_pnl_usdt": round(realized, 4),
                        "fee_usdt": round(fee_usdt, 4),
                        "ord_id": ord_id,
                        "exchange_already_flat": False,
                    }
                )
            else:
                ledger_st.virtual_qty = 0.0
                ledger_st.entry_price = None
                ledger_st.extreme_price = None
                store.save(ledger_st)
                warnings.append(f"{inst_id} OKX 净仓已无同向持仓 (okx_pos={okx_pos})，已同步清零本地账本。")
                closed_positions.append(
                    {
                        "inst_id": inst_id,
                        "side": "none",
                        "qty": 0.0,
                        "fill_px": 0.0,
                        "realized_pnl_usdt": 0.0,
                        "fee_usdt": 0.0,
                        "ord_id": "",
                        "exchange_already_flat": True,
                    }
                )

    for grid_snap in ws.state_dir.glob(f"grid_{pod_id}_*.json"):
        try:
            grid_snap.unlink(missing_ok=True)
        except OSError:
            pass

    parts: list[str] = []
    if was_running:
        parts.append("已停止策略")
    if canceled_orders > 0:
        parts.append(f"撤单 {canceled_orders} 笔")
    executed = [c for c in closed_positions if not c.get("exchange_already_flat")]
    if executed:
        pnl_sum = sum(float(c["realized_pnl_usdt"]) for c in executed)
        desc = "、".join(f"{c['inst_id']} {c['qty']}张 @ {c['fill_px']:.4g}" for c in executed)
        parts.append(f"市价平仓 {desc}（已实现 {pnl_sum:+.2f} U）")
    elif closed_positions:
        parts.append("已同步清零本地账本")
    elif not parts:
        parts.append("当前空仓，无需平仓")

    msg = f"独立仓 {pod_id}: " + "，".join(parts) + "。"
    return {
        "ok": True,
        "pod_id": pod_id,
        "stopped": was_running,
        "canceled_orders": canceled_orders,
        "closed_positions": closed_positions,
        "warnings": warnings,
        "message": msg,
        "snapshot": st.pods_snapshot(ws),
    }


def _close_all_pods_sync(ws: TenantWorkspace) -> dict[str, Any]:
    """Market-close every pod holding an open ledger qty on OKX Demo, then stop all running pods."""
    cfg = load_pods_config(ws.pods_path, create_if_missing=True)
    closed_pods: list[str] = []
    warnings: list[str] = []
    for p in cfg.pods:
        if st.pod_open_position_qty(ws, p.pod_id) > 1e-9:
            res = _close_pod_sync(ws, p.pod_id)
            closed_pods.append(p.pod_id)
            warnings.extend(res.get("warnings") or [])

    mgr = st.get_proc_mgr(ws)
    st_before = mgr.status()
    running_before = int(st_before.get("running_count", 0))
    mgr.stop_all()
    return {
        "ok": True,
        "closed_pods": closed_pods,
        "stopped_count": running_before,
        "warnings": warnings,
        "message": f"已完成全平并停止（平仓 {len(closed_pods)} 个、停止 {running_before} 个运行进程）。",
        "snapshot": st.pods_snapshot(ws),
    }


@router.post("/api/pods/close-all")
async def api_pods_close_all(
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    return await asyncio.to_thread(_close_all_pods_sync, st.tenant_ws(user))


@router.post("/api/pods/{pod_id}/close")
async def api_pod_close(
    pod_id: str,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    return await asyncio.to_thread(_close_pod_sync, st.tenant_ws(user), pod_id)
