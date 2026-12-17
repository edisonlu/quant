"""Central strategy registry for multi-pod backtesting, live/demo execution, and UI forms."""

from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
import json
import math
from pathlib import Path
from typing import Any

from nautilus_trader.model.data import BarType
from nautilus_trader.model.identifiers import InstrumentId

from fills_db import DEFAULT_FILLS_DB_PATH
from pods_store import PodConfig
from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.perp_atr_trend import PerpATRTrend
from strategies.perp_atr_trend import PerpATRTrendConfig
from strategies.perp_candle_flip import PerpCandleFlip
from strategies.perp_candle_flip import PerpCandleFlipConfig
from strategies.perp_rule_tpsl import PerpRuleTPSL
from strategies.perp_rule_tpsl import PerpRuleTPSLConfig
from strategies.perp_trend_grid import PerpTrendGrid
from strategies.perp_trend_grid import PerpTrendGridConfig
from strategies.perp_tsmom import PerpTSMOM
from strategies.perp_tsmom import PerpTSMOMConfig
from strategies.perp_macd_ema import PerpMacdEma
from strategies.perp_macd_ema import PerpMacdEmaConfig
from strategies_store import CustomStrategiesDB
from strategies_store import CustomStrategyRecord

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
    "1D": 3600,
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
    engine_type: str = "builtin"
    is_custom: bool = False
    default_timeframe: str = "4H"
    definition: dict[str, Any] = field(default_factory=dict)
    summary: str = ""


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
    "perp_tsmom": StrategySpec(
        strategy_id="perp_tsmom",
        name="Strategy D — 1D 多周期动量 (D5)",
        description="10/20/60/120 日多周期方向投票（4票满仓 / 3票半仓 / 平票空仓）+ 2×ATR 日线止损 + 3% 动态风险定仓",
        strategy_cls=PerpTSMOM,
        config_cls=PerpTSMOMConfig,
        default_timeframe="1D",
        default_params={
            "lookback_1": 10,
            "lookback_2": 20,
            "lookback_3": 60,
            "lookback_4": 120,
            "atr_period": 20,
            "risk_per_trade": 0.03,
            "stop_atr_mult": 2.0,
            "max_leverage": 1.0,
        },
        param_labels={
            "lookback_1": "短周期动量天数",
            "lookback_2": "中短周期动量天数",
            "lookback_3": "中长周期动量天数",
            "lookback_4": "长周期动量天数",
            "atr_period": "ATR 波动率周期 (日)",
            "risk_per_trade": "单笔止损风险占比 (0.03=3%)",
            "stop_atr_mult": "日线止损 ATR 倍数",
            "max_leverage": "基础仓位名义上限 (x)",
        },
    ),
    "perp_macd_ema": StrategySpec(
        strategy_id="perp_macd_ema",
        name="Strategy E — 4H MACD EMA Trend V1",
        description="DIF(12/26) 过零轴 + K线实体 > 2/3 站上/跌破 EMA21 + 回踩确认(1次) + DIF 归零离场（默认 4H / 0.25x 敞口）",
        strategy_cls=PerpMacdEma,
        config_cls=PerpMacdEmaConfig,
        default_timeframe="4H",
        default_params={
            "fast_period": 12,
            "slow_period": 26,
            "ema_period": 21,
            "retests": 1,
            "hold_144": False,
            "exposure": 0.25,
        },
        param_labels={
            "fast_period": "MACD 快线周期 (DIF Fast)",
            "slow_period": "MACD 慢线周期 (DIF Slow)",
            "ema_period": "确认均线 EMA 周期",
            "retests": "回踩 EMA 确认次数 (0/1/2)",
            "hold_144": "EMA144 结构未破延迟离场",
            "exposure": "开仓名义敞口占比 (0.25=25%权益)",
        },
    ),
}


def spec_from_custom_record(rec: CustomStrategyRecord) -> StrategySpec:
    """Build a dynamic StrategySpec from a persisted custom strategy record."""
    if rec.engine_type == "custom_grid":
        return StrategySpec(
            strategy_id=rec.strategy_id,
            name=f"[自定义网格] {rec.name}",
            description=rec.description or rec.summary(),
            strategy_cls=PerpTrendGrid,
            config_cls=PerpTrendGridConfig,
            default_params=dict(rec.definition),
            param_labels={
                "levels": "网格层数",
                "max_leverage": "满网名义杠杆上限",
                "atr_mult": "ATR 动态格距倍数",
                "step_min_pct": "最小单格间距",
                "step_max_pct": "最大单格间距",
                "fixed_step_pct": "固定格距比例",
                "ema_period": "顺势均线 EMA 周期",
                "atr_period": "ATR 计算周期",
                "er_period": "ER 计算周期",
                "er_pause_threshold": "ER 强趋势暂停阈值",
                "stop_extra_levels": "破位止损外延格数",
                "cooldown_bars": "重置冷却 K 线数",
            },
            engine_type="custom_grid",
            is_custom=True,
            default_timeframe=rec.default_timeframe,
            definition=dict(rec.definition),
            summary=rec.summary(),
        )

    return StrategySpec(
        strategy_id=rec.strategy_id,
        name=f"[自定义止盈损] {rec.name}",
        description=rec.description or rec.summary(),
        strategy_cls=PerpRuleTPSL,
        config_cls=PerpRuleTPSLConfig,
        default_params={
            "definition_json": json.dumps(rec.definition, ensure_ascii=False),
            "max_leverage": float(rec.definition.get("max_leverage", 1.5)),
        },
        param_labels={"max_leverage": "名义杠杆上限"},
        engine_type="custom_tpsl",
        is_custom=True,
        default_timeframe=rec.default_timeframe,
        definition=dict(rec.definition),
        summary=rec.summary(),
    )


