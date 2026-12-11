"""SQLite persistent store and schema validator for user-defined custom strategies."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from datetime import timezone
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Any
from typing import Iterator

from fills_db import DEFAULT_FILLS_DB_PATH
from pods_store import VALID_TIMEFRAMES

_TF_ALIASES = {"5MIN": "5M", "15MIN": "15M"}
_VALID_HTF_TFS = ("1H", "4H", "1D")
VALID_ENGINE_TYPES = ("custom_tpsl", "custom_grid")
_DIRECTIONAL_CONDS = (
    "ema_cross",
    "price_ema",
    "rsi",
    "bollinger",
    "donchian",
    "htf_ema_regime",
    "neural_momentum",
    "fractal_alligator",
)
_ALL_COND_TYPES = _DIRECTIONAL_CONDS + ("er_filter",)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_strategy_timeframe(tf: str) -> str:
    clean = (tf or "1H").strip().upper()
    clean = _TF_ALIASES.get(clean, clean)
    if clean not in VALID_TIMEFRAMES:
        raise ValueError(f"不支持的周期 {tf!r}，可选: {', '.join(VALID_TIMEFRAMES)}")
    return clean


def _normalize_tpsl_condition(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("入场条件格式错误")
    ctype = str(raw.get("type") or "").strip().lower()
    if ctype not in _ALL_COND_TYPES:
        raise ValueError(f"不支持的条件类型: {ctype!r}")

    if ctype == "ema_cross":
        fast = int(raw.get("fast_period", 12))
        slow = int(raw.get("slow_period", 26))
        if not (2 <= fast <= 100):
            raise ValueError("双均线快线周期需在 2~100 之间")
        if not (5 <= slow <= 300):
            raise ValueError("双均线慢线周期需在 5~300 之间")
        if fast >= slow:
            raise ValueError("双均线快线周期必须严格小于慢线周期")
        return {"type": "ema_cross", "fast_period": fast, "slow_period": slow}

    if ctype == "price_ema":
        period = int(raw.get("period", 200))
        if not (5 <= period <= 400):
            raise ValueError("均线过滤 EMA 周期需在 5~400 之间")
        return {"type": "price_ema", "period": period}

    if ctype == "rsi":
        period = int(raw.get("period", 14))
        oversold = float(raw.get("oversold", 30.0))
        overbought = float(raw.get("overbought", 70.0))
        if not (2 <= period <= 100):
            raise ValueError("RSI 周期需在 2~100 之间")
        if not (5.0 <= oversold <= 49.0):
            raise ValueError("RSI 超卖阈值需在 5~49 之间")
        if not (51.0 <= overbought <= 95.0):
            raise ValueError("RSI 超买阈值需在 51~95 之间")
        return {"type": "rsi", "period": period, "oversold": oversold, "overbought": overbought}

    if ctype == "bollinger":
        period = int(raw.get("period", 20))
        std_mult = float(raw.get("std_mult", 2.0))
        mode = str(raw.get("mode", "reversion")).strip().lower()
        if not (5 <= period <= 200):
            raise ValueError("布林带周期需在 5~200 之间")
        if not (0.5 <= std_mult <= 5.0):
            raise ValueError("布林带标准差倍数需在 0.5~5.0 之间")
        if mode not in ("breakout", "reversion"):
            raise ValueError("布林带模式必须为 breakout 或 reversion")
        return {"type": "bollinger", "period": period, "std_mult": round(std_mult, 2), "mode": mode}

    if ctype == "donchian":
        period = int(raw.get("period", 20))
        if not (5 <= period <= 200):
            raise ValueError("唐奇安突破周期需在 5~200 之间")
        return {"type": "donchian", "period": period}

    if ctype == "htf_ema_regime":
        htf_tf = normalize_strategy_timeframe(str(raw.get("htf_tf", "1D")))
        if htf_tf not in _VALID_HTF_TFS:
            raise ValueError(f"高周期宏观趋势过滤仅支持 {', '.join(_VALID_HTF_TFS)}")
        fast_period = int(raw.get("fast_period", 10))
        slow_period = int(raw.get("slow_period", 30))
        if not (2 <= fast_period <= 100):
            raise ValueError("高周期均线快线周期需在 2~100 之间")
        if not (5 <= slow_period <= 300):
            raise ValueError("高周期均线慢线周期需在 5~300 之间")
        if fast_period >= slow_period:
            raise ValueError("高周期均线快线周期必须严格小于慢线周期")
        return {
            "type": "htf_ema_regime",
            "htf_tf": htf_tf,
            "fast_period": fast_period,
            "slow_period": slow_period,
        }

    if ctype == "neural_momentum":
        short_len = int(raw.get("short_len", 10))
        long_len = int(raw.get("long_len", 25))
        signal_len = int(raw.get("signal_len", 9))
        if not (2 <= short_len <= 100):
            raise ValueError("神经动量快线周期需在 2~100 之间")
        if not (5 <= long_len <= 300):
            raise ValueError("神经动量慢线周期需在 5~300 之间")
        if short_len >= long_len:
            raise ValueError("神经动量快线周期必须严格小于慢线周期")
        if not (2 <= signal_len <= 100):
            raise ValueError("神经动量平滑周期需在 2~100 之间")

        w_cross = float(raw.get("w_cross", 12.0))
        w_trend = float(raw.get("w_trend", 10.0))
        w_accel = float(raw.get("w_accel", 4.0))
        for label, w_val in (("跨界权重", w_cross), ("趋势权重", w_trend), ("加速权重", w_accel)):
            if not (0.0 <= w_val <= 100.0):
                raise ValueError(f"神经动量{label}需在 0~100 之间")
        if (w_cross + w_trend + w_accel) <= 0.0:
            raise ValueError("神经动量至少需要一个权重大于 0")

        deadband = float(raw.get("deadband", 1.0))
        if not (0.0 <= deadband <= 50.0):
            raise ValueError("神经动量死区阈值需在 0~50 之间")

        use_mtf = bool(raw.get("use_mtf", True))
        htf_tf = normalize_strategy_timeframe(str(raw.get("htf_tf", "1D")))
        if htf_tf not in _VALID_HTF_TFS:
            raise ValueError(f"神经动量高周期仅支持 {', '.join(_VALID_HTF_TFS)}")

        entry_mode = str(raw.get("entry_mode", "pullback_resume")).strip().lower()
        if entry_mode not in ("cross", "pullback_resume"):
            raise ValueError("神经动量入场模式必须为 cross 或 pullback_resume")

        return {
            "type": "neural_momentum",
            "short_len": short_len,
            "long_len": long_len,
            "signal_len": signal_len,
            "w_cross": round(w_cross, 3),
            "w_trend": round(w_trend, 3),
            "w_accel": round(w_accel, 3),
            "deadband": round(deadband, 3),
            "use_mtf": use_mtf,
            "htf_tf": htf_tf,
            "entry_mode": entry_mode,
        }

    if ctype == "fractal_alligator":
        strict_fractal = str(raw.get("strict_fractal", "high")).strip().lower()
        if strict_fractal not in ("no", "medium", "high"):
            raise ValueError("鳄鱼碎形严格度必须为 no、medium 或 high")

        fractal_trigger = str(raw.get("fractal_trigger", "close")).strip().lower()
        if fractal_trigger not in ("close", "high_low"):
            raise ValueError("鳄鱼碎形触发方式必须为 close 或 high_low")

        require_mouth_open = bool(raw.get("require_mouth_open", False))

        min_vol_level = float(raw.get("min_vol_level", 40.0))
        if not (0.0 <= min_vol_level <= 99.0):
            raise ValueError("鳄鱼碎形放量阈值需在 0~99 之间")

        vol_lookback = int(raw.get("vol_lookback", 141))
        if not (20 <= vol_lookback <= 500):
            raise ValueError("鳄鱼碎形量能均值窗口需在 20~500 之间")

        return {
            "type": "fractal_alligator",
            "strict_fractal": strict_fractal,
            "fractal_trigger": fractal_trigger,
            "require_mouth_open": require_mouth_open,
            "min_vol_level": round(min_vol_level, 2),
            "vol_lookback": vol_lookback,
        }

    # er_filter
    period = int(raw.get("period", 14))
    threshold = float(raw.get("threshold", 0.28))
    mode = str(raw.get("mode", "trend")).strip().lower()
    if not (5 <= period <= 100):
        raise ValueError("ER 效率比周期需在 5~100 之间")
    if not (0.05 <= threshold <= 0.95):
        raise ValueError("ER 效率比阈值需在 0.05~0.95 之间")
    if mode not in ("trend", "range"):
        raise ValueError("ER 过滤模式必须为 trend 或 range")
    return {"type": "er_filter", "period": period, "threshold": round(threshold, 3), "mode": mode}


def normalize_definition(engine_type: str, raw: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a custom strategy definition JSON object."""
    eng = (engine_type or "").strip().lower()
    if eng not in VALID_ENGINE_TYPES:
        raise ValueError(f"不支持的策略引擎类型: {engine_type!r}")
    if not isinstance(raw, dict):
        raise ValueError("策略参数 definition 必须为 JSON 对象")

    if eng == "custom_tpsl":
        direction = str(raw.get("direction", "both")).strip().lower()
        if direction not in ("both", "long_only", "short_only"):
            raise ValueError("交易方向必须为 both、long_only 或 short_only")

        raw_conds = raw.get("conditions")
        if not isinstance(raw_conds, list) or not (1 <= len(raw_conds) <= 3):
            raise ValueError("入场条件数量需在 1~3 条之间")
        conditions = [_normalize_tpsl_condition(c) for c in raw_conds]
        if not any(c["type"] in _DIRECTIONAL_CONDS for c in conditions):
            raise ValueError("至少需要包含 1 个方向性入场条件（不能只放 ER 过滤条件）")

        sl_mode = str(raw.get("sl_mode", "atr")).strip().lower()
        if sl_mode not in ("atr", "price_pct", "roi_pct"):
            raise ValueError("止损模式必须为 atr、price_pct 或 roi_pct")
        sl_value = float(raw.get("sl_value", 2.0))
        if sl_mode == "atr" and not (0.3 <= sl_value <= 15.0):
            raise ValueError("ATR 止损倍数需在 0.3~15.0 之间")
        if sl_mode == "price_pct" and not (0.2 <= sl_value <= 50.0):
            raise ValueError("固定价格止损百分比需在 0.2%~50% 之间")
        if sl_mode == "roi_pct" and not (1.0 <= sl_value <= 95.0):
            raise ValueError("保证金 ROI 止损百分比需在 1%~95% 之间")

        tp_mode = str(raw.get("tp_mode", "rr")).strip().lower()
        if tp_mode not in ("rr", "price_pct", "roi_pct", "atr_trail", "bb_mid"):
            raise ValueError("止盈模式不合法")

        tp_tiers: list[dict[str, float]] = []
        if tp_mode in ("rr", "price_pct", "roi_pct"):
            raw_tiers = raw.get("tp_tiers")
            if not isinstance(raw_tiers, list) or not (1 <= len(raw_tiers) <= 3):
                raise ValueError("分批止盈档位数量需在 1~3 档之间")
            prev_target = 0.0
            total_pct = 0.0
            for idx, item in enumerate(raw_tiers, start=1):
                if not isinstance(item, dict):
                    raise ValueError(f"第 {idx} 档止盈格式错误")
                tgt = float(item.get("target", 0.0))
                pct = float(item.get("close_pct", 0.0))
                if tgt <= 0.0:
                    raise ValueError(f"第 {idx} 档止盈目标必须大于 0")
                if tgt <= prev_target:
                    raise ValueError("多档分批止盈目标必须严格递增")
                if not (10.0 <= pct <= 100.0):
                    raise ValueError(f"第 {idx} 档平仓比例需在 10%~100% 之间")
                total_pct += pct
                prev_target = tgt
                tp_tiers.append({"target": round(tgt, 4), "close_pct": round(pct, 2)})
            if total_pct > 100.0 + 1e-6:
                raise ValueError(f"分批平仓比例总和 ({total_pct:.1f}%) 不能超过 100%")
        else:
            tp_tiers = [{"target": 2.0, "close_pct": 100.0}]

        breakeven_after_tp1 = bool(raw.get("breakeven_after_tp1", True))
        trail_after_tp1 = bool(raw.get("trail_after_tp1", False))
        trail_atr_mult = float(raw.get("trail_atr_mult", 2.5))
        if not (0.5 <= trail_atr_mult <= 15.0):
            raise ValueError("移动止盈 ATR 倍数需在 0.5~15.0 之间")

        atr_period = int(raw.get("atr_period", 14))
        if not (5 <= atr_period <= 100):
            raise ValueError("ATR 周期需在 5~100 之间")

        reverse_on_signal = bool(raw.get("reverse_on_signal", False))
        exit_on_regime_flip = bool(raw.get("exit_on_regime_flip", False))
        cooldown_bars = int(raw.get("cooldown_bars", 1))
        if not (0 <= cooldown_bars <= 100):
            raise ValueError("冷却 K 线数需在 0~100 之间")
        max_hold_bars = int(raw.get("max_hold_bars", 0))
        if not (0 <= max_hold_bars <= 500):
            raise ValueError("最大持仓 K 线数需在 0~500 之间")

        sizing_mode = str(raw.get("sizing_mode", "risk_pct")).strip().lower()
        if sizing_mode not in ("risk_pct", "margin_pct"):
            raise ValueError("仓位方式必须为 risk_pct 或 margin_pct")
        risk_per_trade = float(raw.get("risk_per_trade", 0.012))
        if not (0.001 <= risk_per_trade <= 0.15):
            raise ValueError("单笔风险占比需在 0.1%~15% (0.001~0.15) 之间")
        margin_fraction = float(raw.get("margin_fraction", 0.30))
        if not (0.05 <= margin_fraction <= 1.0):
            raise ValueError("固定保证金占比需在 5%~100% (0.05~1.0) 之间")
        max_leverage = float(raw.get("max_leverage", 1.5))
        if not (0.1 <= max_leverage <= 100.0):
            raise ValueError("名义杠杆上限需在 0.1~100.0 之间")

        return {
            "direction": direction,
            "conditions": conditions,
            "sl_mode": sl_mode,
            "sl_value": round(sl_value, 4),
            "tp_mode": tp_mode,
            "tp_tiers": tp_tiers,
            "breakeven_after_tp1": breakeven_after_tp1,
            "trail_after_tp1": trail_after_tp1,
            "trail_atr_mult": round(trail_atr_mult, 3),
            "atr_period": atr_period,
            "reverse_on_signal": reverse_on_signal,
            "exit_on_regime_flip": exit_on_regime_flip,
            "cooldown_bars": cooldown_bars,
            "max_hold_bars": max_hold_bars,
            "sizing_mode": sizing_mode,
            "risk_per_trade": round(risk_per_trade, 5),
            "margin_fraction": round(margin_fraction, 4),
            "max_leverage": round(max_leverage, 3),
        }

    # custom_grid
    direction_mode = str(raw.get("direction_mode", "ema_auto")).strip().lower()
    if direction_mode not in ("ema_auto", "long_only", "short_only"):
        raise ValueError("网格方向模式必须为 ema_auto、long_only 或 short_only")

    step_mode = str(raw.get("step_mode", "atr")).strip().lower()
    if step_mode not in ("atr", "fixed"):
        raise ValueError("格距模式必须为 atr 或 fixed")

    fixed_step_pct = float(raw.get("fixed_step_pct", 0.015))
    if not (0.003 <= fixed_step_pct <= 0.20):
        raise ValueError("固定格距需在 0.3%~20% (0.003~0.20) 之间")

    levels = int(raw.get("levels", 5))
    if not (2 <= levels <= 20):
        raise ValueError("网格层数需在 2~20 之间")

    max_leverage = float(raw.get("max_leverage", 1.5))
    if not (0.1 <= max_leverage <= 100.0):
        raise ValueError("满网名义杠杆上限需在 0.1~100.0 之间")

    atr_mult = float(raw.get("atr_mult", 1.2))
    if not (0.2 <= atr_mult <= 6.0):
        raise ValueError("ATR 格距倍数需在 0.2~6.0 之间")

    step_min_pct = float(raw.get("step_min_pct", 0.012))
    step_max_pct = float(raw.get("step_max_pct", 0.035))
    if not (0.002 <= step_min_pct <= 0.20):
        raise ValueError("最小格距需在 0.2%~20% (0.002~0.20) 之间")
    if not (step_min_pct <= step_max_pct <= 0.50):
        raise ValueError("最大格距必须大于等于最小格距且不超过 50%")

    ema_period = int(raw.get("ema_period", 200))
    if not (10 <= ema_period <= 400):
        raise ValueError("趋势均线 EMA 周期需在 10~400 之间")

    atr_period = int(raw.get("atr_period", 24))
    if not (5 <= atr_period <= 100):
        raise ValueError("ATR 周期需在 5~100 之间")

    er_period = int(raw.get("er_period", 24))
    if not (5 <= er_period <= 100):
        raise ValueError("ER 周期需在 5~100 之间")

    er_pause_threshold = float(raw.get("er_pause_threshold", 0.35))
    if not (0.05 <= er_pause_threshold <= 1.0):
        raise ValueError("ER 强趋势暂停阈值需在 0.05~1.0 之间 (1.0=关闭)")

    stop_extra_levels = float(raw.get("stop_extra_levels", 1.5))
    if not (0.5 <= stop_extra_levels <= 6.0):
        raise ValueError("破位止损外延格数需在 0.5~6.0 之间")

    cooldown_bars = int(raw.get("cooldown_bars", 4))
    if not (0 <= cooldown_bars <= 100):
        raise ValueError("重置冷却 K 线数需在 0~100 之间")

    return {
        "direction_mode": direction_mode,
        "step_mode": step_mode,
        "fixed_step_pct": round(fixed_step_pct, 5),
        "levels": levels,
        "max_leverage": round(max_leverage, 3),
        "atr_mult": round(atr_mult, 3),
        "step_min_pct": round(step_min_pct, 5),
        "step_max_pct": round(step_max_pct, 5),
        "ema_period": ema_period,
        "atr_period": atr_period,
        "er_period": er_period,
        "er_pause_threshold": round(er_pause_threshold, 3),
        "stop_extra_levels": round(stop_extra_levels, 2),
        "cooldown_bars": cooldown_bars,
    }


