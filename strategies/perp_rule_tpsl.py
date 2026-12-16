"""Rule-based perpetual futures strategy with 1-3 AND entry conditions, Stop-Loss, and Partial Take-Profit."""

from __future__ import annotations

from collections import deque
import json
import math
from typing import Any

from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.events import OrderFilled

from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.base import floor_order_qty


_HTF_TO_SECONDS = {"1H": 3600, "4H": 14400, "1D": 86400}
_HTF_TO_SPEC = {
    "1H": "1-HOUR-LAST-EXTERNAL",
    "4H": "4-HOUR-LAST-EXTERNAL",
    "1D": "1-DAY-LAST-EXTERNAL",
}


def _compute_ema_series(values: list[float], period: int) -> list[float]:
    if not values or period <= 1:
        return list(values)
    alpha = 2.0 / (period + 1.0)
    if len(values) >= period:
        seed = sum(values[:period]) / period
        out = [values[0]] * (period - 1) + [seed]
        ema = seed
        for v in values[period:]:
            ema = alpha * v + (1.0 - alpha) * ema
            out.append(ema)
        return out
    ema = values[0]
    out = [ema]
    for v in values[1:]:
        ema = alpha * v + (1.0 - alpha) * ema
        out.append(ema)
    return out


def _compute_ema_adjust_false(values: list[float], period: int) -> list[float]:
    """Compute EMA matching pandas ewm(span=period, adjust=False).mean()."""
    if not values or period <= 1:
        return list(values)
    alpha = 2.0 / (period + 1.0)
    ema = values[0]
    out = [ema]
    for v in values[1:]:
        ema = alpha * v + (1.0 - alpha) * ema
        out.append(ema)
    return out


def _compute_wilder_atr(bars: list[tuple[float, ...]], period: int) -> float | None:
    if len(bars) < period + 1 or period <= 0:
        return None
    cap = period * 8 + 2
    if len(bars) > cap:
        bars = bars[-cap:]
    tr_sum = 0.0
    prev_c = bars[0][-1]
    for i in range(1, period + 1):
        b = bars[i]
        h, l, c = b[-3], b[-2], b[-1]
        d1 = h - l
        d2 = h - prev_c
        if d2 < 0.0:
            d2 = -d2
        d3 = l - prev_c
        if d3 < 0.0:
            d3 = -d3
        tr_sum += d1 if d1 >= d2 and d1 >= d3 else (d2 if d2 >= d3 else d3)
        prev_c = c
    atr = tr_sum / period
    p_minus_1 = period - 1
    for i in range(period + 1, len(bars)):
        b = bars[i]
        h, l, c = b[-3], b[-2], b[-1]
        d1 = h - l
        d2 = h - prev_c
        if d2 < 0.0:
            d2 = -d2
        d3 = l - prev_c
        if d3 < 0.0:
            d3 = -d3
        tr = d1 if d1 >= d2 and d1 >= d3 else (d2 if d2 >= d3 else d3)
        atr = ((atr * p_minus_1) + tr) / period
        prev_c = c
    return atr


def _compute_wilder_atr_series(bars: list[tuple[float, ...]], period: int) -> list[float]:
    """Compute full ATR series matching pandas tr.ewm(alpha=1/period, adjust=False).mean()."""
    if not bars:
        return []
    alpha = 1.0 / max(1, period)
    tr0 = max(0.0, bars[0][-3] - bars[0][-2])
    atr = tr0
    out = [atr]
    for i in range(1, len(bars)):
        h = bars[i][-3]
        l = bars[i][-2]
        prev_c = bars[i - 1][-1]
        tr = max(h - l, abs(h - prev_c), abs(l - prev_c))
        atr = alpha * tr + (1.0 - alpha) * atr
        out.append(atr)
    return out


def _resample_closed_htf_bars(
    bars: list[tuple[int, float, float, float, float]],
    htf_tf: str,
    bar_period_ns: int,
    ts_is_open: bool,
    cutoff_close_ns: int | None = None,
) -> list[tuple[int, float, float, float, float]]:
    """Aggregate bars into strictly closed higher-timeframe bars (no look-ahead)."""
    if not bars:
        return []
    htf_sec = _HTF_TO_SECONDS.get(htf_tf.upper(), 86400)
    htf_ns = htf_sec * 1_000_000_000
    if htf_ns <= bar_period_ns:
        return list(bars)

    now_close_ns = (
        cutoff_close_ns
        if cutoff_close_ns is not None
        else ((bars[-1][0] + bar_period_ns) if ts_is_open else bars[-1][0])
    )
    buckets: dict[int, list[float]] = {}
    for ts_ns, o, h, l, c in bars:
        bar_open_ns = ts_ns if ts_is_open else (ts_ns - bar_period_ns)
        bar_close_ns = (ts_ns + bar_period_ns) if ts_is_open else ts_ns
        if bar_close_ns > now_close_ns:
            continue
        b_idx = bar_open_ns // htf_ns
        agg = buckets.get(b_idx)
        if agg is None:
            buckets[b_idx] = [o, h, l, c]
        else:
            if h > agg[1]:
                agg[1] = h
            if l < agg[2]:
                agg[2] = l
            agg[3] = c

    out: list[tuple[int, float, float, float, float]] = []
    for b_idx in sorted(buckets):
        bucket_close_ns = (b_idx + 1) * htf_ns
        if bucket_close_ns <= now_close_ns:
            o, h, l, c = buckets[b_idx]
            ts_out = (b_idx * htf_ns) if ts_is_open else bucket_close_ns
            out.append((ts_out, o, h, l, c))
    return out


def _compute_neural_score_series(
    bars: list[tuple[float, ...]],
    short_len: int,
    long_len: int,
    signal_len: int,
    w_cross: float,
    w_trend: float,
    w_accel: float,
) -> list[float]:
    """Compute smoothed neural momentum score series matching NeuralMomentumV2."""
    if not bars:
        return []
    closes = [b[-1] for b in bars]
    ema_s = _compute_ema_adjust_false(closes, short_len)
    ema_l = _compute_ema_adjust_false(closes, long_len)
    atr14 = _compute_wilder_atr_series(bars, 14)

    raw_scores: list[float] = []
    for i in range(len(bars)):
        diff_i = ema_s[i] - ema_l[i]
        prev_diff = (ema_s[i - 1] - ema_l[i - 1]) if i > 0 else diff_i
        accel_i = (diff_i - prev_diff) if i > 0 else 0.0

        cross_up = (i > 0) and (ema_s[i] > ema_l[i]) and (ema_s[i - 1] <= ema_l[i - 1])
        cross_down = (i > 0) and (ema_s[i] < ema_l[i]) and (ema_s[i - 1] >= ema_l[i - 1])
        if cross_up:
            s_cross = w_cross
        elif cross_down:
            s_cross = -w_cross
        else:
            s_cross = (w_cross * 0.5) if diff_i > 0.0 else (-w_cross * 0.5)

        norm_diff = max(-1.0, min(1.0, diff_i / (atr14[i] + 1e-10)))
        s_trend = norm_diff * w_trend
        s_accel = w_accel if accel_i > 0.0 else (-w_accel if accel_i < 0.0 else 0.0)
        raw_scores.append(s_cross + s_trend + s_accel)

    return _compute_ema_adjust_false(raw_scores, signal_len)


def _compute_wilder_rsi(closes: list[float], period: int) -> float | None:
    if len(closes) < period + 1 or period <= 0:
        return None
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(diff if diff > 0.0 else 0.0)
        losses.append(-diff if diff < 0.0 else 0.0)
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for g, l in zip(gains[period:], losses[period:]):
        avg_gain = ((avg_gain * (period - 1)) + g) / period
        avg_loss = ((avg_loss * (period - 1)) + l) / period
    if avg_loss <= 1e-12:
        return 100.0 if avg_gain > 0.0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def _compute_bollinger(closes: list[float], period: int, std_mult: float) -> tuple[float, float, float] | None:
    if len(closes) < period or period < 2:
        return None
    win = closes[-period:]
    mid = sum(win) / period
    var = sum((x - mid) ** 2 for x in win) / period
    std = math.sqrt(max(0.0, var))
    return mid + std_mult * std, mid, mid - std_mult * std


def _compute_er(closes: list[float], period: int) -> float | None:
    if len(closes) < period + 1 or period <= 0:
        return None
    net = abs(closes[-1] - closes[-1 - period])
    path = 0.0
    start_idx = len(closes) - period
    for i in range(start_idx, len(closes)):
        path += abs(closes[i] - closes[i - 1])
    if path <= 1e-12:
        return 0.0
    return min(1.0, max(0.0, net / path))


def _compute_smma_series(values: list[float], period: int) -> list[float]:
    """Pine Script SMMA / RMA: ewm(alpha=1/period, adjust=False)."""
    if not values:
        return []
    alpha = 1.0 / float(max(1, period))
    one_minus = 1.0 - alpha
    out = [values[0]]
    cur = values[0]
    for v in values[1:]:
        cur = alpha * v + one_minus * cur
        out.append(cur)
    return out


def _fmt_px(px: float) -> str:
    val = abs(float(px))
    if val >= 1000.0:
        return f"{px:.1f}"
    if val >= 10.0:
        return f"{px:.2f}"
    return f"{px:.4f}"