def _spec_to_meta(spec: StrategySpec) -> dict[str, Any]:
    out = {
        "strategy_id": spec.strategy_id,
        "name": spec.name,
        "description": spec.description,
        "default_params": {k: v for k, v in spec.default_params.items() if k != "definition_json"},
        "param_labels": dict(spec.param_labels),
        "engine_type": spec.engine_type,
        "is_custom": bool(spec.is_custom),
        "default_timeframe": spec.default_timeframe,
        "summary": spec.summary or spec.description,
    }
    if spec.is_custom:
        out["definition"] = dict(spec.definition)
    return out


def list_registered_strategies(
    user_id: int | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return JSON-serializable metadata for built-in and optional user custom strategies."""
    items = [_spec_to_meta(spec) for spec in STRATEGY_REGISTRY.values()]
    if user_id is not None:
        db = CustomStrategiesDB(db_path or DEFAULT_FILLS_DB_PATH)
        for rec in db.list_by_user(user_id):
            items.append(_spec_to_meta(spec_from_custom_record(rec)))
    return items


def get_strategy_spec(strategy_id: str, db_path: Path | None = None) -> StrategySpec:
    if strategy_id in STRATEGY_REGISTRY:
        return STRATEGY_REGISTRY[strategy_id]
    db = CustomStrategiesDB(db_path or DEFAULT_FILLS_DB_PATH)
    rec = db.get_by_id(strategy_id)
    if rec is not None:
        return spec_from_custom_record(rec)
    available = ", ".join(sorted(STRATEGY_REGISTRY))
    raise KeyError(f"Unknown strategy_id {strategy_id!r}. Built-in: {available}")


def _estimate_custom_min_bars(
    defn: dict[str, Any],
    exec_tf: str = "1H",
    include_htf: bool = True,
) -> int:
    need = int(defn.get("atr_period", 14)) + 20
    exec_min = _TF_TO_MINUTES.get(exec_tf.upper(), 60)
    for c in defn.get("conditions") or []:
        ct = c.get("type")
        if ct == "ema_cross":
            need = max(need, int(c.get("slow_period", 26)) + 30)
        elif ct in ("price_ema", "rsi", "bollinger", "donchian", "er_filter"):
            need = max(need, int(c.get("period", 20)) + 30)
        elif ct == "htf_ema_regime":
            if include_htf:
                htf_min = _TF_TO_MINUTES.get(str(c.get("htf_tf", "1D")).upper(), 1440)
                ratio = max(1, math.ceil(htf_min / exec_min))
                need = max(need, (int(c.get("slow_period", 30)) + 10) * ratio)
        elif ct == "neural_momentum":
            long_len = int(c.get("long_len", 25))
            sig_len = int(c.get("signal_len", 9))
            need = max(need, long_len + sig_len + 20)
            if include_htf and bool(c.get("use_mtf", True)):
                htf_min = _TF_TO_MINUTES.get(str(c.get("htf_tf", "1D")).upper(), 1440)
                ratio = max(1, math.ceil(htf_min / exec_min))
                need = max(need, (long_len + 10) * ratio)
        elif ct == "fractal_alligator":
            vol_lb = max(20, int(c.get("vol_lookback", 141)))
            need = max(need, vol_lb + 40)
    return need


def build_pod_strategies(
    pod: PodConfig,
    exchange: str = "OKX",
    live: bool = False,
    close_on_stop: bool = False,
    state_path: str = "",
    tag_index_start: int = 1,
    db_path: Path | None = None,
    spec_override: StrategySpec | None = None,
) -> list[tuple[str, BasePodStrategy]]:
    """Instantiate one BasePodStrategy per coin in ``pod.coins`` with isolated capital."""
    spec = spec_override if spec_override is not None else get_strategy_spec(pod.strategy_id, db_path=db_path)
    tf = normalize_timeframe(pod.timeframe)
    bar_spec = timeframe_to_bar_spec(tf)
    per_coin_capital = pod.initial_capital_usdt / max(1, len(pod.coins))

    merged_params = dict(spec.default_params)
    for k, v in (pod.params or {}).items():
        if k in merged_params and k != "definition_json":
            merged_params[k] = v

    min_bars = max(250, int(merged_params.get("ema_period", 0)) + 50)
    if pod.strategy_id == "perp_tsmom":
        max_lb = max(
            int(merged_params.get("lookback_1", 10)),
            int(merged_params.get("lookback_2", 20)),
            int(merged_params.get("lookback_3", 60)),
            int(merged_params.get("lookback_4", 120)),
        )
        min_bars = max(150, max_lb + 30)
    elif spec.is_custom and spec.definition:
        min_bars = max(
            min_bars,
            _estimate_custom_min_bars(spec.definition, exec_tf=tf, include_htf=not live),
        )
    warmup_hours = max(
        _TF_TO_WARMUP_HOURS[tf],
        math.ceil(min_bars * _TF_TO_MINUTES[tf] / 60),
    )

    if pod.strategy_id == "perp_candle_flip" or spec.engine_type == "custom_tpsl":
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