def summarize_definition(engine_type: str, definition: dict[str, Any]) -> str:
    """Build a concise human-readable Chinese rule summary for UI cards."""
    if engine_type == "custom_grid":
        dir_map = {"ema_auto": "顺EMA自动", "long_only": "仅做多网格", "short_only": "仅做空网格"}
        d_txt = dir_map.get(str(definition.get("direction_mode", "ema_auto")), "顺EMA自动")
        lv = int(definition.get("levels", 5))
        if definition.get("step_mode") == "fixed":
            step_txt = f"固定格距 {float(definition.get('fixed_step_pct', 0.015)) * 100:.2f}%"
        else:
            step_txt = f"{float(definition.get('atr_mult', 1.2)):g}×ATR 动态格距"
        er_p = float(definition.get("er_pause_threshold", 0.35))
        er_txt = "ER暂停关闭" if er_p >= 0.999 else f"ER≥{er_p:.2f}暂停"
        return f"{d_txt} · {lv}层 · {step_txt} · {er_txt}"

    dir_map = {"both": "多空双向", "long_only": "仅做多", "short_only": "仅做空"}
    d_txt = dir_map.get(str(definition.get("direction", "both")), "多空双向")
    cond_parts: list[str] = []
    for c in definition.get("conditions") or []:
        ct = c.get("type")
        if ct == "ema_cross":
            cond_parts.append(f"EMA({c.get('fast_period')}/{c.get('slow_period')})交叉")
        elif ct == "price_ema":
            cond_parts.append(f"顺EMA({c.get('period')})")
        elif ct == "rsi":
            cond_parts.append(f"RSI({c.get('period')} {c.get('oversold')}/{c.get('overbought')})")
        elif ct == "bollinger":
            m_txt = "突破" if c.get("mode") == "breakout" else "回归"
            cond_parts.append(f"布林({c.get('period')},{c.get('std_mult')}σ){m_txt}")
        elif ct == "donchian":
            cond_parts.append(f"唐奇安({c.get('period')})")
        elif ct == "htf_ema_regime":
            cond_parts.append(
                f"高周期{c.get('htf_tf', '1D')} EMA({c.get('fast_period')}/{c.get('slow_period')})宏观过滤"
            )
        elif ct == "neural_momentum":
            mode_txt = "回调再入" if c.get("entry_mode") == "pullback_resume" else "过0轴"
            mtf_txt = f"+{c.get('htf_tf', '1D')}MTF" if c.get("use_mtf", True) else ""
            cond_parts.append(
                f"神经动量({c.get('short_len')}/{c.get('long_len')}/{c.get('signal_len')}, {mode_txt}{mtf_txt})"
            )
        elif ct == "fractal_alligator":
            strict_map = {"high": "高过滤", "medium": "中过滤", "no": "无过滤"}
            s_txt = strict_map.get(str(c.get("strict_fractal", "high")).lower(), "高过滤")
            trig_txt = "影线" if c.get("fractal_trigger") == "high_low" else "收盘"
            mouth_txt = "+张口" if c.get("require_mouth_open") else ""
            mvl = float(c.get("min_vol_level", 40.0) or 0.0)
            vol_txt = f"+放量≥{mvl:g}" if mvl > 0 else ""
            cond_parts.append(f"鳄鱼碎形({s_txt}/{trig_txt}{mouth_txt}{vol_txt})")
        elif ct == "er_filter":
            m_txt = "趋势" if c.get("mode") == "trend" else "震荡"
            cond_parts.append(f"ER({c.get('period')}) {m_txt}≥{c.get('threshold')}" if c.get("mode") == "trend" else f"ER({c.get('period')})≤{c.get('threshold')}")
    cond_txt = " 且 ".join(cond_parts) or "信号入场"

    sl_m = definition.get("sl_mode", "atr")
    sl_v = float(definition.get("sl_value", 2.0))
    sl_txt = (
        f"止损 {sl_v:g}×ATR"
        if sl_m == "atr"
        else (f"止损 -{sl_v:g}%价差" if sl_m == "price_pct" else f"止损 -{sl_v:g}%ROI")
    )

    tp_m = definition.get("tp_mode", "rr")
    if tp_m == "atr_trail":
        tp_txt = f"ATR移动止盈({float(definition.get('trail_atr_mult', 2.5)):g}×)"
    elif tp_m == "bb_mid":
        tp_txt = "回归布林中轨止盈"
    else:
        unit = "R" if tp_m == "rr" else ("%价差" if tp_m == "price_pct" else "%ROI")
        tiers = definition.get("tp_tiers") or []
        tier_str = " → ".join(f"{float(t['target']):g}{unit}平{float(t['close_pct']):g}%" for t in tiers)
        tp_txt = f"分批止盈: {tier_str}" if len(tiers) > 1 else f"止盈 {tier_str}"
        if definition.get("breakeven_after_tp1") and len(tiers) > 1:
            tp_txt += "(TP1移保本)"

    summary = f"{d_txt} · {cond_txt} · {sl_txt} · {tp_txt}"
    if definition.get("exit_on_regime_flip"):
        summary += " · 宏观反转平仓"
    return summary


