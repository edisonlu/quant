"""Central strategy registry for multi-pod backtesting, live/demo execution, and UI forms."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from nautilus_trader.model.data import BarType
from nautilus_trader.model.identifiers import InstrumentId

from pods_store import PodConfig
from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.perp_atr_trend import PerpATRTrend
from strategies.perp_atr_trend import PerpATRTrendConfig
from strategies.perp_candle_flip import PerpCandleFlip
from strategies.perp_candle_flip import PerpCandleFlipConfig
from strategies.perp_trend_grid import PerpTrendGrid
from strategies.perp_trend_grid import PerpTrendGridConfig

_TF_ALIASES = {
    "5MIN": "5M",
    "15MIN": "15M",
}

_TF_TO_SPEC = {
    "5M": "5-MINUTE-LAST-EXTERNAL",
    "15M": "15-MINUTE-LAST-EXTERNAL",
    "1H": "1-HOUR-LAST-EXTERNAL",
    "4H": "4-HOUR-LAST-EXTERNAL",
    "1D": "1-DAY-LAST-EXTERNAL",
}

_TF_TO_WARMUP_HOURS = {
    "5M": 24,
    "15M": 72,
    "1H": 240,
    "4H": 500,
    "1D": 2800,
}

_TF_TO_MINUTES = {
    "5M": 5,
    "15M": 15,
    "1H": 60,
    "4H": 240,
    "1D": 1440,
}


def normalize_timeframe(timeframe: str) -> str:
    tf = timeframe.strip().upper()
    tf = _TF_ALIASES.get(tf, tf)
    if tf not in _TF_TO_SPEC:
        raise ValueError(f"Unsupported timeframe: {timeframe!r} (expected 5M/15M/1H/4H/1D)")
    return tf


def timeframe_to_bar_spec(timeframe: str) -> str:
    return _TF_TO_SPEC[normalize_timeframe(timeframe)]


def coin_to_instrument_id_str(coin: str, exchange: str = "OKX") -> str:
    ex = exchange.strip().upper()
    c = coin.strip().upper()
    if ex == "OKX":
        return f"{c}-USDT-SWAP.OKX"
    if ex == "BINANCE":
        return f"{c}USDT-PERP.BINANCE"
    raise ValueError(f"Unsupported exchange: {exchange!r}")


@dataclass(frozen=True)
class StrategySpec:
    """Metadata and factory specification for one registered strategy."""

    strategy_id: str
    name: str
    description: str
    strategy_cls: type[BasePodStrategy]
    config_cls: type[BasePodStrategyConfig]
    default_params: dict[str, Any]
    param_labels: dict[str, str]


STRATEGY_REGISTRY: dict[str, StrategySpec] = {
    "perp_atr_trend": StrategySpec(
        strategy_id="perp_atr_trend",
        name="Strategy A — ATR 趋势突破",
        description="唐奇安通道突破 + EMA100 趋势方向 + ER 震荡过滤 + ATR 吊灯移动止损",
        strategy_cls=PerpATRTrend,
        config_cls=PerpATRTrendConfig,
        default_params={
            "donchian_period": 25,
            "er_period": 14,
            "er_threshold": 0.28,
            "regime_ema_period": 100,
            "atr_period": 14,
            "risk_per_trade": 0.012,
            "stop_atr_mult": 2.5,
            "trail_atr_mult": 3.0,
            "max_leverage": 1.5,
        },
        param_labels={
            "donchian_period": "唐奇安突破周期",
            "er_period": "ER 计算周期",
            "er_threshold": "ER 震荡过滤阈值",
            "regime_ema_period": "趋势方向 EMA 周期",
            "atr_period": "ATR 波动率周期",
            "risk_per_trade": "单笔止损风险占比",
            "stop_atr_mult": "初始止损 ATR 倍数",
            "trail_atr_mult": "移动止损 ATR 倍数",
            "max_leverage": "单币名义杠杆上限",
        },
    ),
    "perp_candle_flip": StrategySpec(
        strategy_id="perp_candle_flip",
        name="Strategy B — 15M 顺势首根翻转 (TP/SL)",
        description="顺 EMA 趋势过滤 + 吞没大实体首根翻转入场 + 固定保证金止盈止损",
        strategy_cls=PerpCandleFlip,
        config_cls=PerpCandleFlipConfig,
        default_params={
            "tp_roi_pct": 0.10,
            "sl_roi_pct": 0.15,
            "margin_fraction": 0.35,
            "ema_period": 200,
            "atr_period": 14,
            "min_body_atr": 0.5,
            "min_streak": 1,
            "require_engulfing": True,
            "min_vol_ratio": 0.0,
        },
        param_labels={
            "tp_roi_pct": "止盈保证金收益率 (如 0.10 = +10%)",
            "sl_roi_pct": "止损保证金收益率 (如 0.15 = -15%)",
            "margin_fraction": "单笔保证金占比 (如 0.35 = 35%)",
            "ema_period": "顺势均线 EMA 周期 (0=关闭)",
            "atr_period": "ATR 波动率周期",
            "min_body_atr": "翻转实体最小 ATR 倍数",
            "min_streak": "前置反向连根数",
            "require_engulfing": "要求吞没前一根实体",
            "min_vol_ratio": "最小放量倍数 (0=关闭)",
        },
    ),
    "perp_trend_grid": StrategySpec(
        strategy_id="perp_trend_grid",
        name="Strategy C — 1H 顺势动态 ATR 网格 (G2b)",
        description="顺 EMA200 趋势方向 + 1.2×ATR 宽间距等比网格 + ER 强趋势暂停 + Post-Only Maker 挂单",
        strategy_cls=PerpTrendGrid,
        config_cls=PerpTrendGridConfig,
        default_params={
            "levels": 5,
            "max_leverage": 1.5,
            "atr_mult": 1.2,
            "step_min_pct": 0.012,
            "step_max_pct": 0.035,
            "ema_period": 200,
            "atr_period": 24,
            "er_period": 24,
            "er_pause_threshold": 0.35,
            "cooldown_bars": 4,
        },
        param_labels={
            "levels": "网格层数",
            "max_leverage": "满网名义杠杆上限",
            "atr_mult": "ATR 动态格距倍数",
            "step_min_pct": "最小单格间距",
            "step_max_pct": "最大单格间距",
            "ema_period": "顺势均线 EMA 周期",
            "atr_period": "ATR 计算周期",
            "er_period": "ER 计算周期",
            "er_pause_threshold": "ER 强趋势暂停阈值",
            "cooldown_bars": "重置冷却 K 线数",
        },
    ),
}


def list_registered_strategies() -> list[dict[str, Any]]:
    """Return JSON-serializable metadata for UI and CLI inspection."""
    return [
        {
            "strategy_id": spec.strategy_id,
            "name": spec.name,
            "description": spec.description,
            "default_params": dict(spec.default_params),
            "param_labels": dict(spec.param_labels),
        }
        for spec in STRATEGY_REGISTRY.values()
    ]


def get_strategy_spec(strategy_id: str) -> StrategySpec:
    if strategy_id not in STRATEGY_REGISTRY:
        available = ", ".join(sorted(STRATEGY_REGISTRY))
        raise KeyError(f"Unknown strategy_id {strategy_id!r}. Available: {available}")
    return STRATEGY_REGISTRY[strategy_id]


def build_pod_strategies(
    pod: PodConfig,
    exchange: str = "OKX",
    live: bool = False,
    close_on_stop: bool = False,
    state_path: str = "",
    tag_index_start: int = 1,
) -> list[tuple[str, BasePodStrategy]]:
    """Instantiate one BasePodStrategy per coin in ``pod.coins`` with isolated capital."""
    spec = get_strategy_spec(pod.strategy_id)
    tf = normalize_timeframe(pod.timeframe)
    bar_spec = timeframe_to_bar_spec(tf)
    per_coin_capital = pod.initial_capital_usdt / max(1, len(pod.coins))

    merged_params = dict(spec.default_params)
    for k, v in (pod.params or {}).items():
        if k in merged_params:
            merged_params[k] = v

    min_bars = max(250, int(merged_params.get("ema_period", 0)) + 50)
    warmup_hours = max(
        _TF_TO_WARMUP_HOURS[tf],
        math.ceil(min_bars * _TF_TO_MINUTES[tf] / 60),
    )

    if pod.strategy_id == "perp_candle_flip":
        merged_params["leverage"] = float(pod.leverage)

    built: list[tuple[str, BasePodStrategy]] = []
    for offset, coin in enumerate(pod.coins):
        inst_str = coin_to_instrument_id_str(coin, exchange=exchange)
        inst_id = InstrumentId.from_str(inst_str)
        bar_type = BarType.from_str(f"{inst_str}-{bar_spec}")
        tag = f"P{tag_index_start + offset:03d}"

        cfg = spec.config_cls(
            instrument_id=inst_id,
            bar_type=bar_type,
            pod_id=pod.pod_id,
            pod_initial_capital_usdt=per_coin_capital,
            pod_state_path=state_path,
            close_positions_on_stop=close_on_stop,
            request_historical_bars=live,
            warmup_lookback_hours=warmup_hours,
            daily_loss_limit_pct=pod.daily_loss_limit_pct,
            live_logging=live,
            order_id_tag=tag,
            use_uuid_client_order_ids=True,
            use_hyphens_in_client_order_ids=False,
            **merged_params,
        )
        built.append((inst_str, spec.strategy_cls(cfg)))
    return built
