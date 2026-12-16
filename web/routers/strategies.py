"""Custom strategy workshop CRUD and preview backtest endpoints."""

from __future__ import annotations

import asyncio
from typing import Any
from typing import Literal

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from pydantic import BaseModel
from pydantic import Field
import requests

from backtest_pods import run_single_pod_backtest
from pods_store import PodConfig
from strategies.registry import list_registered_strategies
from strategies.registry import spec_from_custom_record
from strategies_store import CustomStrategyRecord
from strategies_store import normalize_definition
from strategies_store import normalize_strategy_timeframe
from users_store import UserRecord
from web import state as st

router = APIRouter()


class CustomStrategyPayload(BaseModel):
    name: str
    description: str = ""
    engine_type: Literal["custom_tpsl", "custom_grid"] = "custom_tpsl"
    default_timeframe: Literal["5M", "15M", "1H", "4H", "1D"] = "1H"
    definition: dict[str, Any] = Field(default_factory=dict)


class CustomStrategyBacktestPayload(BaseModel):
    name: str = "自定义策略预览"
    engine_type: Literal["custom_tpsl", "custom_grid"] = "custom_tpsl"
    timeframe: Literal["5M", "15M", "1H", "4H", "1D"] = "1H"
    definition: dict[str, Any] = Field(default_factory=dict)
    coin: str = "BTC"
    exchange: Literal["okx", "binance"] = "okx"
    period: Literal["2024", "2026", "90d", "30d"] = "2026"
    initial_capital_usdt: float = Field(default=100.0, gt=0.0)
    leverage: int = Field(default=3, ge=1, le=100)


@router.get("/api/strategies")
def api_strategies(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    return {"strategies": list_registered_strategies(user_id=user.id, db_path=st.strategies_db.db_path)}


@router.get("/api/strategies/custom")
def api_list_custom_strategies(user: UserRecord = Depends(st.current_user)) -> dict[str, Any]:
    ws = st.tenant_ws(user)
    referenced, locked = st.strategy_usage_sets(ws)
    items = []
    for rec in st.strategies_db.list_by_user(user.id):
        d = rec.to_dict()
        d["in_use"] = rec.strategy_id in referenced
        d["locked"] = rec.strategy_id in locked
        items.append(d)
    return {"strategies": items}


@router.post("/api/strategies/custom")
def api_create_custom_strategy(
    payload: CustomStrategyPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    try:
        rec = st.strategies_db.create(
            user_id=user.id,
            name=payload.name,
            description=payload.description,
            engine_type=payload.engine_type,
            default_timeframe=payload.default_timeframe,
            definition=payload.definition,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "strategy": rec.to_dict()}


@router.put("/api/strategies/custom/{strategy_id}")
def api_update_custom_strategy(
    strategy_id: str,
    payload: CustomStrategyPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    existing = st.strategies_db.get_by_id(strategy_id)
    if existing is None or existing.user_id != user.id:
        raise HTTPException(status_code=404, detail=f"未找到自定义策略: {strategy_id}")
    if existing.engine_type != payload.engine_type:
        raise HTTPException(status_code=400, detail="不能更改已保存策略的引擎类型，请新建或复制策略。")

    ws = st.tenant_ws(user)
    _, locked = st.strategy_usage_sets(ws)
    if strategy_id in locked:
        raise HTTPException(
            status_code=409,
            detail="该策略正被运行中或持仓中的独立仓使用，禁止直接改写；请点击「复制」迭代新版本。",
        )

    try:
        updated = st.strategies_db.update(
            strategy_id,
            user.id,
            name=payload.name,
            description=payload.description,
            default_timeframe=payload.default_timeframe,
            definition=payload.definition,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, "strategy": updated.to_dict()}


@router.post("/api/strategies/custom/{strategy_id}/clone")
def api_clone_custom_strategy(
    strategy_id: str,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    try:
        cloned = st.strategies_db.clone(strategy_id, user.id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "strategy": cloned.to_dict()}


@router.delete("/api/strategies/custom/{strategy_id}")
def api_delete_custom_strategy(
    strategy_id: str,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    existing = st.strategies_db.get_by_id(strategy_id)
    if existing is None or existing.user_id != user.id:
        raise HTTPException(status_code=404, detail=f"未找到自定义策略: {strategy_id}")
    ws = st.tenant_ws(user)
    referenced, _ = st.strategy_usage_sets(ws)
    if strategy_id in referenced:
        raise HTTPException(status_code=400, detail="该策略仍被独立仓引用，请先修改仓位策略或删除仓位后再删除。")
    try:
        st.strategies_db.delete(strategy_id, user.id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True}


@router.post("/api/strategies/custom/backtest")
async def api_custom_strategy_backtest(
    payload: CustomStrategyBacktestPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    try:
        norm_tf = normalize_strategy_timeframe(payload.timeframe)
        norm_def = normalize_definition(payload.engine_type, payload.definition)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    coin_u = (payload.coin or "BTC").strip().upper()
    if not coin_u:
        raise HTTPException(status_code=400, detail="请选择回测币种")

    temp_rec = CustomStrategyRecord(
        strategy_id="preview_custom",
        user_id=user.id,
        name=(payload.name or "预览策略").strip() or "预览策略",
        description="",
        engine_type=payload.engine_type,
        schema_version=1,
        default_timeframe=norm_tf,
        definition=norm_def,
        created_at="",
        updated_at="",
    )
    temp_spec = spec_from_custom_record(temp_rec)
    preview_pod = PodConfig(
        pod_id="preview_bt",
        name=temp_rec.name,
        enabled=True,
        account="default",
        initial_capital_usdt=float(payload.initial_capital_usdt),
        margin_mode="isolated",
        leverage=int(payload.leverage),
        strategy_id=temp_rec.strategy_id,
        timeframe=norm_tf,
        coins=[coin_u],
        daily_loss_limit_pct=0.03,
        params={},
    ).normalized()
    user_proxy = st.users_db.get_raw_credentials(user.id).get("proxy_url", "")

    def _run_preview() -> dict[str, Any]:
        downloaded = st.ensure_backtest_data_locked(
            [coin_u],
            payload.exchange,
            [payload.period],
            proxy_url=user_proxy,
            timeframes=[norm_tf],
        )
        res = run_single_pod_backtest(
            preview_pod,
            period=payload.period,
            exchange=payload.exchange,
            db_path=st.strategies_db.db_path,
            spec_override=temp_spec,
        )
        eq = res["daily_equity"]
        dd = ((eq / eq.cummax()) - 1.0) * 100.0
        return {
            "ok": True,
            "summary": temp_rec.summary(),
            "metrics": {
                "initial_usdt": res["initial_usdt"],
                "end_usdt": res["end_usdt"],
                "ret_pct": res["ret_pct"],
                "dd_pct": res["dd_pct"],
                "bar_dd_pct": res["bar_dd_pct"],
                "warmup_bars": res["warmup_bars"],
                "start_utc": res["start_utc"],
                "end_utc": res["end_utc"],
                "sharpe": res["sharpe"],
                "trades": res["trades"],
                "win_rate_pct": res["win_rate_pct"],
                "fees": res["fees"],
                "funding": res["funding"],
            },
            "dates": [ts.strftime("%Y-%m-%d") for ts in eq.index],
            "equity": [round(float(v), 2) for v in eq.values],
            "drawdown": [round(float(v), 2) for v in dd.values],
            "downloaded_files": downloaded,
        }

    try:
        return await asyncio.to_thread(_run_preview)
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"自动下载历史行情失败: {exc}") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
