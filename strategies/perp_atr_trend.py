"""Perpetual futures strategies: ATR trend-following (Strategy A) and baseline EMA cross."""

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal

import pandas as pd

from nautilus_trader.config import PositiveInt
from nautilus_trader.config import StrategyConfig
from nautilus_trader.core.correctness import PyCondition
from nautilus_trader.indicators import AverageTrueRange
from nautilus_trader.indicators import DonchianChannel
from nautilus_trader.indicators import EfficiencyRatio
from nautilus_trader.indicators import ExponentialMovingAverage
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.instruments import Instrument
from nautilus_trader.trading.strategy import Strategy

from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.base import floor_order_qty

_floor_order_qty = floor_order_qty


class PerpATRTrendConfig(BasePodStrategyConfig, frozen=True):
    """Configuration for :class:`PerpATRTrend`."""

    donchian_period: PositiveInt = 20
    er_period: PositiveInt = 14
    er_threshold: float = 0.28
    regime_ema_period: PositiveInt = 100
    atr_period: PositiveInt = 14
    risk_per_trade: float = 0.015
    stop_atr_mult: float = 2.5
    trail_atr_mult: float = 3.0
    max_leverage: float = 2.0


class PerpATRTrend(BasePodStrategy):
    """Long/short Donchian + EfficiencyRatio + EMA regime trend strategy with ATR sizing & Chandelier stop."""

    def __init__(self, config: PerpATRTrendConfig) -> None:
        super().__init__(config)
        self.dc = DonchianChannel(config.donchian_period)
        self.er = EfficiencyRatio(config.er_period)
        self.regime_ema = ExponentialMovingAverage(config.regime_ema_period)
        self.atr = AverageTrueRange(config.atr_period)

        self._prev_dc_upper: float | None = None
        self._prev_dc_lower: float | None = None
        self._entry_price: float | None = None
        self._extreme_price: float | None = None

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"{self.log_prefix} Could not find instrument for {self.config.instrument_id}")
            self.stop()
            return

        self._init_pod_ledger()
        if self.is_pod_isolated and self._ledger is not None:
            self._entry_price = self._ledger.entry_price
            self._extreme_price = self._ledger.extreme_price
            if self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} Pod ledger ready: initial={self._ledger.initial_capital_usdt:.2f} USDT, "
                    f"eq={self._ledger.equity_usdt():.2f} USDT, virtual_qty={self._ledger.virtual_qty:.4f}"
                )

        self.register_indicator_for_bars(self.config.bar_type, self.dc)
        self.register_indicator_for_bars(self.config.bar_type, self.er)
        self.register_indicator_for_bars(self.config.bar_type, self.regime_ema)
        self.register_indicator_for_bars(self.config.bar_type, self.atr)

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
        should_catchup = False
        prev_upper: float | None = None
        prev_lower: float | None = None
        bar_age_sec = 0.0

        if len(closed_bars) >= 2:
            self.dc.reset()
            self.er.reset()
            self.regime_ema.reset()
            self.atr.reset()
            for bar in closed_bars[:-1]:
                self.dc.handle_bar(bar)
                self.er.handle_bar(bar)
                self.regime_ema.handle_bar(bar)
                self.atr.handle_bar(bar)

            if self.dc.initialized:
                prev_upper = float(self.dc.upper)
                prev_lower = float(self.dc.lower)

            last_closed = closed_bars[-1]
            self.dc.handle_bar(last_closed)
            self.er.handle_bar(last_closed)
            self.regime_ema.handle_bar(last_closed)
            self.atr.handle_bar(last_closed)

            period_sec = max(1, int(self.config.bar_type.spec.timedelta.total_seconds()))
            bar_close_sec = (int(last_closed.ts_event) // 1_000_000_000) + period_sec
            bar_age_sec = self.clock.utc_now().timestamp() - bar_close_sec
            catchup_max_sec = min(period_sec * 0.5, 3600.0)
            persisted_last_ts = self._ledger.last_bar_ts_ns if self._ledger is not None else 0
            should_catchup = (
                self.indicators_initialized()
                and self.pod_is_flat()
                and not self._halted_today
                and int(last_closed.ts_event) > persisted_last_ts
                and 0.0 <= bar_age_sec <= catchup_max_sec
                and prev_upper is not None
                and prev_lower is not None
            )

            if self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} Historical warmup finished "
                    f"(initialized={self.indicators_initialized()}, closed_bars={len(closed_bars)}, catchup={should_catchup})."
                )
            self.subscribe_bars(self.config.bar_type)

            if should_catchup:
                self._prev_dc_upper = prev_upper
                self._prev_dc_lower = prev_lower
                self._last_processed_bar_ts_ns = int(closed_bars[-2].ts_event)
                if self.config.live_logging:
                    ts_str = pd.Timestamp(int(last_closed.ts_event), unit="ns", tz="UTC").isoformat()
                    self.log.info(
                        f"{self.log_prefix} Startup catch-up: evaluating recently closed bar "
                        f"ts={ts_str} (age={bar_age_sec:.0f}s)."
                    )
                self.on_bar(last_closed)
            elif self.dc.initialized:
                self._prev_dc_upper = float(self.dc.upper)
                self._prev_dc_lower = float(self.dc.lower)

            self._start_bar_watchdog(int(last_closed.ts_event))
            return

        if self.dc.initialized:
            self._prev_dc_upper = float(self.dc.upper)
            self._prev_dc_lower = float(self.dc.lower)
        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Historical warmup finished "
                f"(initialized={self.indicators_initialized()}, bars={self.cache.bar_count(self.config.bar_type)})."
            )
        self.subscribe_bars(self.config.bar_type)
        if closed_bars:
            self._start_bar_watchdog(int(closed_bars[-1].ts_event))

    def _current_equity_usdt(self, mark_price: float | None = None) -> float:
        return self.pod_equity_usdt(mark_price=mark_price)

    def _sync_open_entry(self, high: float, low: float) -> None:
        if self.is_pod_isolated and self._ledger is not None:
            if self._entry_price is None and self._ledger.entry_price is not None:
                self._entry_price = self._ledger.entry_price
            if self._extreme_price is None and self._entry_price is not None:
                self._extreme_price = high if self.pod_is_long() else low
            return
        if self._entry_price is None:
            open_positions = self.cache.positions_open(instrument_id=self.config.instrument_id)
            if open_positions:
                self._entry_price = float(open_positions[0].avg_px_open)
                self._extreme_price = high if open_positions[0].is_long else low

    def on_bar(self, bar: Bar) -> None:
        if not self.indicators_initialized() or bar.is_single_price():
            return
        if not self._accept_bar_once(bar):
            return

        close = float(bar.close)
        high = float(bar.high)
        low = float(bar.low)
        atr_val = float(self.atr.value)

        if bar.ts_event < self.trading_start_ns:
            self._prev_dc_upper = float(self.dc.upper)
            self._prev_dc_lower = float(self.dc.lower)
            return
        if self.check_pod_daily_loss_limit(bar, close):
            self._entry_price = None
            self._extreme_price = None

        if self._prev_dc_upper is None or self._prev_dc_lower is None:
            self._prev_dc_upper = float(self.dc.upper)
            self._prev_dc_lower = float(self.dc.lower)
            return

        er_val = float(self.er.value)
        ema_val = float(self.regime_ema.value)
        action = "HOLD"

        if self.pod_is_long():
            self._sync_open_entry(high, low)
            if self._entry_price is not None:
                self._extreme_price = max(self._extreme_price or high, high)
                if self.is_pod_isolated and self._ledger is not None:
                    self._ledger.extreme_price = self._extreme_price
                stop_px = max(
                    self._entry_price - self.config.stop_atr_mult * atr_val,
                    self._extreme_price - self.config.trail_atr_mult * atr_val,
                )
                if close <= stop_px:
                    action = f"CLOSE_LONG(stop={stop_px:.4f})"
                    if self.config.live_logging:
                        self.log.info(
                            f"{self.log_prefix} LONG trailing stop triggered: "
                            f"close={close:.4f} <= stop={stop_px:.4f}"
                        )
                    self.close_pod_position(close)
                    self._entry_price = None
                    self._extreme_price = None
        elif self.pod_is_short():
            self._sync_open_entry(high, low)
            if self._entry_price is not None:
                self._extreme_price = min(self._extreme_price or low, low)
                if self.is_pod_isolated and self._ledger is not None:
                    self._ledger.extreme_price = self._extreme_price
                stop_px = min(
                    self._entry_price + self.config.stop_atr_mult * atr_val,
                    self._extreme_price + self.config.trail_atr_mult * atr_val,
                )
                if close >= stop_px:
                    action = f"CLOSE_SHORT(stop={stop_px:.4f})"
                    if self.config.live_logging:
                        self.log.info(
                            f"{self.log_prefix} SHORT trailing stop triggered: "
                            f"close={close:.4f} >= stop={stop_px:.4f}"
                        )
                    self.close_pod_position(close)
                    self._entry_price = None
                    self._extreme_price = None
        elif self.pod_is_flat() and not self._halted_today:
            self._entry_price = None
            self._extreme_price = None

            side: OrderSide | None = None
            if (
                close > self._prev_dc_upper
                and close > ema_val
                and er_val >= self.config.er_threshold
            ):
                side = OrderSide.BUY
            elif (
                close < self._prev_dc_lower
                and close < ema_val
                and er_val >= self.config.er_threshold
            ):
                side = OrderSide.SELL

            if side is not None and atr_val > 0.0:
                equity = self._current_equity_usdt(close)
                stop_dist = self.config.stop_atr_mult * atr_val
                mult = self._instrument_multiplier()
                raw_qty = (equity * self.config.risk_per_trade) / (stop_dist * mult)
                lev_cap_qty = (equity * self.config.max_leverage) / (close * mult)
                qty_dec = floor_order_qty(min(raw_qty, lev_cap_qty), close, self.instrument)
                if qty_dec is not None:
                    action = f"OPEN_{side.name}(qty={qty_dec})"
                    if self.config.live_logging:
                        self.log.info(
                            f"{self.log_prefix} Submitting {side.name} qty={qty_dec} "
                            f"(mult={mult}, eq={equity:.2f}, close={close:.4f}, er={er_val:.3f}, atr={atr_val:.4f})"
                        )
                    order = self.order_factory.market(
                        instrument_id=self.config.instrument_id,
                        order_side=side,
                        quantity=self.instrument.make_qty(qty_dec),
                        time_in_force=TimeInForce.IOC,
                    )
                    self.submit_order(order)
                    self._entry_price = close
                    self._extreme_price = high if side == OrderSide.BUY else low
                else:
                    action = f"SKIP_{side.name}(below_min_qty)"
                    if self.config.live_logging:
                        self.log.warning(
                            f"{self.log_prefix} Signal {side.name} skipped: "
                            f"sized qty below min_quantity={self.instrument.min_quantity} (eq={equity:.2f})"
                        )
        elif self._halted_today:
            action = "HALTED_TODAY"

        if self.config.live_logging:
            eq_now = self._current_equity_usdt(close)
            pos_str = (
                "LONG" if self.pod_is_long() else ("SHORT" if self.pod_is_short() else "FLAT")
            )
            self.log.info(
                f"{self.log_prefix} BarClose close={close:.4f} | "
                f"DC=[{self._prev_dc_lower:.4f},{self._prev_dc_upper:.4f}] | "
                f"EMA={ema_val:.4f} | ER={er_val:.3f} | pos={pos_str} | eq={eq_now:.2f} | {action}"
            )

        self._prev_dc_upper = float(self.dc.upper)
        self._prev_dc_lower = float(self.dc.lower)

    def on_stop(self) -> None:
        self._stop_bar_watchdog()
        self.cancel_all_orders(self.config.instrument_id)
        if self.config.close_positions_on_stop:
            last_bar = self.cache.bar(self.config.bar_type)
            last_px = float(last_bar.close) if last_bar is not None else 0.0
            self.close_pod_position(last_px)
        self.unsubscribe_bars(self.config.bar_type)

    def on_reset(self) -> None:
        self.dc.reset()
        self.er.reset()
        self.regime_ema.reset()
        self.atr.reset()
        self._prev_dc_upper = None
        self._prev_dc_lower = None
        self._entry_price = None
        self._extreme_price = None
        self.reset_pod_runtime()