def _eval_fractal_alligator_signal(
    bars: list[tuple[int, float, float, float, float]],
    volumes: list[float],
    cond: dict[str, Any],
    return_detail: bool = False,
) -> str | tuple[str, str]:
    """Evaluate non-repainting AFDSA flat-top fractal breakout + Alligator + volumeLevel."""
    n_bars = len(bars)
    if n_bars < 15 or len(volumes) < n_bars:
        return ("NONE", "碎形预热中") if return_detail else "NONE"

    strict = str(cond.get("strict_fractal", "high")).lower()
    trigger = str(cond.get("fractal_trigger", "close")).lower()
    require_mouth = bool(cond.get("require_mouth_open", False))
    min_vol_level = float(cond.get("min_vol_level", 40.0))
    vol_lookback = max(20, int(cond.get("vol_lookback", 141)))

    if min_vol_level > 0.0 and n_bars < vol_lookback:
        return ("NONE", f"量能样本不足({n_bars}/{vol_lookback})") if return_detail else "NONE"
    vol_level = 0.0
    if min_vol_level > 0.0:
        med_vol = sum(volumes[-vol_lookback:]) / float(vol_lookback)
        cur_vol = volumes[-1]
        vol_level = (100.0 - med_vol * 100.0 / cur_vol) if (med_vol > 0.0 and cur_vol > med_vol) else 0.0
        if not return_detail and vol_level < min_vol_level:
            return "NONE"
    win_cap = max(350, vol_lookback + 150)
    if n_bars > win_cap:
        bars = bars[-win_cap:]
        volumes = volumes[-win_cap:]
        n_bars = len(bars)

    highs = [b[2] for b in bars]
    lows = [b[3] for b in bars]
    closes = [b[4] for b in bars]
    hl2 = [(h + l) * 0.5 for h, l in zip(highs, lows)]

    jaw_raw = _compute_smma_series(hl2, 13)
    teeth_raw = _compute_smma_series(hl2, 8)
    lips_raw = _compute_smma_series(hl2, 5)
    jaw_s: list[float | None] = [jaw_raw[i - 8] if i >= 8 else None for i in range(n_bars)]
    teeth_s: list[float | None] = [teeth_raw[i - 5] if i >= 5 else None for i in range(n_bars)]
    lips_s: list[float | None] = [lips_raw[i - 3] if i >= 3 else None for i in range(n_bars)]

    valid_up = [False] * n_bars
    valid_dn = [False] * n_bars
    for k in range(4, n_bars):
        c_idx = k - 2
        h_n = highs[c_idx]
        if highs[k - 1] < h_n and highs[k] < h_n:
            up_flat = False
            for eq_cnt in range(5):
                if k < 4 + eq_cnt:
                    break
                if eq_cnt > 0 and highs[k - 2 - eq_cnt] > h_n:
                    break
                if highs[k - 3 - eq_cnt] < h_n and highs[k - 4 - eq_cnt] < h_n:
                    up_flat = True
                    break
            if up_flat:
                if strict == "high":
                    l_v, t_v, j_v = lips_s[c_idx], teeth_s[c_idx], jaw_s[c_idx]
                    if l_v is not None and t_v is not None and j_v is not None and h_n > l_v and h_n > t_v and h_n > j_v:
                        valid_up[k] = True
                elif strict == "medium":
                    t_v = teeth_s[c_idx]
                    if t_v is not None and h_n > t_v:
                        valid_up[k] = True
                else:
                    valid_up[k] = True

        l_n = lows[c_idx]
        if lows[k - 1] > l_n and lows[k] > l_n:
            dn_flat = False
            for eq_cnt in range(5):
                if k < 4 + eq_cnt:
                    break
                if eq_cnt > 0 and lows[k - 2 - eq_cnt] < l_n:
                    break
                if lows[k - 3 - eq_cnt] > l_n and lows[k - 4 - eq_cnt] > l_n:
                    dn_flat = True
                    break
            if dn_flat:
                if strict == "high":
                    l_v, t_v, j_v = lips_s[c_idx], teeth_s[c_idx], jaw_s[c_idx]
                    if l_v is not None and t_v is not None and j_v is not None and l_n < l_v and l_n < t_v and l_n < j_v:
                        valid_dn[k] = True
                elif strict == "medium":
                    t_v = teeth_s[c_idx]
                    if t_v is not None and l_n < t_v:
                        valid_dn[k] = True
                else:
                    valid_dn[k] = True

    last_up = 0.0
    last_dn = 0.0
    trig_up_px = 0.0
    trig_dn_px = 0.0
    trig_long = False
    trig_short = False
    use_hl = trigger == "high_low"
    for idx in range(1, n_bars):
        k = idx - 1
        if k >= 4:
            if valid_up[k]:
                last_up = highs[k - 2]
            if valid_dn[k]:
                last_dn = lows[k - 2]

        px_hi_prev = highs[idx - 1] if use_hl else closes[idx - 1]
        px_hi_curr = highs[idx] if use_hl else closes[idx]
        px_lo_prev = lows[idx - 1] if use_hl else closes[idx - 1]
        px_lo_curr = lows[idx] if use_hl else closes[idx]

        if last_up > 0.0 and px_hi_prev <= last_up < px_hi_curr:
            if idx == n_bars - 1:
                trig_long = True
                trig_up_px = last_up
            last_up = 0.0

        if last_dn > 0.0 and px_lo_prev >= last_dn > px_lo_curr:
            if idx == n_bars - 1:
                trig_short = True
                trig_dn_px = last_dn
            last_dn = 0.0

    vol_ok = min_vol_level <= 0.0 or vol_level >= min_vol_level
    vol_tag = f"量{vol_level:.0f}/{min_vol_level:.0f}" if min_vol_level > 0.0 else ""

    if not trig_long and not trig_short:
        if not return_detail:
            return "NONE"
        up_s = _fmt_px(last_up) if last_up > 0.0 else "-"
        dn_s = _fmt_px(last_dn) if last_dn > 0.0 else "-"
        wait_txt = f"待破碎形 上{up_s}/下{dn_s}"
        if vol_tag:
            wait_txt += f" · {'✓' if vol_ok else '✗'}{vol_tag}"
        return "NONE", wait_txt

    if require_mouth:
        l_now, t_now, j_now = lips_s[-1], teeth_s[-1], jaw_s[-1]
        c_now = closes[-1]
        if l_now is None or t_now is None or j_now is None:
            return ("NONE", "鳄鱼均线预热中") if return_detail else "NONE"
        if trig_long and not (l_now > t_now > j_now and c_now > l_now):
            trig_long = False
        if trig_short and not (l_now < t_now < j_now and c_now < l_now):
            trig_short = False
        if not trig_long and not trig_short:
            return ("NONE", "突破碎形但鳄鱼未张口") if return_detail else "NONE"

    if not vol_ok:
        if trig_long:
            return "NONE", f"上破{_fmt_px(trig_up_px)}但量能不足({vol_level:.0f}<{min_vol_level:.0f})"
        return "NONE", f"下破{_fmt_px(trig_dn_px)}但量能不足({vol_level:.0f}<{min_vol_level:.0f})"

    if trig_long:
        if not return_detail:
            return "LONG"
        v_txt = f"(量{vol_level:.0f}≥{min_vol_level:.0f})" if min_vol_level > 0.0 else ""
        return "LONG", f"突破上碎形 {_fmt_px(trig_up_px)}{v_txt}"
    if trig_short:
        if not return_detail:
            return "SHORT"
        v_txt = f"(量{vol_level:.0f}≥{min_vol_level:.0f})" if min_vol_level > 0.0 else ""
        return "SHORT", f"跌破下碎形 {_fmt_px(trig_dn_px)}{v_txt}"
    return ("NONE", "待触发碎形") if return_detail else "NONE"


class PerpRuleTPSLConfig(BasePodStrategyConfig, kw_only=True, frozen=True):
    """Configuration for :class:`PerpRuleTPSL`."""

    definition_json: str = "{}"
    leverage: float = 3.0
    max_leverage: float = 1.5


