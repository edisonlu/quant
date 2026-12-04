"""Perpetual futures Strategy C (G2b): 1H trend-aligned dynamic ATR grid with ER pause & Maker orders."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import math

import pandas as pd

from nautilus_trader.config import PositiveInt
from nautilus_trader.core.correctness import PyCondition
from nautilus_trader.indicators import AverageTrueRange
from nautilus_trader.indicators import EfficiencyRatio
from nautilus_trader.indicators import ExponentialMovingAverage
from nautilus_trader.model.data import Bar
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.events import OrderCanceled
from nautilus_trader.model.events import OrderDenied
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.events import OrderRejected
from nautilus_trader.model.objects import Price

from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.base import floor_order_qty


@dataclass
class _LiveGridSlot:
    idx: int
    side: int  # +1 long, -1 short
    entry_px: float
    tp_px: float
    qty_dec: Decimal
    filled: bool = False
    entry_coid: str | None = None
    tp_coid: str | None = None


class PerpTrendGridConfig(BasePodStrategyConfig, kw_only=True, frozen=True):
    """Configuration for :class:`PerpTrendGrid` (G2b & custom_grid)."""

    direction_mode: str = "ema_auto"  # ema_auto | long_only | short_only
    step_mode: str = "atr"  # atr | fixed
    fixed_step_pct: float = 0.015
    stop_extra_levels: float = 1.5
    levels: PositiveInt = 5
    max_leverage: float = 1.5
    atr_mult: float = 1.2
    step_min_pct: float = 0.012
    step_max_pct: float = 0.035
    ema_period: PositiveInt = 200
    atr_period: PositiveInt = 24
    er_period: PositiveInt = 24
    er_pause_threshold: float = 0.35
    cooldown_bars: int = 4


class PerpTrendGrid(BasePodStrategy):
    """Trend-aligned or directional dynamic/fixed geometric grid using Post-Only Maker orders."""

    def __init__(self, config: PerpTrendGridConfig) -> None:
        PyCondition.is_true(config.max_leverage > 0.0, "max_leverage must be > 0")
        PyCondition.is_true(config.atr_mult > 0.0, "atr_mult must be > 0")
        PyCondition.is_true(0.0 < config.step_min_pct <= config.step_max_pct, "invalid step bounds")
        PyCondition.is_true(0.0 < config.fixed_step_pct <= 0.5, "fixed_step_pct must be in (0, 0.5]")
        PyCondition.is_true(0.0 < config.er_pause_threshold <= 1.0, "er_pause_threshold must be in (0, 1]")
        PyCondition.is_true(config.stop_extra_levels > 0.0, "stop_extra_levels must be > 0")
        super().__init__(config)

        self.ema = ExponentialMovingAverage(config.ema_period)
        self.atr = AverageTrueRange(config.atr_period)
        self.er = EfficiencyRatio(config.er_period)

        self._slots: list[_LiveGridSlot] = []
        self._grid_dir: int = 0
        self._anchor_px: float = 0.0
        self._step_pct: float = config.step_min_pct
        self._lower_stop: float = 0.0
        self._upper_stop: float = 0.0
        self._cooldown_left: int = 0
        self._last_reset_reason: str = ""

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"{self.log_prefix} Instrument not found: {self.config.instrument_id}")
            self.stop()
            return

        self._init_pod_ledger()
        self.register_indicator_for_bars(self.config.bar_type, self.ema)
        self.register_indicator_for_bars(self.config.bar_type, self.atr)
        self.register_indicator_for_bars(self.config.bar_type, self.er)

        if self.config.request_historical_bars:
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
        if closed_bars:
            self.ema.reset()
            self.atr.reset()
            self.er.reset()
            for bar in closed_bars:
                self.ema.handle_bar(bar)
                self.atr.handle_bar(bar)
                self.er.handle_bar(bar)

        bar_count = len(closed_bars) if closed_bars else self.cache.bar_count(self.config.bar_type)
        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Historical warmup finished "
                f"(initialized={self.indicators_initialized()}, bars={bar_count})."
            )
        self.subscribe_bars(self.config.bar_type)

        if (
            self.indicators_initialized()
            and not self._halted_today
            and self.pod_is_flat()
            and not self._slots
            and closed_bars
        ):
            last_close = float(closed_bars[-1].close)
            self._init_grid(
                anchor_px=last_close,
                ema_val=float(self.ema.value),
                atr_val=float(self.atr.value),
                er_val=float(self.er.value),
            )
        if closed_bars:
            self._start_bar_watchdog(int(closed_bars[-1].ts_event))

    def _make_price(self, raw_px: float) -> Price | None:
        if self.instrument is None or raw_px <= 0:
            return None
        step = float(self.instrument.price_increment)
        precision = self.instrument.price_precision
        if step <= 0:
            return None
        steps = round(raw_px / step)
        rounded = round(steps * step, precision)
        if rounded <= 0:
            return None
        return self.instrument.make_price(Decimal(f"{rounded:.{precision}f}"))

    def _place_entry_limit(self, slot: _LiveGridSlot) -> bool:
        if self.instrument is None or slot.filled or slot.entry_coid is not None:
            return False
        px_obj = self._make_price(slot.entry_px)
        if px_obj is None:
            return False
        side = OrderSide.BUY if slot.side == 1 else OrderSide.SELL
        order = self.order_factory.limit(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=self.instrument.make_qty(slot.qty_dec),
            price=px_obj,
            time_in_force=TimeInForce.GTC,
            post_only=True,
        )
        slot.entry_coid = str(order.client_order_id)
        self.submit_order(order)
        return True

    def _place_tp_limit(self, slot: _LiveGridSlot, qty_dec: Decimal | None = None) -> bool:
        if self.instrument is None or not slot.filled or slot.tp_coid is not None:
            return False
        px_obj = self._make_price(slot.tp_px)
        if px_obj is None:
            return False
        tp_qty = qty_dec if qty_dec is not None else slot.qty_dec
        side = OrderSide.SELL if slot.side == 1 else OrderSide.BUY
        order = self.order_factory.limit(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=self.instrument.make_qty(tp_qty),
            price=px_obj,
            time_in_force=TimeInForce.GTC,
            post_only=True,
        )
        slot.tp_coid = str(order.client_order_id)
        self.submit_order(order)
        return True

    def _cancel_coid(self, coid_str: str | None) -> None:
        if not coid_str:
            return
        for order in self.cache.orders_open(instrument_id=self.config.instrument_id):
            if str(order.client_order_id) == coid_str:
                self.cancel_order(order)
                break

    def _cancel_unfilled_entries(self) -> int:
        cnt = 0
        for slot in self._slots:
            if not slot.filled and slot.entry_coid is not None:
                self._cancel_coid(slot.entry_coid)
                cnt += 1
        return cnt

    def _init_grid(self, anchor_px: float, ema_val: float, atr_val: float, er_val: float) -> None:
        if self.instrument is None or anchor_px <= 0:
            return
        equity = self.pod_equity_usdt(mark_price=anchor_px)
        if equity <= 1.0:
            return

        dir_mode = str(self.config.direction_mode or "ema_auto").strip().lower()
        if dir_mode == "long_only":
            grid_dir = 1
        elif dir_mode == "short_only":
            grid_dir = -1
        else:
            grid_dir = 1 if anchor_px >= ema_val else -1

        if str(self.config.step_mode or "atr").strip().lower() == "fixed":
            step = float(self.config.fixed_step_pct)
        else:
            raw_step = (self.config.atr_mult * atr_val / anchor_px) if atr_val > 0 else self.config.step_min_pct
            step = min(self.config.step_max_pct, max(self.config.step_min_pct, raw_step))
        levels = int(self.config.levels)
        mult = self._instrument_multiplier()
        per_slot_notional = (equity * float(self.config.max_leverage)) / max(1, levels)

        new_slots: list[_LiveGridSlot] = []
        for k in range(1, levels + 1):
            if grid_dir == 1:
                entry_px = anchor_px / math.pow(1.0 + step, k)
                tp_px = entry_px * (1.0 + step)
            else:
                entry_px = anchor_px * math.pow(1.0 + step, k)
                tp_px = entry_px / (1.0 + step)
            qty_dec = floor_order_qty(per_slot_notional / (entry_px * mult), entry_px, self.instrument)
            if qty_dec is None:
                continue
            new_slots.append(
                _LiveGridSlot(
                    idx=k,
                    side=grid_dir,
                    entry_px=entry_px,
                    tp_px=tp_px,
                    qty_dec=qty_dec,
                )
            )

        if not new_slots:
            if self.config.live_logging:
                self.log.warning(
                    f"{self.log_prefix} Grid init skipped: per-slot notional={per_slot_notional:.2f} below min qty."
                )
            return

        self._slots = new_slots
        self._grid_dir = grid_dir
        self._anchor_px = anchor_px
        self._step_pct = step
        extra = float(self.config.stop_extra_levels)
        self._lower_stop = anchor_px / math.pow(1.0 + step, levels + extra)
        self._upper_stop = anchor_px * math.pow(1.0 + step, levels + extra)
        self._last_reset_reason = ""

        placed = 0
        er_pause_enabled = float(self.config.er_pause_threshold) < 0.999
        if (not er_pause_enabled) or er_val < self.config.er_pause_threshold:
            for slot in self._slots:
                if self._place_entry_limit(slot):
                    placed += 1

        if self.config.live_logging:
            dir_str = "LONG" if grid_dir == 1 else "SHORT"
            self.log.info(
                f"{self.log_prefix} Grid initialized: dir={dir_str}, anchor={anchor_px:.4f}, "
                f"step={step * 100.0:.2f}%, levels={len(self._slots)}, placed={placed}, "
                f"stop=[{self._lower_stop:.4f},{self._upper_stop:.4f}], er={er_val:.3f}"
            )

    def _reset_grid(self, close_px: float, reason: str) -> None:
        self._last_reset_reason = reason
        self.cancel_all_orders(self.config.instrument_id)
        if not self.pod_is_flat():
            self.close_pod_position(close_px)
        self._slots.clear()
        self._grid_dir = 0
        self._cooldown_left = max(0, int(self.config.cooldown_bars))
        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Grid reset ({reason}) at close={close_px:.4f}, "
                f"cooldown={self._cooldown_left} bars"
            )

    def _resolve_fill_reason(self, event: OrderFilled, action: str) -> str:
        coid_str = str(event.client_order_id)
        for slot in self._slots:
            if slot.entry_coid == coid_str:
                return f"网格开仓 L{slot.idx}"
            if slot.tp_coid == coid_str:
                return f"网格止盈 L{slot.idx}"
        if self._last_reset_reason and action.startswith(("CLOSE", "REDUCE", "FLIP")):
            return f"网格重置({self._last_reset_reason})"
        return ""

    def _clear_coid_refs(self, coid_str: str) -> None:
        for slot in self._slots:
            if slot.entry_coid == coid_str:
                slot.entry_coid = None
            if slot.tp_coid == coid_str:
                slot.tp_coid = None

    def on_order_filled(self, event: OrderFilled) -> None:
        super().on_order_filled(event)
        coid_str = str(event.client_order_id)
        order = self.cache.order(event.client_order_id)
        if order is not None and not order.is_closed:
            return

        for slot in self._slots:
            if slot.entry_coid == coid_str:
                slot.entry_coid = None
                slot.filled = True
                filled_qty = Decimal(str(order.filled_qty)) if order is not None else slot.qty_dec
                self._place_tp_limit(slot, qty_dec=filled_qty)
                if self.config.live_logging:
                    self.log.info(
                        f"{self.log_prefix} Grid entry filled: L{slot.idx} {'BUY' if slot.side == 1 else 'SELL'} "
                        f"qty={filled_qty} @ {float(event.last_px):.4f} -> placed TP @ {slot.tp_px:.4f}"
                    )
                return
            if slot.tp_coid == coid_str:
                slot.tp_coid = None
                slot.filled = False
                if self.config.live_logging:
                    self.log.info(
                        f"{self.log_prefix} Grid TP filled: L{slot.idx} @ {float(event.last_px):.4f} "
                        f"(step={self._step_pct * 100.0:.2f}%)"
                    )
                if (
                    self._slots
                    and not self._halted_today
                    and (float(self.config.er_pause_threshold) >= 0.999 or (self.er.initialized and float(self.er.value) < self.config.er_pause_threshold))
                ):
                    self._place_entry_limit(slot)
                return

    def on_order_canceled(self, event: OrderCanceled) -> None:
        self._clear_coid_refs(str(event.client_order_id))

    def on_order_rejected(self, event: OrderRejected) -> None:
        super().on_order_rejected(event)
        self._clear_coid_refs(str(event.client_order_id))

    def on_order_denied(self, event: OrderDenied) -> None:
        super().on_order_denied(event)
        self._clear_coid_refs(str(event.client_order_id))

    def on_bar(self, bar: Bar) -> None:
        if not self.indicators_initialized() or bar.is_single_price():
            return
        if not self._accept_bar_once(bar):
            return

        high = float(bar.high)
        low = float(bar.low)
        close = float(bar.close)
        ema_val = float(self.ema.value)
        atr_val = float(self.atr.value)
        er_val = float(self.er.value)

        if self.check_pod_daily_loss_limit(bar, close):
            if self._slots:
                self._reset_grid(close, "DAILY_LOSS_LIMIT")

        dir_mode = str(self.config.direction_mode or "ema_auto").strip().lower()
        er_pause_enabled = float(self.config.er_pause_threshold) < 0.999
        action = "HOLD"
        if self._halted_today:
            action = "HALTED_TODAY"
        elif self._slots:
            if self._grid_dir == 1 and low <= self._lower_stop:
                self._reset_grid(close, "OUTER_STOP_LONG")
                action = "OUTER_STOP"
            elif self._grid_dir == -1 and high >= self._upper_stop:
                self._reset_grid(close, "OUTER_STOP_SHORT")
                action = "OUTER_STOP"
            elif dir_mode == "ema_auto" and self._grid_dir == 1 and close < (ema_val - 1.5 * atr_val):
                self._reset_grid(close, "EMA_FLIP_BEAR")
                action = "EMA_FLIP"
            elif dir_mode == "ema_auto" and self._grid_dir == -1 and close > (ema_val + 1.5 * atr_val):
                self._reset_grid(close, "EMA_FLIP_BULL")
                action = "EMA_FLIP"
            elif er_pause_enabled and er_val >= self.config.er_pause_threshold:
                canceled = self._cancel_unfilled_entries()
                action = f"ER_PAUSE(canceled={canceled})" if canceled else "ER_PAUSE"
            else:
                filled_slots = sum(1 for s in self._slots if s.filled)
                if filled_slots == 0 and self.pod_is_flat():
                    drifted_up = self._grid_dir == 1 and close > self._anchor_px * math.pow(1.0 + self._step_pct, 2)
                    drifted_dn = self._grid_dir == -1 and close < self._anchor_px / math.pow(1.0 + self._step_pct, 2)
                    if drifted_up or drifted_dn:
                        self.cancel_all_orders(self.config.instrument_id)
                        self._slots.clear()
                        self._init_grid(close, ema_val, atr_val, er_val)
                        action = "TRAIL_REANCHOR"
                if action == "HOLD":
                    placed_entries = 0
                    for slot in self._slots:
                        if not slot.filled and slot.entry_coid is None:
                            if (slot.side == 1 and slot.entry_px < close) or (slot.side == -1 and slot.entry_px > close):
                                if self._place_entry_limit(slot):
                                    placed_entries += 1
                        elif slot.filled and slot.tp_coid is None:
                            if (slot.side == 1 and close < slot.tp_px) or (slot.side == -1 and close > slot.tp_px):
                                self._place_tp_limit(slot)
                    if placed_entries > 0:
                        action = f"REPLACED({placed_entries})"
        else:
            if self._cooldown_left > 0:
                self._cooldown_left -= 1
                action = f"COOLDOWN({self._cooldown_left})"
            else:
                self._init_grid(close, ema_val, atr_val, er_val)
                if self._slots:
                    action = "GRID_INIT"

        if self.config.live_logging:
            eq_now = self.pod_equity_usdt(mark_price=close)
            pos_str = "LONG" if self.pod_is_long() else ("SHORT" if self.pod_is_short() else "FLAT")
            dir_str = "LONG" if self._grid_dir == 1 else ("SHORT" if self._grid_dir == -1 else "NONE")
            filled_cnt = sum(1 for s in self._slots if s.filled)
            self.log.info(
                f"{self.log_prefix} BarClose close={close:.4f} | "
                f"EMA={ema_val:.4f} | ER={er_val:.3f} | step={self._step_pct * 100.0:.2f}% | "
                f"grid={dir_str}({filled_cnt}/{len(self._slots)}) | pos={pos_str} | eq={eq_now:.2f} | {action}"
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
        self.ema.reset()
        self.atr.reset()
        self.er.reset()
        self._slots.clear()
        self._grid_dir = 0
        self._anchor_px = 0.0
        self._cooldown_left = 0
        self.reset_pod_runtime()