class PerpEMACrossConfig(StrategyConfig, frozen=True):
    """Configuration for :class:`PerpEMACross` baseline."""

    instrument_id: InstrumentId
    bar_type: BarType
    fast: PositiveInt = 20
    slow: PositiveInt = 50
    target_leverage: float = 1.0
    close_positions_on_stop: bool = True


class PerpEMACross(Strategy):
    """Naïve long/short EMA crossover baseline for perpetual futures."""

    def __init__(self, config: PerpEMACrossConfig) -> None:
        PyCondition.is_true(config.fast < config.slow, "fast must be < slow")
        super().__init__(config)
        self.instrument: Instrument | None = None
        self.fast_ema = ExponentialMovingAverage(config.fast)
        self.slow_ema = ExponentialMovingAverage(config.slow)
        self._prev_sign: int | None = None

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.stop()
            return
        self.register_indicator_for_bars(self.config.bar_type, self.fast_ema)
        self.register_indicator_for_bars(self.config.bar_type, self.slow_ema)
        self.subscribe_bars(self.config.bar_type)

    def _submit_side(self, side: OrderSide, price: float) -> None:
        account = self.portfolio.account(self.config.instrument_id.venue)
        if account is None:
            return
        bal = account.balance_total(USDT)
        equity = float(bal.as_decimal()) if bal is not None else 0.0
        raw_qty = (equity * self.config.target_leverage) / price
        qty_dec = _floor_order_qty(raw_qty, price, self.instrument)
        if qty_dec is None:
            return
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
        )
        self.submit_order(order)

    def on_bar(self, bar: Bar) -> None:
        if not self.indicators_initialized() or bar.is_single_price():
            return

        diff = self.fast_ema.value - self.slow_ema.value
        if diff == 0.0:
            return
        curr_sign = 1 if diff > 0.0 else -1
        if self._prev_sign is None:
            self._prev_sign = curr_sign
            return

        close = float(bar.close)
        if self._prev_sign < 0 < curr_sign:
            if not self.portfolio.is_flat(self.config.instrument_id):
                self.close_all_positions(self.config.instrument_id)
            self._submit_side(OrderSide.BUY, close)
        elif self._prev_sign > 0 > curr_sign:
            if not self.portfolio.is_flat(self.config.instrument_id):
                self.close_all_positions(self.config.instrument_id)
            self._submit_side(OrderSide.SELL, close)

        self._prev_sign = curr_sign

    def on_stop(self) -> None:
        self.cancel_all_orders(self.config.instrument_id)
        if self.config.close_positions_on_stop:
            self.close_all_positions(self.config.instrument_id)
        self.unsubscribe_bars(self.config.bar_type)

    def on_reset(self) -> None:
        self.fast_ema.reset()
        self.slow_ema.reset()
        self._prev_sign = None