class PerpRuleTPSL(BasePodStrategy):
    """Composable rule engine strategy supporting 1-3 AND conditions, Stop-Loss, and Partial Take-Profit."""

    def __init__(self, config: PerpRuleTPSLConfig) -> None:
        super().__init__(config)
        raw = json.loads(config.definition_json or "{}")
        self._def: dict[str, Any] = raw if isinstance(raw, dict) else {}
        self._direction_mode: str = str(self._def.get("direction", "both"))
        self._conditions: list[dict[str, Any]] = list(self._def.get("conditions") or [])
        self._sl_mode: str = str(self._def.get("sl_mode", "atr"))
        self._sl_value: float = float(self._def.get("sl_value", 2.0))
        self._tp_mode: str = str(self._def.get("tp_mode", "rr"))
        self._tp_tiers: list[dict[str, Any]] = list(self._def.get("tp_tiers") or [])
        self._breakeven_after_tp1: bool = bool(self._def.get("breakeven_after_tp1", True))
        self._trail_after_tp1: bool = bool(self._def.get("trail_after_tp1", False))
        self._trail_atr_mult: float = float(self._def.get("trail_atr_mult", 2.5))
        self._atr_period: int = max(2, int(self._def.get("atr_period", 14)))
        self._reverse_on_signal: bool = bool(self._def.get("reverse_on_signal", False))
        self._exit_on_regime_flip: bool = bool(self._def.get("exit_on_regime_flip", False))
        self._cooldown_bars: int = max(0, int(self._def.get("cooldown_bars", 1)))
        self._max_hold_bars: int = max(0, int(self._def.get("max_hold_bars", 0)))
        self._sizing_mode: str = str(self._def.get("sizing_mode", "risk_pct"))
        self._risk_per_trade: float = float(self._def.get("risk_per_trade", 0.012))
        self._margin_fraction: float = float(self._def.get("margin_fraction", 0.30))
        self._max_leverage: float = float(
            config.max_leverage if config.max_leverage > 0 else self._def.get("max_leverage", 1.5)
        )
        self._bar_period_ns_val: int = max(1, int(config.bar_type.spec.timedelta.total_seconds())) * 1_000_000_000

        self._min_bars_needed = self._compute_min_bars_needed(
            include_htf=not bool(config.request_historical_bars)
        )
        self._htf_requirements: dict[str, int] = self._compute_htf_requirements()
        hist_maxlen = max(600, self._min_bars_needed + 200)
        self._history: deque[tuple[int, float, float, float, float]] = deque(
            maxlen=hist_maxlen
        )
        self._vol_history: deque[float] = deque(maxlen=hist_maxlen)

        self._pos_dir: int = 0
        self._entry_price: float | None = None
        self._initial_qty: float = 0.0
        self._init_risk_dist: float = 0.0
        self._stop_price: float | None = None
        self._extreme_price: float | None = None
        self._tp_pending = None
        self._tp_request = None
        self._tp_done_qty = [0.0] * len(self._tp_tiers)
        self._tp_hit_flags: list[bool] = [False] * len(self._tp_tiers)
        self._breakeven_armed: bool = False
        self._bars_held: int = 0
        self._cooldown_left: int = 0
        self._pending_entry_risk_dist: float = 0.0
        self._last_fill_reason: str = ""
        self._htf_cache: dict[tuple[str, int], list[tuple[int, float, float, float, float]]] = {}
        self._htf_seed_bars: dict[str, list[tuple[int, float, float, float, float]]] = {}
        self._htf_bar_types: dict[str, BarType] = {}
        self._base_hist_ready: bool = not bool(config.request_historical_bars)
        self._htf_hist_ready: dict[str, bool] = {}

    def _compute_htf_requirements(self) -> dict[str, int]:
        req: dict[str, int] = {}
        for c in self._conditions:
            ct = c.get("type")
            if ct == "htf_ema_regime":
                htf_tf = str(c.get("htf_tf", "1D")).upper()
                htf_sec = _HTF_TO_SECONDS.get(htf_tf)
                if htf_sec and htf_sec * 1_000_000_000 > self._bar_period_ns_val:
                    req[htf_tf] = max(req.get(htf_tf, 0), int(c.get("slow_period", 30)) + 2)
            elif ct == "neural_momentum" and bool(c.get("use_mtf", True)):
                htf_tf = str(c.get("htf_tf", "1D")).upper()
                htf_sec = _HTF_TO_SECONDS.get(htf_tf)
                if htf_sec and htf_sec * 1_000_000_000 > self._bar_period_ns_val:
                    long_len = int(c.get("long_len", 25))
                    req[htf_tf] = max(req.get(htf_tf, 0), max(long_len, 15) + 2)
        return req

    def _get_closed_htf_bars(
        self,
        bars: list[tuple[int, float, float, float, float]],
        htf_tf: str,
    ) -> list[tuple[int, float, float, float, float]]:
        if not bars:
            return []
        htf_tf_u = htf_tf.upper()
        htf_sec = _HTF_TO_SECONDS.get(htf_tf_u, 86400)
        htf_ns = htf_sec * 1_000_000_000
        if htf_ns <= self._bar_period_ns_val:
            return list(bars)
        ts_is_open = bool(self.config.request_historical_bars)
        now_close_ns = (bars[-1][0] + self._bar_period_ns_val) if ts_is_open else bars[-1][0]
        bucket_key = (htf_tf_u, int(now_close_ns // htf_ns))
        cached = self._htf_cache.get(bucket_key)
        if cached is not None:
            return cached
        res = _resample_closed_htf_bars(
            bars,
            htf_tf=htf_tf_u,
            bar_period_ns=self._bar_period_ns_val,
            ts_is_open=ts_is_open,
            cutoff_close_ns=now_close_ns,
        )
        seed = self._htf_seed_bars.get(htf_tf_u)
        if seed and ts_is_open:
            # Exchange-fetched HTF bars give full OHLC for days before base history started;
            # newer closed HTF buckets resampled completely from base bars are appended after seed.
            eligible_seed = [b for b in seed if b[0] + htf_ns <= now_close_ns]
            last_seed_ts = eligible_seed[-1][0] if eligible_seed else -1
            first_bar_open_ns = bars[0][0]
            tail_new = [
                b for b in res
                if b[0] > last_seed_ts and b[0] >= first_bar_open_ns
            ]
            # Promote newly completed closed buckets to seed when evaluating the live bar series
            # so seed continuity survives rolling base deque eviction over long runs.
            if tail_new and len(bars) == len(self._history) and bars[-1][0] == self._history[-1][0]:
                merged_seed = list(seed)
                existing_ts = {b[0] for b in merged_seed}
                for nb in tail_new:
                    if nb[0] not in existing_ts:
                        merged_seed.append(nb)
                if len(merged_seed) > 250:
                    merged_seed = merged_seed[-250:]
                self._htf_seed_bars[htf_tf_u] = merged_seed
            res = eligible_seed + tail_new
        for old_k in [k for k in self._htf_cache if k[0] == htf_tf_u]:
            del self._htf_cache[old_k]
        self._htf_cache[bucket_key] = res
        return res

    def _compute_min_bars_needed(self, include_htf: bool = True) -> int:
        need = self._atr_period + 2
        exec_sec = max(1, int(self._bar_period_ns_val // 1_000_000_000))
        for c in self._conditions:
            ct = c.get("type")
            if ct == "ema_cross":
                need = max(need, int(c.get("slow_period", 26)) + 5)
            elif ct in ("price_ema", "rsi", "bollinger", "donchian", "er_filter"):
                need = max(need, int(c.get("period", 20)) + 5)
            elif ct == "htf_ema_regime":
                if include_htf:
                    htf_sec = _HTF_TO_SECONDS.get(str(c.get("htf_tf", "1D")).upper(), 86400)
                    ratio = max(1, math.ceil(htf_sec / exec_sec))
                    need = max(need, (int(c.get("slow_period", 30)) + 2) * ratio)
            elif ct == "neural_momentum":
                long_len = int(c.get("long_len", 25))
                sig_len = int(c.get("signal_len", 9))
                need = max(need, long_len + sig_len + 5)
                if include_htf and bool(c.get("use_mtf", True)):
                    htf_sec = _HTF_TO_SECONDS.get(str(c.get("htf_tf", "1D")).upper(), 86400)
                    ratio = max(1, math.ceil(htf_sec / exec_sec))
                    need = max(need, (max(long_len, 15) + 2) * ratio)
            elif ct == "fractal_alligator":
                vol_lb = max(20, int(c.get("vol_lookback", 141)))
                min_vl = float(c.get("min_vol_level", 40.0))
                need = max(need, vol_lb if min_vl > 0.0 else 40)
        return need

    def _htf_warmup_missing(
        self,
        bars: list[tuple[int, float, float, float, float]],
    ) -> tuple[str, int, int] | None:
        if not self._htf_requirements:
            return None
        for htf_tf, req_count in self._htf_requirements.items():
            have = len(self._get_closed_htf_bars(bars, htf_tf))
            if have < req_count:
                return (htf_tf, have, req_count)
        return None

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"{self.log_prefix} Instrument not found: {self.config.instrument_id}")
            self.stop()
            return

        self._init_pod_ledger()
        if not self.pod_is_flat():
            vq = self.pod_virtual_qty()
            self._pos_dir = 1 if vq > 0 else -1
            self._initial_qty = abs(vq)
            if self._ledger is not None:
                self._entry_price = self._ledger.entry_price
                self._extreme_price = self._ledger.extreme_price or self._ledger.entry_price
                self._restore_rule_state(self._ledger.rule_state)

        if self.config.request_historical_bars:
            import pandas as pd

            now_ts = self.clock.utc_now()
            start_dt = now_ts - pd.Timedelta(hours=self.config.warmup_lookback_hours)
            self._base_hist_ready = False
            self._htf_bar_types.clear()
            self._htf_hist_ready.clear()
            for htf_tf in self._htf_requirements:
                spec_str = _HTF_TO_SPEC.get(htf_tf)
                if spec_str:
                    self._htf_bar_types[htf_tf] = BarType.from_str(
                        f"{self.config.instrument_id}-{spec_str}"
                    )
                    self._htf_hist_ready[htf_tf] = False

            self.request_bars(
                self.config.bar_type,
                start=start_dt,
                callback=self._on_historical_bars_loaded,
            )
            for htf_tf, htf_bar_type in self._htf_bar_types.items():
                htf_need = self._htf_requirements[htf_tf]
                htf_hours = max(48, math.ceil((htf_need + 15) * _HTF_TO_SECONDS[htf_tf] / 3600))
                htf_start = now_ts - pd.Timedelta(hours=htf_hours)
                self.request_bars(
                    htf_bar_type,
                    start=htf_start,
                    callback=lambda req_id, tf=htf_tf: self._on_htf_bars_loaded(req_id, tf),
                )
        else:
            self.subscribe_bars(self.config.bar_type)

    def _on_htf_bars_loaded(self, _request_id: object, htf_tf: str) -> None:
        htf_bar_type = self._htf_bar_types.get(htf_tf)
        if htf_bar_type is not None:
            htf_sec = _HTF_TO_SECONDS.get(htf_tf, 86400)
            htf_ns = htf_sec * 1_000_000_000
            cur_open_sec = (int(self.clock.utc_now().timestamp()) // htf_sec) * htf_sec
            cutoff_open_ns = (cur_open_sec - htf_sec) * 1_000_000_000
            by_bucket: dict[int, tuple[int, float, float, float, float]] = {}
            for bar in self.cache.bars(htf_bar_type):
                if bar.is_single_price():
                    continue
                ts_ns = int(bar.ts_event)
                b_idx = ts_ns // htf_ns
                b_open_ns = b_idx * htf_ns
                if b_open_ns <= cutoff_open_ns:
                    by_bucket[b_idx] = (
                        b_open_ns,
                        float(bar.open),
                        float(bar.high),
                        float(bar.low),
                        float(bar.close),
                    )
            self._htf_seed_bars[htf_tf] = [by_bucket[idx] for idx in sorted(by_bucket)][-250:]
            self._htf_cache.clear()
        self._htf_hist_ready[htf_tf] = True
        self._maybe_finish_live_warmup()

    def _on_historical_bars_loaded(self, _request_id: object) -> None:
        closed_bars = self._closed_cached_bars()
        self._history.clear()
        self._vol_history.clear()
        self._htf_cache.clear()
        for bar in closed_bars:
            if not bar.is_single_price():
                self._history.append(
                    (int(bar.ts_event), float(bar.open), float(bar.high), float(bar.low), float(bar.close))
                )
                self._vol_history.append(float(bar.volume))

        # Recover fallback SL if process restarted while holding a position.
        if self._pos_dir != 0 and self._entry_price and self._stop_price is None:
            atr_val = _compute_wilder_atr(list(self._history), self._atr_period) or (self._entry_price * 0.015)
            dist = self._calc_initial_risk_dist(self._entry_price, atr_val)
            self._init_risk_dist = dist
            self._stop_price = self._entry_price - self._pos_dir * dist

        self._base_hist_ready = True
        self._maybe_finish_live_warmup()

    def _maybe_finish_live_warmup(self) -> None:
        if not self._base_hist_ready or not all(self._htf_hist_ready.values()):
            return
        if self.config.live_logging:
            htf_summary = ", ".join(
                f"{tf}:{len(self._htf_seed_bars.get(tf, []))}"
                for tf in sorted(self._htf_bar_types)
            )
            htf_suffix = f", htf=[{htf_summary}]" if htf_summary else ""
            self.log.info(
                f"{self.log_prefix} Historical warmup finished "
                f"(bars={len(self._history)}, min_needed={self._min_bars_needed}{htf_suffix})."
            )
        self.subscribe_bars(self.config.bar_type)
        closed_bars = self._closed_cached_bars()
        if closed_bars:
            self._start_bar_watchdog(int(closed_bars[-1].ts_event))

    def _resolve_fill_reason(self, event: OrderFilled, action: str) -> str:
        if self._last_fill_reason:
            return self._last_fill_reason
        return super()._resolve_fill_reason(event, action)

    _risk_fields = ("_initial_qty", "_init_risk_dist", "_stop_price", "_extreme_price",
                    "_tp_hit_flags", "_tp_done_qty", "_breakeven_armed", "_bars_held")

    def _restore_rule_state(self, state):
        if not state:
            return
        if state.get("tiers") != self._tp_tiers or state.get("pending"):
            raise ValueError("止盈配置已变化或有未确认的减仓订单，请先对账")
        for key in self._risk_fields:
            setattr(self, key, state[key])

    def _save_rule_state(self, *, persist=True):
        if self._state_store is None or self._ledger is None:
            return
        state = {}
        if not self.pod_is_flat():
            state = {key: getattr(self, key) for key in self._risk_fields}
            state.update(tiers=self._tp_tiers, pending=self._tp_pending)
        self._ledger.rule_state = state
        if persist:
            self._persist_ledger()

    def _submit_exit(self, order):
        if self._tp_request:
            self._tp_pending = [str(order.client_order_id), self._tp_request, float(order.quantity)]
            self._save_rule_state()
        super()._submit_exit(order)

    def _release_tp(self, event):
        if self._tp_pending and str(event.client_order_id) == self._tp_pending[0]:
            self._tp_pending = None
            self._save_rule_state()

    def on_order_canceled(self, event):
        self._release_tp(event)

    def on_order_expired(self, event):
        self._release_tp(event)

    def on_order_rejected(self, event):
        self._release_tp(event)
        super().on_order_rejected(event)

    def on_order_denied(self, event):
        self._release_tp(event)
        super().on_order_denied(event)

    def _apply_tp_fill(self, event):
        pending = self._tp_pending
        if not pending or str(event.client_order_id) != pending[0]:
            return
        qty = float(event.last_qty)
        pending[2] -= qty
        for idx in pending[1]:
            target = self._initial_qty * float(self._tp_tiers[idx]["close_pct"]) / 100
            take = min(qty, max(0, target - self._tp_done_qty[idx]))
            self._tp_done_qty[idx] += take
            qty -= take
            if self._tp_done_qty[idx] >= target - 1e-12:
                self._tp_hit_flags[idx] = True
        if pending[2] <= 1e-12:
            # The submitted quantity may have been rounded down to the lot step.
            for idx in pending[1]:
                self._tp_hit_flags[idx] = True
            self._tp_pending = None
        if self._tp_hit_flags[0] and self._breakeven_after_tp1 and self._entry_price:
            better = max if self._pos_dir == 1 else min
            self._stop_price = better(self._stop_price or self._entry_price, self._entry_price)
            self._breakeven_armed = True

    def _clear_position_state(self, set_cooldown: bool = True) -> None:
        self._tp_pending = None
        self._tp_done_qty = [0.0] * len(self._tp_tiers)
        self._pos_dir = 0
        self._entry_price = None
        self._initial_qty = 0.0
        self._init_risk_dist = 0.0
        self._stop_price = None
        self._extreme_price = None
        self._tp_hit_flags = [False] * len(self._tp_tiers)
        self._breakeven_armed = False
        self._bars_held = 0
        if set_cooldown:
            self._cooldown_left = self._cooldown_bars

    def _before_fill_save(self, event: OrderFilled, qty_before: float, qty_after: float) -> None:
        self._apply_tp_fill(event)
        fill_px = float(event.last_px)

        if abs(qty_before) <= 1e-12 and abs(qty_after) > 1e-12:
            pos_dir = 1 if qty_after > 0 else -1
            atr_val = _compute_wilder_atr(list(self._history), self._atr_period) or (fill_px * 0.015)
            risk_dist = (
                self._pending_entry_risk_dist
                if self._pending_entry_risk_dist > 0.0
                else self._calc_initial_risk_dist(fill_px, atr_val)
            )
            self._pending_entry_risk_dist = 0.0
            self._pos_dir = pos_dir
            self._entry_price = fill_px
            self._initial_qty = abs(qty_after)
            self._init_risk_dist = risk_dist
            self._stop_price = fill_px - pos_dir * risk_dist
            self._extreme_price = fill_px
            self._tp_hit_flags = [False] * len(self._tp_tiers)
            self._breakeven_armed = False
            self._bars_held = 0
        elif qty_before * qty_after > 0 and abs(qty_after) > abs(qty_before):
            # Subsequent partial fills of the same opening order: update full initial qty and VWAP entry.
            prev_abs = abs(qty_before)
            new_abs = abs(qty_after)
            added_abs = max(0.0, new_abs - prev_abs)
            self._initial_qty = max(self._initial_qty, new_abs)
            if self._ledger is not None and self._ledger.entry_price:
                self._entry_price = float(self._ledger.entry_price)
            elif self._entry_price is not None and new_abs > 1e-12:
                self._entry_price = ((prev_abs * self._entry_price) + (added_abs * fill_px)) / new_abs
            else:
                self._entry_price = fill_px
            if (
                not self._breakeven_armed
                and not any(self._tp_hit_flags)
                and self._init_risk_dist > 0.0
            ):
                self._stop_price = self._entry_price - self._pos_dir * self._init_risk_dist
            if self._pos_dir == 1:
                self._extreme_price = max(self._extreme_price or fill_px, fill_px)
            else:
                self._extreme_price = min(self._extreme_price or fill_px, fill_px)
        elif abs(qty_after) <= 1e-12:
            self._clear_position_state(set_cooldown=True)
        elif qty_before * qty_after < 0:
            # Unexpected sign flip: re-anchor state cleanly.
            pos_dir = 1 if qty_after > 0 else -1
            atr_val = _compute_wilder_atr(list(self._history), self._atr_period) or (fill_px * 0.015)
            risk_dist = self._calc_initial_risk_dist(fill_px, atr_val)
            self._pos_dir = pos_dir
            self._entry_price = fill_px
            self._initial_qty = abs(qty_after)
            self._init_risk_dist = risk_dist
            self._stop_price = fill_px - pos_dir * risk_dist
            self._extreme_price = fill_px
            self._tp_hit_flags = [False] * len(self._tp_tiers)
            self._breakeven_armed = False
            self._bars_held = 0

        self._save_rule_state(persist=False)

    def _calc_initial_risk_dist(self, entry_px: float, atr_val: float) -> float:
        if entry_px <= 0.0:
            return 1e-6
        if self._sl_mode == "atr":
            dist = self._sl_value * max(atr_val, entry_px * 0.002)
        elif self._sl_mode == "price_pct":
            dist = entry_px * (self._sl_value / 100.0)
        else:  # roi_pct
            lev = max(1.0, float(self.config.leverage))
            dist = entry_px * (min(self._sl_value, 95.0) / 100.0) / lev
        return max(entry_px * 0.001, min(entry_px * 0.85, dist))

    def _tier_target_price(self, entry_px: float, pos_dir: int, target: float) -> float:
        if self._tp_mode == "rr":
            return entry_px + pos_dir * target * self._init_risk_dist
        if self._tp_mode == "price_pct":
            return entry_px * (1.0 + pos_dir * (target / 100.0))
        # roi_pct
        lev = max(1.0, float(self.config.leverage))
        return entry_px * (1.0 + pos_dir * ((target / 100.0) / lev))

    def _eval_condition(self, cond: dict[str, Any], bars: list[tuple[int, float, float, float, float]]) -> str:
        """Evaluate one condition: returns 'LONG', 'SHORT', 'PASS', 'FAIL', or 'NONE'."""
        closes = [b[-1] for b in bars]
        highs = [b[-3] for b in bars]
        lows = [b[-2] for b in bars]
        ct = cond.get("type")

        if ct == "ema_cross":
            fast_p = int(cond.get("fast_period", 12))
            slow_p = int(cond.get("slow_period", 26))
            if len(closes) < slow_p + 2:
                return "NONE"
            ef = _compute_ema_series(closes, fast_p)
            es = _compute_ema_series(closes, slow_p)
            if ef[-2] <= es[-2] and ef[-1] > es[-1]:
                return "LONG"
            if ef[-2] >= es[-2] and ef[-1] < es[-1]:
                return "SHORT"
            return "NONE"

        if ct == "price_ema":
            p = int(cond.get("period", 200))
            if len(closes) < p + 1:
                return "NONE"
            ema_val = _compute_ema_series(closes, p)[-1]
            if closes[-1] > ema_val:
                return "LONG"
            if closes[-1] < ema_val:
                return "SHORT"
            return "NONE"

        if ct == "rsi":
            p = int(cond.get("period", 14))
            oversold = float(cond.get("oversold", 30.0))
            overbought = float(cond.get("overbought", 70.0))
            rsi_val = _compute_wilder_rsi(closes, p)
            if rsi_val is None:
                return "NONE"
            if rsi_val <= oversold:
                return "LONG"
            if rsi_val >= overbought:
                return "SHORT"
            return "NONE"

        if ct == "bollinger":
            p = int(cond.get("period", 20))
            sm = float(cond.get("std_mult", 2.0))
            mode = str(cond.get("mode", "reversion"))
            bb = _compute_bollinger(closes, p, sm)
            if bb is None:
                return "NONE"
            upper, _, lower = bb
            c = closes[-1]
            if mode == "breakout":
                if c > upper:
                    return "LONG"
                if c < lower:
                    return "SHORT"
            else:
                if c <= lower:
                    return "LONG"
                if c >= upper:
                    return "SHORT"
            return "NONE"

        if ct == "donchian":
            p = int(cond.get("period", 20))
            if len(bars) < p + 1:
                return "NONE"
            prev_high = max(highs[-1 - p : -1])
            prev_low = min(lows[-1 - p : -1])
            if closes[-1] > prev_high:
                return "LONG"
            if closes[-1] < prev_low:
                return "SHORT"
            return "NONE"

        if ct == "er_filter":
            p = int(cond.get("period", 14))
            th = float(cond.get("threshold", 0.28))
            mode = str(cond.get("mode", "trend"))
            er_val = _compute_er(closes, p)
            if er_val is None:
                return "FAIL"
            if mode == "trend":
                return "PASS" if er_val >= th else "FAIL"
            return "PASS" if er_val <= th else "FAIL"

        if ct == "htf_ema_regime":
            htf_tf = str(cond.get("htf_tf", "1D")).upper()
            fast_p = int(cond.get("fast_period", 10))
            slow_p = int(cond.get("slow_period", 30))
            htf_bars = self._get_closed_htf_bars(bars, htf_tf)
            if len(htf_bars) < slow_p + 1:
                return "NONE"
            htf_closes = [b[-1] for b in htf_bars]
            ef = _compute_ema_adjust_false(htf_closes, fast_p)[-1]
            es = _compute_ema_adjust_false(htf_closes, slow_p)[-1]
            if ef > es:
                return "LONG"
            if ef < es:
                return "SHORT"
            return "NONE"

        if ct == "neural_momentum":
            short_len = int(cond.get("short_len", 10))
            long_len = int(cond.get("long_len", 25))
            signal_len = int(cond.get("signal_len", 9))
            w_cross = float(cond.get("w_cross", 12.0))
            w_trend = float(cond.get("w_trend", 10.0))
            w_accel = float(cond.get("w_accel", 4.0))
            deadband = float(cond.get("deadband", 1.0))
            use_mtf = bool(cond.get("use_mtf", True))
            htf_tf = str(cond.get("htf_tf", "1D")).upper()
            entry_mode = str(cond.get("entry_mode", "pullback_resume")).lower()

            if len(bars) < max(long_len, 15) + 2:
                return "NONE"

            nm_slice = bars[-max(300, (long_len + signal_len) * 8):]
            curr_scores = _compute_neural_score_series(
                nm_slice, short_len, long_len, signal_len, w_cross, w_trend, w_accel
            )
            if use_mtf:
                htf_curr = self._get_closed_htf_bars(bars, htf_tf)
                htf_prev = self._get_closed_htf_bars(bars[:-1], htf_tf)
                if len(htf_prev) < max(long_len, 15) + 1:
                    return "NONE"
                htf_scores_curr = _compute_neural_score_series(
                    htf_curr, short_len, long_len, signal_len, w_cross, w_trend, w_accel
                )
                if len(htf_curr) == len(htf_prev) and htf_curr[-1][0] == htf_prev[-1][0]:
                    htf_score_curr = htf_scores_curr[-1]
                    htf_score_prev = htf_scores_curr[-1]
                else:
                    htf_score_curr = htf_scores_curr[-1]
                    htf_score_prev = _compute_neural_score_series(
                        htf_prev, short_len, long_len, signal_len, w_cross, w_trend, w_accel
                    )[-1]
                final_curr = 0.4 * curr_scores[-1] + 0.6 * htf_score_curr
                final_prev = 0.4 * curr_scores[-2] + 0.6 * htf_score_prev
            else:
                final_curr = curr_scores[-1]
                final_prev = curr_scores[-2]

            raw_long = (final_curr > deadband) and (final_prev <= deadband)
            raw_short = (final_curr < -deadband) and (final_prev >= -deadband)
            if entry_mode == "pullback_resume":
                pb_long = (curr_scores[-1] > deadband) and (curr_scores[-2] <= deadband) and (final_curr > 0.0)
                pb_short = (curr_scores[-1] < -deadband) and (curr_scores[-2] >= -deadband) and (final_curr < 0.0)
                trig_long = raw_long or pb_long
                trig_short = raw_short or pb_short
            else:
                trig_long = raw_long
                trig_short = raw_short

            if trig_long:
                return "LONG"
            if trig_short:
                return "SHORT"
            return "NONE"

        if ct == "fractal_alligator":
            return _eval_fractal_alligator_signal(bars, list(self._vol_history), cond)

        return "NONE"

    def _eval_condition_detail(
        self,
        cond: dict[str, Any],
        bars: list[tuple[int, float, float, float, float]],
    ) -> tuple[str, str]:
        """Evaluate one condition and return (vote, concise Chinese live telemetry)."""
        closes = [b[-1] for b in bars]
        highs = [b[-3] for b in bars]
        lows = [b[-2] for b in bars]
        ct = str(cond.get("type") or "")

        if ct == "ema_cross":
            fast_p = int(cond.get("fast_period", 12))
            slow_p = int(cond.get("slow_period", 26))
            if len(closes) < slow_p + 2:
                return "NONE", f"EMA({fast_p}/{slow_p})预热中"
            ef = _compute_ema_series(closes, fast_p)
            es = _compute_ema_series(closes, slow_p)
            if ef[-2] <= es[-2] and ef[-1] > es[-1]:
                return "LONG", f"EMA{fast_p}上穿EMA{slow_p}({_fmt_px(ef[-1])}>{_fmt_px(es[-1])})"
            if ef[-2] >= es[-2] and ef[-1] < es[-1]:
                return "SHORT", f"EMA{fast_p}下穿EMA{slow_p}({_fmt_px(ef[-1])}<{_fmt_px(es[-1])})"
            rel = ">" if ef[-1] >= es[-1] else "<"
            return "NONE", f"EMA{fast_p}{rel}EMA{slow_p}(未交叉)"

        if ct == "price_ema":
            p = int(cond.get("period", 200))
            if len(closes) < p + 1:
                return "NONE", f"EMA({p})预热中"
            ema_val = _compute_ema_series(closes, p)[-1]
            if closes[-1] > ema_val:
                return "LONG", f"收盘{_fmt_px(closes[-1])}>EMA{p}({_fmt_px(ema_val)})"
            if closes[-1] < ema_val:
                return "SHORT", f"收盘{_fmt_px(closes[-1])}<EMA{p}({_fmt_px(ema_val)})"
            return "NONE", f"贴近EMA{p}({_fmt_px(ema_val)})"

        if ct == "rsi":
            p = int(cond.get("period", 14))
            oversold = float(cond.get("oversold", 30.0))
            overbought = float(cond.get("overbought", 70.0))
            rsi_val = _compute_wilder_rsi(closes, p)
            if rsi_val is None:
                return "NONE", f"RSI({p})预热中"
            if rsi_val <= oversold:
                return "LONG", f"RSI({p})={rsi_val:.1f}≤{oversold:g}(超卖做多)"
            if rsi_val >= overbought:
                return "SHORT", f"RSI({p})={rsi_val:.1f}≥{overbought:g}(超买做空)"
            return "NONE", f"RSI({p})={rsi_val:.1f}(多≤{oversold:g}/空≥{overbought:g})"

        if ct == "bollinger":
            p = int(cond.get("period", 20))
            sm = float(cond.get("std_mult", 2.0))
            mode = str(cond.get("mode", "reversion"))
            bb = _compute_bollinger(closes, p, sm)
            if bb is None:
                return "NONE", f"布林({p})预热中"
            upper, _, lower = bb
            c = closes[-1]
            if mode == "breakout":
                if c > upper:
                    return "LONG", f"突破布林上轨{_fmt_px(upper)}"
                if c < lower:
                    return "SHORT", f"跌破布林下轨{_fmt_px(lower)}"
                return "NONE", f"布林通道[{_fmt_px(lower)}~{_fmt_px(upper)}]"
            if c <= lower:
                return "LONG", f"触及布林下轨{_fmt_px(lower)}"
            if c >= upper:
                return "SHORT", f"触及布林上轨{_fmt_px(upper)}"
            return "NONE", f"布林通道[{_fmt_px(lower)}~{_fmt_px(upper)}]"

        if ct == "donchian":
            p = int(cond.get("period", 20))
            if len(bars) < p + 1:
                return "NONE", f"DC({p})预热中"
            prev_high = max(highs[-1 - p : -1])
            prev_low = min(lows[-1 - p : -1])
            if closes[-1] > prev_high:
                return "LONG", f"突破{p}K高点{_fmt_px(prev_high)}"
            if closes[-1] < prev_low:
                return "SHORT", f"跌破{p}K低点{_fmt_px(prev_low)}"
            return "NONE", f"通道[{_fmt_px(prev_low)}~{_fmt_px(prev_high)}]"

        if ct == "er_filter":
            p = int(cond.get("period", 14))
            th = float(cond.get("threshold", 0.28))
            mode = str(cond.get("mode", "trend"))
            er_val = _compute_er(closes, p)
            if er_val is None:
                return "FAIL", f"ER({p})预热中"
            if mode == "trend":
                ok = er_val >= th
                return ("PASS" if ok else "FAIL"), f"ER={er_val:.2f}{('≥' if ok else '<')}{th:g}"
            ok = er_val <= th
            return ("PASS" if ok else "FAIL"), f"ER={er_val:.2f}{('≤' if ok else '>')}{th:g}"

        if ct == "htf_ema_regime":
            htf_tf = str(cond.get("htf_tf", "1D")).upper()
            fast_p = int(cond.get("fast_period", 10))
            slow_p = int(cond.get("slow_period", 30))
            htf_bars = self._get_closed_htf_bars(bars, htf_tf)
            if len(htf_bars) < slow_p + 1:
                return "NONE", f"{htf_tf}趋势预热中({len(htf_bars)}/{slow_p + 1})"
            htf_closes = [b[-1] for b in htf_bars]
            ef = _compute_ema_adjust_false(htf_closes, fast_p)[-1]
            es = _compute_ema_adjust_false(htf_closes, slow_p)[-1]
            if ef > es:
                return "LONG", f"{htf_tf}顺多(EMA{fast_p} {_fmt_px(ef)}>{_fmt_px(es)})"
            if ef < es:
                return "SHORT", f"{htf_tf}顺空(EMA{fast_p} {_fmt_px(ef)}<{_fmt_px(es)})"
            return "NONE", f"{htf_tf}EMA走平"

        if ct == "neural_momentum":
            short_len = int(cond.get("short_len", 10))
            long_len = int(cond.get("long_len", 25))
            signal_len = int(cond.get("signal_len", 9))
            w_cross = float(cond.get("w_cross", 12.0))
            w_trend = float(cond.get("w_trend", 10.0))
            w_accel = float(cond.get("w_accel", 4.0))
            deadband = float(cond.get("deadband", 1.0))
            use_mtf = bool(cond.get("use_mtf", True))
            htf_tf = str(cond.get("htf_tf", "1D")).upper()
            entry_mode = str(cond.get("entry_mode", "pullback_resume")).lower()

            if len(bars) < max(long_len, 15) + 2:
                return "NONE", "神经动量预热中"

            nm_slice = bars[-max(300, (long_len + signal_len) * 8):]
            curr_scores = _compute_neural_score_series(
                nm_slice, short_len, long_len, signal_len, w_cross, w_trend, w_accel
            )
            mtf_note = ""
            if use_mtf:
                htf_curr = self._get_closed_htf_bars(bars, htf_tf)
                htf_prev = self._get_closed_htf_bars(bars[:-1], htf_tf)
                if len(htf_prev) < max(long_len, 15) + 1:
                    return "NONE", f"神经动量{htf_tf}预热中"
                htf_scores_curr = _compute_neural_score_series(
                    htf_curr, short_len, long_len, signal_len, w_cross, w_trend, w_accel
                )
                if len(htf_curr) == len(htf_prev) and htf_curr[-1][0] == htf_prev[-1][0]:
                    htf_score_curr = htf_scores_curr[-1]
                    htf_score_prev = htf_scores_curr[-1]
                else:
                    htf_score_curr = htf_scores_curr[-1]
                    htf_score_prev = _compute_neural_score_series(
                        htf_prev, short_len, long_len, signal_len, w_cross, w_trend, w_accel
                    )[-1]
                final_curr = 0.4 * curr_scores[-1] + 0.6 * htf_score_curr
                final_prev = 0.4 * curr_scores[-2] + 0.6 * htf_score_prev
                mtf_note = f"{htf_tf}={htf_score_curr:+.2f}/本={curr_scores[-1]:+.2f}"
            else:
                final_curr = curr_scores[-1]
                final_prev = curr_scores[-2]
                mtf_note = f"上根={final_prev:+.2f}"

            raw_long = (final_curr > deadband) and (final_prev <= deadband)
            raw_short = (final_curr < -deadband) and (final_prev >= -deadband)
            pb_long = False
            pb_short = False
            if entry_mode == "pullback_resume":
                pb_long = (curr_scores[-1] > deadband) and (curr_scores[-2] <= deadband) and (final_curr > 0.0)
                pb_short = (curr_scores[-1] < -deadband) and (curr_scores[-2] >= -deadband) and (final_curr < 0.0)
                trig_long = raw_long or pb_long
                trig_short = raw_short or pb_short
            else:
                trig_long = raw_long
                trig_short = raw_short

            if trig_long:
                tag = "突破死区翻多" if raw_long else "顺多回调再上车"
                return "LONG", f"神经{final_curr:+.2f}>+{deadband:g}({tag}, {mtf_note})"
            if trig_short:
                tag = "突破死区翻空" if raw_short else "顺空反弹再上车"
                return "SHORT", f"神经{final_curr:+.2f}<-{deadband:g}({tag}, {mtf_note})"
            if abs(final_curr) > deadband:
                return "NONE", f"神经{final_curr:+.2f}(同向已运行未新穿±{deadband:g}, {mtf_note})"
            return "NONE", f"神经{final_curr:+.2f}(死区±{deadband:g}内观望, {mtf_note})"

        if ct == "fractal_alligator":
            vote, desc = _eval_fractal_alligator_signal(bars, list(self._vol_history), cond, return_detail=True)
            return str(vote), str(desc)

        return "NONE", ct

    def _build_signal_headline_and_detail(
        self,
        bars: list[tuple[int, float, float, float, float]],
        sig: int,
    ) -> tuple[str, str]:
        dir_cn = "多" if sig == 1 else "空"
        ctypes = [str(c.get("type") or "") for c in self._conditions]
        if "neural_momentum" in ctypes:
            headline = f"神经动量开{dir_cn}"
        elif "fractal_alligator" in ctypes:
            headline = f"鳄鱼碎形开{dir_cn}"
        elif "rsi" in ctypes:
            headline = f"RSI回调开{dir_cn}"
        elif "donchian" in ctypes:
            headline = f"唐奇安突破开{dir_cn}"
        elif "bollinger" in ctypes:
            headline = f"布林信号开{dir_cn}"
        elif "ema_cross" in ctypes:
            headline = f"双均线交叉开{dir_cn}"
        else:
            headline = f"规则信号开{dir_cn}"

        parts = [self._eval_condition_detail(cond, bars)[1] for cond in self._conditions]
        detail = ("触发: " + " · ".join(p for p in parts if p)).replace("|", "·")
        return headline, detail

    def _build_bar_status_detail(
        self,
        bars: list[tuple[int, float, float, float, float]],
        close: float,
        pos_dir: int,
        entry_px: float | None,
    ) -> str:
        if pos_dir != 0 and entry_px is not None:
            parts: list[str] = []
            if self._stop_price is not None:
                if self._breakeven_armed and abs(self._stop_price - entry_px) <= entry_px * 1e-4:
                    sl_lbl = "保本止损"
                elif self._tp_mode == "atr_trail" or (self._trail_after_tp1 and self._tp_hit_flags and self._tp_hit_flags[0]):
                    sl_lbl = "追踪止损"
                else:
                    sl_lbl = "初始止损"
                sl_dist_pct = abs(close - self._stop_price) / close * 100.0 if close > 0 else 0.0
                parts.append(f"{sl_lbl}{_fmt_px(self._stop_price)}(距{sl_dist_pct:.1f}%)")

            if self._tp_mode in ("rr", "price_pct", "roi_pct") and self._tp_tiers:
                for idx, tier in enumerate(self._tp_tiers):
                    if idx < len(self._tp_hit_flags) and self._tp_hit_flags[idx]:
                        continue
                    tgt = self._tier_target_price(entry_px, pos_dir, float(tier["target"]))
                    tp_dist_pct = abs(tgt - close) / close * 100.0 if close > 0 else 0.0
                    unit = "R" if self._tp_mode == "rr" else ("%" if self._tp_mode == "price_pct" else "%ROI")
                    parts.append(f"下档T{idx + 1} {_fmt_px(tgt)}(+{float(tier['target']):g}{unit},距{tp_dist_pct:.1f}%)")
                    break
            elif self._tp_mode == "atr_trail" and self._extreme_price is not None:
                parts.append(f"极值{_fmt_px(self._extreme_price)}")

            if self._init_risk_dist > 0.0:
                r_now = (pos_dir * (close - entry_px)) / self._init_risk_dist
                pnl_tag = "浮盈" if r_now >= 0.0 else "浮亏"
                parts.append(f"{pnl_tag}{r_now:+.2f}R")
            return " · ".join(parts).replace("|", "·")

        if not self._conditions:
            return ""
        evals = [self._eval_condition_detail(c, bars) for c in self._conditions]
        dir_votes = {v for v, _ in evals if v in ("LONG", "SHORT")}
        conflict = len(dir_votes) > 1
        tokens: list[str] = []
        for v, desc in evals:
            if v == "PASS":
                tokens.append(f"✓ {desc}")
            elif v in ("LONG", "SHORT"):
                if self._direction_mode == "long_only" and v == "SHORT":
                    tokens.append(f"✗ 限做多({desc})")
                elif self._direction_mode == "short_only" and v == "LONG":
                    tokens.append(f"✗ 限做空({desc})")
                elif conflict:
                    tokens.append(f"✗ 方向未同步({desc})")
                else:
                    tokens.append(f"✓ {desc}")
            else:
                tokens.append(f"✗ {desc}")
        return " · ".join(tokens).replace("|", "·")

    def _check_regime_flip_exit(self, bars: list[tuple[int, float, float, float, float]], pos_dir: int) -> bool:
        for cond in self._conditions:
            if cond.get("type") == "htf_ema_regime":
                res = self._eval_condition(cond, bars)
                if (pos_dir == 1 and res == "SHORT") or (pos_dir == -1 and res == "LONG"):
                    return True
        return False

    def _evaluate_signal(self, bars: list[tuple[int, float, float, float, float]]) -> int:
        if not self._conditions:
            return 0
        dir_votes: list[int] = []
        for cond in self._conditions:
            res = self._eval_condition(cond, bars)
            if res == "FAIL" or res == "NONE":
                return 0
            if res == "LONG":
                dir_votes.append(1)
            elif res == "SHORT":
                dir_votes.append(-1)
        if not dir_votes:
            return 0
        if all(v == 1 for v in dir_votes):
            sig = 1
        elif all(v == -1 for v in dir_votes):
            sig = -1
        else:
            return 0

        if sig == 1 and self._direction_mode == "short_only":
            return 0
        if sig == -1 and self._direction_mode == "long_only":
            return 0
        return sig

    def _submit_entry(
        self,
        sig: int,
        price: float,
        atr_val: float,
        bars: list[tuple[int, float, float, float, float]] | None = None,
    ) -> float | None:
        if self.instrument is None or price <= 0.0:
            return None
        equity = self.pod_equity_usdt(mark_price=price)
        if equity <= 1.0:
            return None

        risk_dist = self._calc_initial_risk_dist(price, atr_val)
        mult = self._instrument_multiplier()
        if self._sizing_mode == "margin_pct":
            notional = equity * self._margin_fraction * max(1.0, float(self.config.leverage))
            raw_qty = notional / (price * mult)
        else:
            raw_qty = (equity * self._risk_per_trade) / max(risk_dist * mult, 1e-9)

        max_qty = (equity * self._max_leverage) / (price * mult)
        qty_dec = floor_order_qty(min(raw_qty, max_qty), price, self.instrument)
        if qty_dec is None:
            return None

        qty_f = float(qty_dec)
        eff_lev = (qty_f * mult * price) / equity if equity > 0.0 else 0.0
        px_str = f"{price:.2f}" if price >= 10.0 else f"{price:.4f}"
        cap_tag = f" [受上限{self._max_leverage:g}x截断]" if raw_qty > max_qty + 1e-9 else ""
        if self._sizing_mode == "margin_pct":
            margin_notional = equity * self._margin_fraction * max(1.0, float(self.config.leverage))
            sizing_note = (
                f"保证金定仓: 权益{equity:.1f}U×{self._margin_fraction * 100:g}%×{float(self.config.leverage):g}x"
                f"={margin_notional:.1f}U ÷ (价{px_str}×面值{mult:g}) = {qty_dec}张 (实效{eff_lev:.2f}x){cap_tag}"
            )
        else:
            risk_usdt = equity * self._risk_per_trade
            atr_str = f"{atr_val:.2f}" if atr_val >= 10.0 else f"{atr_val:.4f}"
            dist_str = f"{risk_dist:.2f}" if risk_dist >= 10.0 else f"{risk_dist:.4f}"
            sl_desc = f"{self._sl_value:g}×ATR({atr_str})" if self._sl_mode == "atr" else f"{self._sl_value:g}%"
            sizing_note = (
                f"风险定仓: 权益{equity:.1f}U×{self._risk_per_trade * 100:g}%={risk_usdt:.2f}U "
                f"÷ (止损{dist_str}[{sl_desc}]×面值{mult:g}) = {qty_dec}张 (实效{eff_lev:.2f}x){cap_tag}"
            )

        side = OrderSide.BUY if sig == 1 else OrderSide.SELL
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
        )
        self._pending_entry_risk_dist = risk_dist
        if self.config.live_logging and bars:
            headline, trig_detail = self._build_signal_headline_and_detail(bars, sig)
            self._last_fill_reason = f"{headline} | {trig_detail} | {sizing_note}"
        else:
            self._last_fill_reason = f"规则信号开{'多' if sig == 1 else '空'} | {sizing_note}"
        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Submitting {side.name} qty={qty_dec} "
                f"(close={price:.4f}, sl_dist={risk_dist:.4f}, eq={equity:.2f})"
            )
        self.submit_order(order)
        return float(qty_dec)

    def _bb_mid_for_tp(self, closes: list[float]) -> float | None:
        period = 20
        for c in self._conditions:
            if c.get("type") == "bollinger":
                period = int(c.get("period", 20))
                break
        if len(closes) < period:
            return None
        return sum(closes[-period:]) / period

    def on_bar(self, bar: Bar) -> None:
        if bar.is_single_price():
            return
        if not self._accept_bar_once(bar):
            return

        o_px = float(bar.open)
        high = float(bar.high)
        low = float(bar.low)
        close = float(bar.close)
        self._history.append((int(bar.ts_event), o_px, high, low, close))
        self._vol_history.append(float(bar.volume))
        if bar.ts_event < self.trading_start_ns:
            return

        bars_list = list(self._history)
        closes = [b[-1] for b in bars_list]
        atr_val = _compute_wilder_atr(bars_list, self._atr_period) or (close * 0.015)

        if self.check_pod_daily_loss_limit(bar, close):
            self._last_fill_reason = "触发日亏损熔断"

        action = "HOLD"
        exit_detail = ""
        entry_detail = ""
        has_open_orders = bool(self.cache.orders_open(instrument_id=self.config.instrument_id))

        if self._halted_today:
            action = "HALTED_TODAY"
        elif not self.pod_is_flat() and not has_open_orders and not self._tp_pending:
            cur_qty = self.pod_virtual_qty()
            pos_dir = self._pos_dir or (1 if cur_qty > 0 else -1)
            entry_px = self._entry_price or (self._ledger.entry_price if self._ledger else None) or close
            if self._initial_qty <= 0.0:
                self._initial_qty = abs(cur_qty)
            if self._init_risk_dist <= 0.0:
                self._init_risk_dist = self._calc_initial_risk_dist(entry_px, atr_val)
            if self._stop_price is None:
                self._stop_price = entry_px - pos_dir * self._init_risk_dist
            if self._extreme_price is None:
                self._extreme_price = entry_px

            self._bars_held += 1
            if pos_dir == 1:
                self._extreme_price = max(self._extreme_price, high)
            else:
                self._extreme_price = min(self._extreme_price, low)

            closed_all = False
            # 1. Check active Stop-Loss (initial, breakeven, or trailing)
            stop_hit = (
                (pos_dir == 1 and low <= self._stop_price)
                or (pos_dir == -1 and high >= self._stop_price)
            )
            if stop_hit:
                bar_ext = low if pos_dir == 1 else high
                ext_cmp = "≤" if pos_dir == 1 else "≥"
                ext_lbl = "最低" if pos_dir == 1 else "最高"
                if self._breakeven_armed and abs(self._stop_price - entry_px) <= entry_px * 1e-4:
                    reason = "保本止损"
                    trig = f"触发: {ext_lbl}{_fmt_px(bar_ext)}{ext_cmp}保本线{_fmt_px(self._stop_price)}(开仓均价{_fmt_px(entry_px)})"
                elif self._tp_mode == "atr_trail" or (self._trail_after_tp1 and self._tp_hit_flags and self._tp_hit_flags[0]):
                    reason = "移动止盈止损"
                    ext_px_s = _fmt_px(self._extreme_price) if self._extreme_price is not None else "-"
                    trig = f"触发: {ext_lbl}{_fmt_px(bar_ext)}{ext_cmp}追踪止损{_fmt_px(self._stop_price)}(极值{ext_px_s}回吐{self._trail_atr_mult:g}×ATR, 均价{_fmt_px(entry_px)})"
                else:
                    reason = "触发止损"
                    trig = f"触发: {ext_lbl}{_fmt_px(bar_ext)}{ext_cmp}止损线{_fmt_px(self._stop_price)}(开仓均价{_fmt_px(entry_px)})"
                self._last_fill_reason = f"{reason} | {trig}" if self.config.live_logging else reason
                self.close_pod_position(close)
                closed_all = True
                action = reason
                exit_detail = trig.removeprefix("触发: ")
            else:
                # 2. Check Partial Take-Profit tiers (when tp_mode is rr / price_pct / roi_pct)
                if self._tp_mode in ("rr", "price_pct", "roi_pct") and self._tp_tiers:
                    hit_indices: list[int] = []
                    pct_to_close = 0.0
                    hit_tgt_desc: list[str] = []
                    unit_lbl = "R" if self._tp_mode == "rr" else ("%" if self._tp_mode == "price_pct" else "%ROI")
                    for idx, tier in enumerate(self._tp_tiers):
                        if idx < len(self._tp_hit_flags) and self._tp_hit_flags[idx]:
                            continue
                        tgt_px = self._tier_target_price(entry_px, pos_dir, float(tier["target"]))
                        reached = (pos_dir == 1 and high >= tgt_px) or (pos_dir == -1 and low <= tgt_px)
                        if reached:
                            hit_indices.append(idx)
                            pct_to_close += float(tier["close_pct"])
                            hit_tgt_desc.append(f"{_fmt_px(tgt_px)}(+{float(tier['target']):g}{unit_lbl})")

                    if hit_indices:
                        all_tiers_done = all(done or i in hit_indices for i, done in enumerate(self._tp_hit_flags))
                        total_cfg_pct = sum(float(t["close_pct"]) for t in self._tp_tiers)
                        tag = "+".join(f"T{i + 1}" for i in hit_indices)
                        bar_tp_ext = high if pos_dir == 1 else low
                        tp_cmp = "≥" if pos_dir == 1 else "≤"
                        tp_lbl = "最高" if pos_dir == 1 else "最低"

                        full = all_tiers_done and total_cfg_pct >= 99.9
                        qty_part = self._initial_qty * pct_to_close / 100 - sum(self._tp_done_qty[i] for i in hit_indices)
                        trig = f"触发: {tp_lbl}{_fmt_px(bar_tp_ext)}{tp_cmp}目标{'+'.join(hit_tgt_desc)}"
                        self._last_fill_reason = f"分批止盈 {tag} | {trig}" if self.config.live_logging else f"分批止盈 {tag}"
                        self._tp_request = hit_indices
                        try:
                            submitted = self.close_pod_position(close) if full else self.reduce_pod_position(qty_part, close)
                        finally:
                            self._tp_request = None
                        # Do not submit another exit from this same bar.
                        closed_all = submitted
                        action = f"TP_SUBMITTED({tag})" if submitted else f"TP_SKIPPED({tag})"
                        exit_detail = trig.removeprefix("触发: ")

                # 3. Check Bollinger Mean-Reversion TP if still holding
                if not closed_all and self._tp_mode == "bb_mid":
                    bb_mid = self._bb_mid_for_tp(closes)
                    if bb_mid is not None and (
                        (pos_dir == 1 and close >= bb_mid) or (pos_dir == -1 and close <= bb_mid)
                    ):
                        trig = f"触发: 收盘{_fmt_px(close)}回归布林中轨{_fmt_px(bb_mid)}"
                        self._last_fill_reason = f"回归中轨止盈 | {trig}" if self.config.live_logging else "回归中轨止盈"
                        self.close_pod_position(close)
                        closed_all = True
                        action = "TP_BB_MID"
                        exit_detail = trig.removeprefix("触发: ")

                # 4. Update ATR trailing stop for next bar
                if not closed_all and (
                    self._tp_mode == "atr_trail"
                    or (self._trail_after_tp1 and self._tp_hit_flags and self._tp_hit_flags[0])
                ):
                    if pos_dir == 1:
                        cand = self._extreme_price - self._trail_atr_mult * atr_val
                        if cand > self._stop_price:
                            self._stop_price = cand
                    else:
                        cand = self._extreme_price + self._trail_atr_mult * atr_val
                        if cand < self._stop_price:
                            self._stop_price = cand

                # 5. Check Time Stop
                if not closed_all and self._max_hold_bars > 0 and self._bars_held >= self._max_hold_bars:
                    trig = f"触发: 持仓满{self._bars_held}/{self._max_hold_bars}根K线超时平仓"
                    self._last_fill_reason = f"时间止损 | {trig}" if self.config.live_logging else "时间止损"
                    self.close_pod_position(close)
                    closed_all = True
                    action = "TIME_STOP"
                    exit_detail = trig.removeprefix("触发: ")

                # 5.5 Check Macro HTF Regime Flip Exit
                if not closed_all and self._exit_on_regime_flip and self._check_regime_flip_exit(bars_list, pos_dir):
                    flip_cn = "翻空" if pos_dir == 1 else "翻多"
                    trig = f"触发: 大周期宏观均线趋势{flip_cn}"
                    self._last_fill_reason = f"宏观趋势反转平仓 | {trig}" if self.config.live_logging else "宏观趋势反转平仓"
                    self.close_pod_position(close)
                    closed_all = True
                    action = "REGIME_FLIP_CLOSE"
                    exit_detail = trig.removeprefix("触发: ")

                # 6. Check Reverse Signal
                if not closed_all and self._reverse_on_signal and len(bars_list) >= self._min_bars_needed:
                    sig = self._evaluate_signal(bars_list)
                    if sig == -pos_dir:
                        rev_cn = "做空" if sig == -1 else "做多"
                        trig = f"触发: 出现反向{rev_cn}信号"
                        self._last_fill_reason = f"反向信号平仓 | {trig}" if self.config.live_logging else "反向信号平仓"
                        self.close_pod_position(close)
                        closed_all = True
                        action = "REVERSE_CLOSE"
                        exit_detail = trig.removeprefix("触发: ")

            if closed_all and self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} TP/SL triggered: {action} "
                    f"(entry={entry_px:.4f}, close={close:.4f}, sl={self._stop_price or 0.0:.4f})"
                )

        elif self.pod_is_flat() and not has_open_orders:
            htf_missing = (
                self._htf_warmup_missing(bars_list)
                if self.config.request_historical_bars
                else None
            )
            if len(bars_list) < self._min_bars_needed:
                action = f"WARMUP({len(bars_list)}/{self._min_bars_needed})"
            elif htf_missing is not None:
                htf_tf, htf_have, htf_need = htf_missing
                action = f"WARMUP_HTF({htf_tf}:{htf_have}/{htf_need})"
            elif self._cooldown_left > 0:
                self._cooldown_left -= 1
                action = f"COOLDOWN({self._cooldown_left})"
            else:
                sig = self._evaluate_signal(bars_list)
                if sig != 0:
                    qty_sent = self._submit_entry(sig, close, atr_val, bars=bars_list)
                    action = (
                        f"OPEN_{'BUY' if sig == 1 else 'SELL'}(qty={qty_sent})"
                        if qty_sent is not None
                        else "SKIP_SMALL_QTY"
                    )
                    if self.config.live_logging and qty_sent is not None:
                        _, entry_trig = self._build_signal_headline_and_detail(bars_list, sig)
                        entry_detail = entry_trig.removeprefix("触发: ")

        if not self.pod_is_flat():
            self._save_rule_state()
        if self.config.live_logging:
            eq_now = self.pod_equity_usdt(mark_price=close)
            pos_str = "LONG" if self.pod_is_long() else ("SHORT" if self.pod_is_short() else "FLAT")
            sl_str = f"{self._stop_price:.4f}" if self._stop_price is not None else "-"
            status_detail = exit_detail or entry_detail
            if not status_detail and not action.startswith(("WARMUP", "HALTED")):
                cur_vqty = self.pod_virtual_qty()
                cur_dir = (self._pos_dir or (1 if cur_vqty > 0 else -1)) if abs(cur_vqty) > 1e-12 else 0
                cur_entry = self._entry_price or (self._ledger.entry_price if self._ledger else None)
                status_detail = self._build_bar_status_detail(bars_list, close, cur_dir, cur_entry)
            detail_suffix = f" | detail={status_detail.replace('|', '·')}" if status_detail else ""
            self.log.info(
                f"{self.log_prefix} BarClose close={close:.4f} | "
                f"ATR={atr_val:.4f} | SL={sl_str} | "
                f"pos={pos_str} | eq={eq_now:.2f} | {action}{detail_suffix}"
            )

    def on_stop(self) -> None:
        self._stop_bar_watchdog()
        self.cancel_all_orders(self.config.instrument_id)
        if self.config.close_positions_on_stop:
            last_bar = self.cache.bar(self.config.bar_type)
            last_px = float(last_bar.close) if last_bar is not None else 0.0
            self.close_pod_position(last_px)
        self.unsubscribe_bars(self.config.bar_type)

    def on_reset(self) -> None:
        self._history.clear()
        self._clear_position_state(set_cooldown=False)
        self._cooldown_left = 0
        self._pending_entry_risk_dist = 0.0
        self._last_fill_reason = ""
        self.reset_pod_runtime()