@dataclass
class CustomStrategyRecord:
    """Persisted user-defined custom strategy."""

    strategy_id: str
    user_id: int
    name: str
    description: str
    engine_type: str
    schema_version: int
    default_timeframe: str
    definition: dict[str, Any]
    created_at: str
    updated_at: str

    def summary(self) -> str:
        return summarize_definition(self.engine_type, self.definition)

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_id": self.strategy_id,
            "user_id": int(self.user_id),
            "name": self.name,
            "description": self.description,
            "engine_type": self.engine_type,
            "schema_version": int(self.schema_version),
            "default_timeframe": self.default_timeframe,
            "definition": dict(self.definition),
            "summary": self.summary(),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def _row_to_strategy(row: sqlite3.Row) -> CustomStrategyRecord:
    raw_def = json.loads(str(row["definition_json"] or "{}"))
    return CustomStrategyRecord(
        strategy_id=str(row["strategy_id"]),
        user_id=int(row["user_id"]),
        name=str(row["name"]),
        description=str(row["description"] or ""),
        engine_type=str(row["engine_type"]),
        schema_version=int(row["schema_version"] or 1),
        default_timeframe=str(row["default_timeframe"] or "1H"),
        definition=raw_def if isinstance(raw_def, dict) else {},
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


class CustomStrategiesDB:
    """Thread- and multi-process-safe SQLite store (WAL mode) for custom strategies."""

    def __init__(self, db_path: Path = DEFAULT_FILLS_DB_PATH) -> None:
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def _session(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            if conn.in_transaction:
                conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        with self._session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS custom_strategies (
                    strategy_id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    engine_type TEXT NOT NULL,
                    schema_version INTEGER NOT NULL DEFAULT 1,
                    default_timeframe TEXT NOT NULL DEFAULT '1H',
                    definition_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_custom_strategies_user
                ON custom_strategies(user_id, updated_at DESC);
                """
            )

    def list_by_user(self, user_id: int) -> list[CustomStrategyRecord]:
        self.init_db()
        with self._session() as conn:
            rows = conn.execute(
                "SELECT * FROM custom_strategies WHERE user_id = ? ORDER BY updated_at DESC, strategy_id DESC;",
                (int(user_id),),
            ).fetchall()
            return [_row_to_strategy(r) for r in rows]

    def get_by_id(self, strategy_id: str) -> CustomStrategyRecord | None:
        clean_id = (strategy_id or "").strip()
        if not clean_id:
            return None
        self.init_db()
        with self._session() as conn:
            row = conn.execute(
                "SELECT * FROM custom_strategies WHERE strategy_id = ?;",
                (clean_id,),
            ).fetchone()
            return _row_to_strategy(row) if row is not None else None

    def create(
        self,
        user_id: int,
        name: str,
        description: str,
        engine_type: str,
        default_timeframe: str,
        definition: dict[str, Any],
    ) -> CustomStrategyRecord:
        clean_name = (name or "").strip()[:64]
        if not clean_name:
            raise ValueError("策略名称不能为空")
        clean_desc = (description or "").strip()[:200]
        clean_tf = normalize_strategy_timeframe(default_timeframe)
        norm_def = normalize_definition(engine_type, definition)
        sid = f"cust_u{int(user_id)}_{secrets.token_hex(4)}"
        now_iso = _utc_now_iso()

        self.init_db()
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO custom_strategies (
                    strategy_id, user_id, name, description, engine_type,
                    schema_version, default_timeframe, definition_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?);
                """,
                (
                    sid,
                    int(user_id),
                    clean_name,
                    clean_desc,
                    engine_type.strip().lower(),
                    clean_tf,
                    json.dumps(norm_def, ensure_ascii=False),
                    now_iso,
                    now_iso,
                ),
            )
            row = conn.execute("SELECT * FROM custom_strategies WHERE strategy_id = ?;", (sid,)).fetchone()
            return _row_to_strategy(row)

    def update(
        self,
        strategy_id: str,
        user_id: int,
        *,
        name: str | None = None,
        description: str | None = None,
        default_timeframe: str | None = None,
        definition: dict[str, Any] | None = None,
    ) -> CustomStrategyRecord:
        self.init_db()
        with self._session() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT * FROM custom_strategies WHERE strategy_id = ? AND user_id = ?;",
                (strategy_id.strip(), int(user_id)),
            ).fetchone()
            if row is None:
                conn.rollback()
                raise KeyError(f"未找到自定义策略: {strategy_id}")

            existing = _row_to_strategy(row)
            next_name = (name.strip()[:64] if name is not None else existing.name)
            if not next_name:
                conn.rollback()
                raise ValueError("策略名称不能为空")
            next_desc = description.strip()[:200] if description is not None else existing.description
            next_tf = (
                normalize_strategy_timeframe(default_timeframe)
                if default_timeframe is not None
                else existing.default_timeframe
            )
            next_def = (
                normalize_definition(existing.engine_type, definition)
                if definition is not None
                else existing.definition
            )
            now_iso = _utc_now_iso()
            conn.execute(
                """
                UPDATE custom_strategies
                SET name = ?, description = ?, default_timeframe = ?, definition_json = ?, updated_at = ?
                WHERE strategy_id = ? AND user_id = ?;
                """,
                (
                    next_name,
                    next_desc,
                    next_tf,
                    json.dumps(next_def, ensure_ascii=False),
                    now_iso,
                    existing.strategy_id,
                    int(user_id),
                ),
            )
            updated = conn.execute(
                "SELECT * FROM custom_strategies WHERE strategy_id = ?;",
                (existing.strategy_id,),
            ).fetchone()
            return _row_to_strategy(updated)

    def clone(self, strategy_id: str, user_id: int, new_name: str | None = None) -> CustomStrategyRecord:
        src = self.get_by_id(strategy_id)
        if src is None or src.user_id != int(user_id):
            raise KeyError(f"未找到自定义策略: {strategy_id}")
        target_name = (new_name or f"{src.name} (副本)").strip()[:64]
        return self.create(
            user_id=int(user_id),
            name=target_name,
            description=src.description,
            engine_type=src.engine_type,
            default_timeframe=src.default_timeframe,
            definition=src.definition,
        )

    def delete(self, strategy_id: str, user_id: int) -> None:
        self.init_db()
        with self._session() as conn:
            cur = conn.execute(
                "DELETE FROM custom_strategies WHERE strategy_id = ? AND user_id = ?;",
                (strategy_id.strip(), int(user_id)),
            )
            if cur.rowcount == 0:
                raise KeyError(f"未找到自定义策略: {strategy_id}")
