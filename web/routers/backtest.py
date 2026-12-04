"""Multi-coin portfolio benchmark data and custom backtest endpoints."""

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

from backtest_portfolio_trend import run_multi_coin_portfolio
from compare_strategies import compute_metrics
from users_store import UserRecord
from web import state as st

router = APIRouter()


class BacktestRunPayload(BaseModel):
    coins: list[str] = Field(default_factory=lambda: ["BTC", "ETH", "SOL"])
    exchange: Literal["okx", "binance"] = "okx"
    period: Literal["2024", "2026"] = "2026"
    donchian: int = Field(default=25, ge=5, le=100)
    er: float = Field(default=0.28, ge=0.0, le=1.0)
    trail: float = Field(default=3.0, gt=0.5, le=10.0)
    risk: float = Field(default=0.006, gt=0.0, le=0.05)
    max_leverage: float = Field(default=0.80, gt=0.0, le=3.0)


@router.get("/api/backtest/data")
def api_backtest_data() -> dict[str, Any]:
    out = st.OUTPUT_DIR
    return {
        "portfolio_comparison": st.read_csv_records(out / "portfolio_comparison.csv"),
        "comparison_summary": st.read_csv_records(out / "comparison_summary.csv"),
        "sensitivity_grid": st.read_csv_records(out / "parameter_sensitivity_grid.csv"),
        "equity_2024": st.read_equity_curves(out / "portfolio_equity_2024.csv"),
        "equity_2026": st.read_equity_curves(out / "portfolio_equity_2026.csv"),
    }


@router.post("/api/backtest/run")
async def api_backtest_run(
    payload: BacktestRunPayload,
    user: UserRecord = Depends(st.current_user),
) -> dict[str, Any]:
    coins = [c.strip().upper() for c in payload.coins if c.strip()]
    if not coins:
        raise HTTPException(status_code=400, detail="请至少选择一个币种")
    user_proxy = st.users_db.get_raw_credentials(user.id).get("proxy_url", "")

    def _run_bt() -> dict[str, Any]:
        downloaded = st.ensure_backtest_data_locked(coins, payload.exchange, [payload.period], proxy_url=user_proxy)
        res = run_multi_coin_portfolio(
            name=f"Custom {'+'.join(coins)} ({payload.exchange.upper()})",
            coins=coins,
            exchange=payload.exchange,
            period=payload.period,
            donchian_period=payload.donchian,
            er_threshold=payload.er,
            trail_atr_mult=payload.trail,
            risk_per_trade=payload.risk,
            max_leverage=payload.max_leverage,
        )
        period_label = "2024" if payload.period == "2024" else "2026-YTD"
        metrics = compute_metrics(
            period_label,
            res.name,
            res.daily_equity,
            res.trades,
            res.total_fees,
            res.net_funding,
            res.win_rate_pct,
        )
        eq = res.daily_equity
        dd = ((eq / eq.cummax()) - 1.0) * 100.0
        breakdown = {
            coin: {
                "trades": int(st_row["trades"]),
                "wins": int(st_row["wins"]),
                "fees": round(float(st_row["fees"]), 2),
                "funding": round(float(st_row["funding"]), 2),
                "net_pnl": round(float(st_row["net_pnl"]), 2),
            }
            for coin, st_row in res.coin_breakdown.items()
        }
        return {
            "metrics": metrics,
            "coin_breakdown": breakdown,
            "dates": [ts.strftime("%Y-%m-%d") for ts in eq.index],
            "equity": [round(float(v), 2) for v in eq.values],
            "drawdown": [round(float(v), 2) for v in dd.values],
            "downloaded_files": downloaded,
        }

    try:
        return await asyncio.to_thread(_run_bt)
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"自动下载历史行情失败: {exc}") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
