"""Rule-based perpetual futures strategy with 1-3 AND entry conditions, Stop-Loss, and Partial Take-Profit."""

from __future__ import annotations

from collections import deque
import json
import math
from typing import Any

from nautilus_trader.model.data import Bar
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.events import OrderFilled

from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.base import floor_order_qty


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


def _compute_wilder_atr(bars: list[tuple[float, float, float, float]], period: int) -> float | None:
    if len(bars) < period + 1 or period <= 0:
        return None
    trs: list[float] = []
    for i in range(1, len(bars)):
        _, h, l, _ = bars[i]
        prev_c = bars[i - 1][3]
        trs.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
    atr = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr = ((atr * (period - 1)) + tr) / period
    return atr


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
        self._cooldown_bars: int = max(0, int(self._def.get("cooldown_bars", 1)))
        self._max_hold_bars: int = max(0, int(self._def.get("max_hold_bars", 0)))
        self._sizing_mode: str = str(self._def.get("sizing_mode", "risk_pct"))
        self._risk_per_trade: float = float(self._def.get("risk_per_trade", 0.012))
        self._margin_fraction: float = float(self._def.get("margin_fraction", 0.30))
        self._max_leverage: float = float(
            config.max_leverage if config.max_leverage > 0 else self._def.get("max_leverage", 1.5)
        )

        self._min_bars_needed = self._compute_min_bars_needed()
        self._history: deque[tuple[float, float, float, float]] = deque(
            maxlen=max(480, self._min_bars_needed + 150)
        )

        self._pos_dir: int = 0
        self._entry_price: float | None = None
        self._initial_qty: float = 0.0
        self._init_risk_dist: float = 0.0
        self._stop_price: float | None = None
        self._extreme_price: float | None = None
        self._tp_hit_flags: list[bool] = [False] * len(self._tp_tiers)
        self._breakeven_armed: bool = False
        self._bars_held: int = 0
        self._cooldown_left: int = 0
        self._pending_entry_risk_dist: float = 0.0
        self._last_fill_reason: str = ""

    def _compute_min_bars_needed(self) -> int:
        need = self._atr_period + 2
        for c in self._conditions:
            ct = c.get("type")
            if ct == "ema_cross":
                need = max(need, int(c.get("slow_period", 26)) + 5)
            elif ct in ("price_ema", "rsi", "bollinger", "donchian", "er_filter"):
                need = max(need, int(c.get("period", 20)) + 5)
        return need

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

        if self.config.request_historical_bars:
            import pandas as pd

            start_dt = self.clock.utc_now() - pd.Timedelta(hours=self.config.warmup_lookback_hours)
            self.request_bars(
                self.config.bar_type,
                start=start_dt,
                callback=self._on_historical_bars_loaded,
            )
        else:
            self.subscribe_bars(self.config.bar_type)

    def _on_historical_bars_loaded(self, _request_id: object) -> None:
        closed_bars = self._closed_cached_bars()
        self._history.clear()
        for bar in closed_bars:
            if not bar.is_single_price():
                self._history.append((float(bar.open), float(bar.high), float(bar.low), float(bar.close)))

        # Recover fallback SL if process restarted while holding a position.
        if self._pos_dir != 0 and self._entry_price and self._stop_price is None:
            atr_val = _compute_wilder_atr(list(self._history), self._atr_period) or (self._entry_price * 0.015)
            dist = self._calc_initial_risk_dist(self._entry_price, atr_val)
            self._init_risk_dist = dist
            self._stop_price = self._entry_price - self._pos_dir * dist

        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Historical warmup finished "
                f"(bars={len(self._history)}, min_needed={self._min_bars_needed})."
            )
        self.subscribe_bars(self.config.bar_type)
        if closed_bars:
            self._start_bar_watchdog(int(closed_bars[-1].ts_event))

    def _resolve_fill_reason(self, event: OrderFilled, action: str) -> str:
        if self._last_fill_reason:
            return self._last_fill_reason
        return super()._resolve_fill_reason(event, action)

    def _clear_position_state(self, set_cooldown: bool = True) -> None:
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

    def on_order_filled(self, event: OrderFilled) -> None:
        qty_before = self.pod_virtual_qty()
        super().on_order_filled(event)
        qty_after = self.pod_virtual_qty()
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

    def _eval_condition(self, cond: dict[str, Any], bars: list[tuple[float, float, float, float]]) -> str:
        """Evaluate one condition: returns 'LONG', 'SHORT', 'PASS', 'FAIL', or 'NONE'."""
        closes = [b[3] for b in bars]
        highs = [b[1] for b in bars]
        lows = [b[2] for b in bars]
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

        return "NONE"

    def _evaluate_signal(self, bars: list[tuple[float, float, float, float]]) -> int:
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

    def _submit_entry(self, sig: int, price: float, atr_val: float) -> float | None:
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

        side = OrderSide.BUY if sig == 1 else OrderSide.SELL
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
        )
        self._pending_entry_risk_dist = risk_dist
        self._last_fill_reason = f"规则信号开{'多' if sig == 1 else '空'}"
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
        self._history.append((o_px, high, low, close))

        bars_list = list(self._history)
        closes = [b[3] for b in bars_list]
        atr_val = _compute_wilder_atr(bars_list, self._atr_period) or (close * 0.015)

        if self.check_pod_daily_loss_limit(bar, close):
            self._last_fill_reason = "触发日亏损熔断"
            self._clear_position_state(set_cooldown=False)

        action = "HOLD"
        has_open_orders = bool(self.cache.orders_open(instrument_id=self.config.instrument_id))

        if self._halted_today:
            action = "HALTED_TODAY"
        elif not self.pod_is_flat() and not has_open_orders:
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
                if self._breakeven_armed and abs(self._stop_price - entry_px) <= entry_px * 1e-4:
                    reason = "保本止损"
                elif self._tp_mode == "atr_trail" or (self._trail_after_tp1 and self._tp_hit_flags and self._tp_hit_flags[0]):
                    reason = "移动止盈止损"
                else:
                    reason = "触发止损"
                self._last_fill_reason = reason
                self.close_pod_position(close)
                closed_all = True
                action = reason
            else:
                # 2. Check Partial Take-Profit tiers (when tp_mode is rr / price_pct / roi_pct)
                if self._tp_mode in ("rr", "price_pct", "roi_pct") and self._tp_tiers:
                    hit_indices: list[int] = []
                    pct_to_close = 0.0
                    for idx, tier in enumerate(self._tp_tiers):
                        if idx < len(self._tp_hit_flags) and self._tp_hit_flags[idx]:
                            continue
                        tgt_px = self._tier_target_price(entry_px, pos_dir, float(tier["target"]))
                        reached = (pos_dir == 1 and high >= tgt_px) or (pos_dir == -1 and low <= tgt_px)
                        if reached:
                            hit_indices.append(idx)
                            pct_to_close += float(tier["close_pct"])

                    if hit_indices:
                        for idx in hit_indices:
                            if idx < len(self._tp_hit_flags):
                                self._tp_hit_flags[idx] = True
                        all_tiers_done = all(self._tp_hit_flags)
                        total_cfg_pct = sum(float(t["close_pct"]) for t in self._tp_tiers)
                        tag = "+".join(f"T{i + 1}" for i in hit_indices)
                        self._last_fill_reason = f"分批止盈 {tag}"

                        if all_tiers_done and total_cfg_pct >= 99.9:
                            self.close_pod_position(close)
                            closed_all = True
                            action = f"TP_FULL({tag})"
                        else:
                            qty_part = self._initial_qty * (pct_to_close / 100.0)
                            self.reduce_pod_position(qty_part, close)
                            action = f"TP_PARTIAL({tag},{pct_to_close:.0f}%)"
                            if self._tp_hit_flags and self._tp_hit_flags[0] and self._breakeven_after_tp1:
                                if pos_dir == 1 and self._stop_price < entry_px:
                                    self._stop_price = entry_px
                                    self._breakeven_armed = True
                                elif pos_dir == -1 and self._stop_price > entry_px:
                                    self._stop_price = entry_px
                                    self._breakeven_armed = True

                # 3. Check Bollinger Mean-Reversion TP if still holding
                if not closed_all and self._tp_mode == "bb_mid":
                    bb_mid = self._bb_mid_for_tp(closes)
                    if bb_mid is not None and (
                        (pos_dir == 1 and close >= bb_mid) or (pos_dir == -1 and close <= bb_mid)
                    ):
                        self._last_fill_reason = "回归中轨止盈"
                        self.close_pod_position(close)
                        closed_all = True
                        action = "TP_BB_MID"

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
                    self._last_fill_reason = "时间止损"
                    self.close_pod_position(close)
                    closed_all = True
                    action = "TIME_STOP"

                # 6. Check Reverse Signal
                if not closed_all and self._reverse_on_signal and len(bars_list) >= self._min_bars_needed:
                    sig = self._evaluate_signal(bars_list)
                    if sig == -pos_dir:
                        self._last_fill_reason = "反向信号平仓"
                        self.close_pod_position(close)
                        closed_all = True
                        action = "REVERSE_CLOSE"

            if closed_all and self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} TP/SL triggered: {action} "
                    f"(entry={entry_px:.4f}, close={close:.4f}, sl={self._stop_price or 0.0:.4f})"
                )

        elif self.pod_is_flat() and not has_open_orders:
            if len(bars_list) < self._min_bars_needed:
                action = f"WARMUP({len(bars_list)}/{self._min_bars_needed})"
            elif self._cooldown_left > 0:
                self._cooldown_left -= 1
                action = f"COOLDOWN({self._cooldown_left})"
            else:
                sig = self._evaluate_signal(bars_list)
                if sig != 0:
                    qty_sent = self._submit_entry(sig, close, atr_val)
                    action = (
                        f"OPEN_{'BUY' if sig == 1 else 'SELL'}(qty={qty_sent})"
                        if qty_sent is not None
                        else "SKIP_SMALL_QTY"
                    )

        if self.config.live_logging:
            eq_now = self.pod_equity_usdt(mark_price=close)
            pos_str = "LONG" if self.pod_is_long() else ("SHORT" if self.pod_is_short() else "FLAT")
            sl_str = f"{self._stop_price:.4f}" if self._stop_price is not None else "-"
            self.log.info(
                f"{self.log_prefix} BarClose close={close:.4f} | "
                f"ATR={atr_val:.4f} | SL={sl_str} | "
                f"pos={pos_str} | eq={eq_now:.2f} | {action}"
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
