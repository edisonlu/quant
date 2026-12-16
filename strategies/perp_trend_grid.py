"""Perpetual futures Strategy C (G2b): 1H trend-aligned dynamic ATR grid with ER pause & Maker orders."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import json
import math
import os
from pathlib import Path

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
            and not self._slots
            and closed_bars
        ):
            last_close = float(closed_bars[-1].close)
            self._restore_or_init_grid(
                last_close=last_close,
                ema_val=float(self.ema.value),
                atr_val=float(self.atr.value),
                er_val=float(self.er.value),
            )
        if closed_bars:
            self._start_bar_watchdog(int(closed_bars[-1].ts_event))

    def _grid_state_file(self) -> Path | None:
        if not self.config.pod_state_path or not self.config.pod_id:
            return None
        inst_slug = str(self.config.instrument_id).replace(".", "_").replace("-", "_")
        return Path(self.config.pod_state_path).parent / f"grid_{self.config.pod_id}_{inst_slug}.json"

    def _save_grid_state(self) -> None:
        path = self._grid_state_file()
        if path is None:
            return
        payload = {
            "pod_id": self.config.pod_id,
            "instrument_id": str(self.config.instrument_id),
            "grid_dir": int(self._grid_dir),
            "anchor_px": float(self._anchor_px),
            "step_pct": float(self._step_pct),
            "lower_stop": float(self._lower_stop),
            "upper_stop": float(self._upper_stop),
            "cooldown_left": int(self._cooldown_left),
            "slots": [
                {
                    "idx": int(s.idx),
                    "side": int(s.side),
                    "entry_px": float(s.entry_px),
                    "tp_px": float(s.tp_px),
                    "qty": str(s.qty_dec),
                    "filled": bool(s.filled),
                }
                for s in self._slots
            ],
        }
        tmp = path.with_suffix(".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)
        except Exception as exc:
            if self.config.live_logging:
                self.log.warning(f"{self.log_prefix} Failed to save grid snapshot: {exc}")

    def _load_grid_state(self) -> dict | None:
        path = self._grid_state_file()
        if path is None or not path.exists():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return None
            if raw.get("pod_id") != self.config.pod_id or raw.get("instrument_id") != str(self.config.instrument_id):
                return None
            if not isinstance(raw.get("slots"), list):
                return None
            return raw
        except Exception as exc:
            if self.config.live_logging:
                self.log.warning(f"{self.log_prefix} Failed to load grid snapshot: {exc}")
            return None

    def _delete_grid_state(self) -> None:
        path = self._grid_state_file()
        if path is None:
            return
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _round_qty_to_increment(self, raw_qty: float) -> Decimal | None:
        if self.instrument is None:
            return None
        q = abs(float(raw_qty))
        step = float(self.instrument.size_increment)
        precision = self.instrument.size_precision
        if step <= 0:
            return None
        steps = round(q / step)
        if steps <= 0:
            return None
        rounded = round(steps * step, precision)
        return Decimal(f"{rounded:.{precision}f}")

    def _make_recovery_slot(self, side: int, qty_dec: Decimal, entry_px: float, step: float) -> _LiveGridSlot:
        tp_px = entry_px * (1.0 + step) if side == 1 else entry_px / (1.0 + step)
        return _LiveGridSlot(
            idx=0,
            side=side,
            entry_px=entry_px,
            tp_px=tp_px,
            qty_dec=qty_dec,
            filled=True,
        )

    def _restore_or_init_grid(self, last_close: float, ema_val: float, atr_val: float, er_val: float) -> None:
        if self.instrument is None or last_close <= 0:
            return
        v_qty = self.pod_virtual_qty()
        abs_qty = abs(v_qty)
        ledger_dir = 1 if v_qty > 1e-12 else (-1 if v_qty < -1e-12 else 0)
        ledger_entry = (
            float(self._ledger.entry_price)
            if (self._ledger is not None and self._ledger.entry_price is not None and self._ledger.entry_price > 0)
            else last_close
        )
        saved = self._load_grid_state()
        size_inc = float(self.instrument.size_increment)
        er_pause_enabled = float(self.config.er_pause_threshold) < 0.999

        saved_slots = (saved.get("slots") or []) if saved is not None else []
        saved_dir = int(saved.get("grid_dir") or 0) if saved is not None else 0
        can_restore = bool(
            saved is not None
            and saved_slots
            and saved_dir in (1, -1)
            and (ledger_dir == 0 or saved_dir == ledger_dir)
        )

        if can_restore and saved is not None:
            restored: list[_LiveGridSlot] = []
            for item in saved_slots:
                try:
                    restored.append(
                        _LiveGridSlot(
                            idx=int(item["idx"]),
                            side=int(item["side"]),
                            entry_px=float(item["entry_px"]),
                            tp_px=float(item["tp_px"]),
                            qty_dec=Decimal(str(item["qty"])),
                            filled=bool(item.get("filled", False)),
                        )
                    )
                except Exception:
                    restored = []
                    break
            if restored:
                self._grid_dir = saved_dir
                self._anchor_px = float(saved.get("anchor_px") or last_close)
                self._step_pct = float(saved.get("step_pct") or self.config.step_min_pct)
                self._lower_stop = float(saved.get("lower_stop") or 0.0)
                self._upper_stop = float(saved.get("upper_stop") or 0.0)
                self._cooldown_left = int(saved.get("cooldown_left") or 0)
                self._last_reset_reason = ""

                if ledger_dir == 0:
                    self._slots = [s for s in restored if s.idx != 0]
                    for s in self._slots:
                        s.filled = False
                else:
                    covered = 0.0
                    kept: list[_LiveGridSlot] = []
                    filled_ordered = sorted(
                        [s for s in restored if s.filled],
                        key=lambda s: (0 if s.idx == 0 else 1, s.idx),
                    )
                    unfilled_ordered = sorted([s for s in restored if not s.filled], key=lambda s: s.idx)
                    for s in filled_ordered:
                        q = float(s.qty_dec)
                        if covered + q <= abs_qty + size_inc * 0.5:
                            covered += q
                            kept.append(s)
                        else:
                            rem = abs_qty - covered
                            if s.idx == 0 and rem >= size_inc * 0.9:
                                rem_dec = self._round_qty_to_increment(rem)
                                if rem_dec is not None:
                                    s.qty_dec = rem_dec
                                    covered += float(rem_dec)
                                    kept.append(s)
                            elif s.idx != 0:
                                s.filled = False
                                kept.append(s)
                    kept.extend(unfilled_ordered)
                    kept.sort(key=lambda s: (0 if s.idx == 0 else 1, s.idx))
                    self._slots = kept
                    residual = abs_qty - covered
                    if residual >= size_inc * 0.9:
                        rem_dec = self._round_qty_to_increment(residual)
                        if rem_dec is not None:
                            self._slots.insert(0, self._make_recovery_slot(ledger_dir, rem_dec, ledger_entry, self._step_pct))

                tp_placed = 0
                entry_placed = 0
                allow_entries = (not er_pause_enabled) or (er_val < self.config.er_pause_threshold)
                for s in self._slots:
                    if s.filled:
                        if self._place_tp_limit(s, ref_px=last_close):
                            tp_placed += 1
                    elif allow_entries:
                        if (s.side == 1 and s.entry_px < last_close) or (s.side == -1 and s.entry_px > last_close):
                            if self._place_entry_limit(s):
                                entry_placed += 1
                self._save_grid_state()
                if self.config.live_logging:
                    filled_cnt = sum(1 for s in self._slots if s.filled)
                    dir_str = "LONG" if self._grid_dir == 1 else "SHORT"
                    self.log.info(
                        f"{self.log_prefix} Grid restored: dir={dir_str}, filled={filled_cnt}/{len(self._slots)}, "
                        f"tp_placed={tp_placed}, entry_placed={entry_placed}, er={er_val:.3f}"
                    )
                return

        if ledger_dir != 0:
            self._init_grid(
                anchor_px=last_close,
                ema_val=ema_val,
                atr_val=atr_val,
                er_val=er_val,
                forced_dir=ledger_dir,
            )
            qty_dec = self._round_qty_to_increment(abs_qty)
            if qty_dec is not None:
                rec_slot = self._make_recovery_slot(ledger_dir, qty_dec, ledger_entry, self._step_pct)
                self._slots.insert(0, rec_slot)
                tp_ok = self._place_tp_limit(rec_slot, ref_px=last_close)
                self._save_grid_state()
                if self.config.live_logging:
                    dir_str = "LONG" if ledger_dir == 1 else "SHORT"
                    self.log.info(
                        f"{self.log_prefix} Grid recovered orphan position: dir={dir_str}, "
                        f"qty={qty_dec}, entry={ledger_entry:.4f}, tp={rec_slot.tp_px:.4f}, tp_placed={tp_ok}"
                    )
            return

        if saved is not None and int(saved.get("cooldown_left") or 0) > 0 and not saved_slots:
            self._cooldown_left = int(saved.get("cooldown_left") or 0)
            if self.config.live_logging:
                self.log.info(f"{self.log_prefix} Grid cooldown restored: cooldown={self._cooldown_left} bars")
            return

        self._init_grid(
            anchor_px=last_close,
            ema_val=ema_val,
            atr_val=atr_val,
            er_val=er_val,
        )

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

    def _place_tp_limit(
        self,
        slot: _LiveGridSlot,
        qty_dec: Decimal | None = None,
        ref_px: float | None = None,
    ) -> bool:
        if self.instrument is None or not slot.filled or slot.tp_coid is not None:
            return False
        target_tp = slot.tp_px
        if ref_px is not None and ref_px > 0:
            tick = float(self.instrument.price_increment) if self.instrument.price_increment else 0.01
            if slot.side == 1 and target_tp <= ref_px:
                target_tp = ref_px + tick
            elif slot.side == -1 and target_tp >= ref_px:
                target_tp = max(tick, ref_px - tick)
        px_obj = self._make_price(target_tp)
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

    def _init_grid(
        self,
        anchor_px: float,
        ema_val: float,
        atr_val: float,
        er_val: float,
        forced_dir: int | None = None,
        place_entries: bool = True,
    ) -> None:
        if self.instrument is None or anchor_px <= 0:
            return
        equity = self.pod_equity_usdt(mark_price=anchor_px)
        if equity <= 1.0:
            return

        if forced_dir in (1, -1):
            grid_dir = int(forced_dir)
        else:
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
        if place_entries and ((not er_pause_enabled) or er_val < self.config.er_pause_threshold):
            for slot in self._slots:
                if self._place_entry_limit(slot):
                    placed += 1
        self._save_grid_state()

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
        if self._cooldown_left > 0:
            self._save_grid_state()
        else:
            self._delete_grid_state()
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
                return "网格恢复止盈" if slot.idx == 0 else f"网格止盈 L{slot.idx}"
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
                self._place_tp_limit(slot, qty_dec=filled_qty, ref_px=float(event.last_px))
                self._save_grid_state()
                if self.config.live_logging:
                    self.log.info(
                        f"{self.log_prefix} Grid entry filled: L{slot.idx} {'BUY' if slot.side == 1 else 'SELL'} "
                        f"qty={filled_qty} @ {float(event.last_px):.4f} -> placed TP @ {slot.tp_px:.4f}"
                    )
                return
            if slot.tp_coid == coid_str:
                slot.tp_coid = None
                slot.filled = False
                is_recovery = slot.idx == 0
                if is_recovery:
                    self._slots = [s for s in self._slots if s is not slot]
                self._save_grid_state()
                if self.config.live_logging:
                    tag = "recovery " if is_recovery else ""
                    self.log.info(
                        f"{self.log_prefix} Grid {tag}TP filled: L{slot.idx} @ {float(event.last_px):.4f} "
                        f"(step={self._step_pct * 100.0:.2f}%)"
                    )
                if (
                    not is_recovery
                    and self._slots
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

        if bar.ts_event < self.trading_start_ns:
            return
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
                            self._place_tp_limit(slot, ref_px=close)
                    if placed_entries > 0:
                        action = f"REPLACED({placed_entries})"
        else:
            if self._cooldown_left > 0:
                self._cooldown_left -= 1
                self._save_grid_state()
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
