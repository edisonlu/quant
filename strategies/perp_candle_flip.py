"""Perpetual futures Strategy B: 15M first-candle flip with trend/engulfing filters and ROI TP/SL."""

from __future__ import annotations

from collections import deque

from nautilus_trader.config import PositiveInt
from nautilus_trader.core.correctness import PyCondition
from nautilus_trader.indicators import AverageTrueRange
from nautilus_trader.indicators import ExponentialMovingAverage
from nautilus_trader.model.data import Bar
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce

from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.base import floor_order_qty


class PerpCandleFlipConfig(BasePodStrategyConfig, kw_only=True, frozen=True):
    """Configuration for :class:`PerpCandleFlip`."""

    leverage: float = 3.0
    tp_roi_pct: float = 0.10
    sl_roi_pct: float = 0.15
    margin_fraction: float = 0.35
    ema_period: int = 200
    atr_period: PositiveInt = 14
    min_body_atr: float = 0.5
    min_streak: PositiveInt = 1
    require_engulfing: bool = True
    min_vol_ratio: float = 0.0


class PerpCandleFlip(BasePodStrategy):
    """Trend-filtered first bullish/bearish flip strategy with fixed margin ROI TP/SL."""

    def __init__(self, config: PerpCandleFlipConfig) -> None:
        PyCondition.is_true(config.leverage >= 1.0, "leverage must be >= 1.0")
        PyCondition.is_true(config.tp_roi_pct > 0.0, "tp_roi_pct must be > 0")
        PyCondition.is_true(0.0 < config.sl_roi_pct <= 0.95, "sl_roi_pct must be in (0, 0.95]")
        PyCondition.is_true(0.0 < config.margin_fraction <= 1.0, "margin_fraction must be in (0, 1.0]")
        PyCondition.is_true(config.ema_period >= 0, "ema_period must be >= 0")
        super().__init__(config)

        self.ema = ExponentialMovingAverage(max(2, config.ema_period))
        self.atr = AverageTrueRange(config.atr_period)

        self._prev_dir: int = 0
        self._prev_streak: int = 0
        self._prev_body: float = 0.0
        self._vol_window: deque[float] = deque(maxlen=20)
        self._entry_price: float | None = None

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"{self.log_prefix} Instrument not found: {self.config.instrument_id}")
            self.stop()
            return

        self._init_pod_ledger()
        self.register_indicator_for_bars(self.config.bar_type, self.ema)
        self.register_indicator_for_bars(self.config.bar_type, self.atr)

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

    def _seed_candle_history(self, bars: list[Bar]) -> None:
        self._prev_dir = 0
        self._prev_streak = 0
        self._prev_body = 0.0
        self._vol_window.clear()
        for bar in sorted(bars, key=lambda b: b.ts_event):
            if bar.is_single_price():
                continue
            o_px = float(bar.open)
            c_px = float(bar.close)
            cur_dir = 1 if c_px > o_px else (-1 if c_px < o_px else 0)
            if cur_dir != 0 and cur_dir == self._prev_dir:
                self._prev_streak += 1
            elif cur_dir != 0:
                self._prev_streak = 1
            else:
                self._prev_streak = 0
            self._prev_dir = cur_dir
            self._prev_body = abs(c_px - o_px)
            self._vol_window.append(float(bar.volume))

    def _on_historical_bars_loaded(self, _request_id: object) -> None:
        closed_bars = self._closed_cached_bars()
        if closed_bars:
            self.ema.reset()
            self.atr.reset()
            for bar in closed_bars:
                self.ema.handle_bar(bar)
                self.atr.handle_bar(bar)
            self._seed_candle_history(closed_bars)

        bar_count = len(closed_bars) if closed_bars else self.cache.bar_count(self.config.bar_type)
        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Historical warmup finished "
                f"(initialized={self.indicators_initialized()}, bars={bar_count}, "
                f"prev_dir={self._prev_dir}, streak={self._prev_streak})."
            )
        self.subscribe_bars(self.config.bar_type)
        if closed_bars:
            self._start_bar_watchdog(int(closed_bars[-1].ts_event))

    def _sync_entry_price(self) -> float | None:
        if self.is_pod_isolated and self._ledger is not None:
            if self._entry_price is None and self._ledger.entry_price is not None:
                self._entry_price = self._ledger.entry_price
            return self._entry_price
        if self._entry_price is None:
            open_positions = self.cache.positions_open(instrument_id=self.config.instrument_id)
            if open_positions:
                self._entry_price = float(open_positions[0].avg_px_open)
        return self._entry_price

    def _submit_market_entry(self, side: OrderSide, price: float, atr_val: float) -> float | None:
        if self.instrument is None:
            return None
        equity = self.pod_equity_usdt(mark_price=price)
        if equity <= 1.0:
            return None

        notional = equity * self.config.margin_fraction * self.config.leverage
        mult = self._instrument_multiplier()
        raw_qty = notional / (price * mult)
        qty_dec = floor_order_qty(raw_qty, price, self.instrument)
        if qty_dec is None:
            return None

        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
        )
        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Submitting {side.name} qty={qty_dec} "
                f"(lev={self.config.leverage:.1f}x, frac={self.config.margin_fraction:.2f}, "
                f"eq={equity:.2f}, close={price:.4f}, atr={atr_val:.4f})"
            )
        self.submit_order(order)
        self._entry_price = price
        return float(qty_dec)

    def on_bar(self, bar: Bar) -> None:
        if not self.indicators_initialized() or bar.is_single_price():
            return
        if not self._accept_bar_once(bar):
            return

        open_px = float(bar.open)
        high = float(bar.high)
        low = float(bar.low)
        close = float(bar.close)
        vol = float(bar.volume)
        atr_val = float(self.atr.value)
        ema_val = float(self.ema.value)
        cur_dir = 1 if close > open_px else (-1 if close < open_px else 0)
        cur_body = abs(close - open_px)
        body_atr = (cur_body / atr_val) if atr_val > 0 else 0.0
        vol_ma20 = (sum(self._vol_window) / len(self._vol_window)) if len(self._vol_window) >= 5 else 0.0
        prev_streak_snap = self._prev_streak

        if bar.ts_event < self.trading_start_ns:
            self._prev_streak = (self._prev_streak + 1 if cur_dir == self._prev_dir else 1) if cur_dir else 0
            self._prev_dir, self._prev_body = cur_dir, cur_body
            self._vol_window.append(vol)
            return
        if self.check_pod_daily_loss_limit(bar, close):
            self._entry_price = None

        action = "HOLD"
        if not self.pod_is_flat():
            entry_px = self._sync_entry_price()
            if entry_px is not None and entry_px > 0:
                lev = max(1.0, float(self.config.leverage))
                tp_move = float(self.config.tp_roi_pct) / lev
                sl_move = min(float(self.config.sl_roi_pct) / lev, 0.90 / lev)

                if self.pod_is_long():
                    if low <= entry_px * (1.0 - sl_move):
                        self.close_pod_position(close)
                        self._entry_price = None
                        action = "STOP_LOSS_LONG"
                    elif high >= entry_px * (1.0 + tp_move):
                        self.close_pod_position(close)
                        self._entry_price = None
                        action = "TAKE_PROFIT_LONG"
                elif self.pod_is_short():
                    if high >= entry_px * (1.0 + sl_move):
                        self.close_pod_position(close)
                        self._entry_price = None
                        action = "STOP_LOSS_SHORT"
                    elif low <= entry_px * (1.0 - tp_move):
                        self.close_pod_position(close)
                        self._entry_price = None
                        action = "TAKE_PROFIT_SHORT"

                if action != "HOLD" and self.config.live_logging:
                    self.log.info(
                        f"{self.log_prefix} TP/SL triggered: {action} "
                        f"(entry={entry_px:.4f}, high={high:.4f}, low={low:.4f}, close={close:.4f})"
                    )
        elif not self._halted_today:
            flip_long = self._prev_dir == -1 and cur_dir == 1 and prev_streak_snap >= self.config.min_streak
            flip_short = self._prev_dir == 1 and cur_dir == -1 and prev_streak_snap >= self.config.min_streak
            trend_long = (self.config.ema_period <= 0) or (close > ema_val)
            trend_short = (self.config.ema_period <= 0) or (close < ema_val)
            body_ok = atr_val > 0 and cur_body >= self.config.min_body_atr * atr_val
            engulf_ok = (not self.config.require_engulfing) or (cur_body > self._prev_body)
            vol_ok = (self.config.min_vol_ratio <= 0.0) or (vol_ma20 > 0 and vol >= self.config.min_vol_ratio * vol_ma20)

            if flip_long and trend_long and body_ok and engulf_ok and vol_ok:
                qty_sent = self._submit_market_entry(OrderSide.BUY, close, atr_val)
                action = f"OPEN_BUY(qty={qty_sent})" if qty_sent is not None else "SKIP_SMALL_QTY"
            elif flip_short and trend_short and body_ok and engulf_ok and vol_ok:
                qty_sent = self._submit_market_entry(OrderSide.SELL, close, atr_val)
                action = f"OPEN_SELL(qty={qty_sent})" if qty_sent is not None else "SKIP_SMALL_QTY"
        elif self._halted_today:
            action = "HALTED_TODAY"

        if self.config.live_logging:
            eq_now = self.pod_equity_usdt(mark_price=close)
            pos_str = "LONG" if self.pod_is_long() else ("SHORT" if self.pod_is_short() else "FLAT")
            self.log.info(
                f"{self.log_prefix} BarClose close={close:.4f} | "
                f"EMA={ema_val:.4f} | body_atr={body_atr:.2f} | streak={prev_streak_snap} | "
                f"pos={pos_str} | eq={eq_now:.2f} | {action}"
            )

        if cur_dir != 0 and cur_dir == self._prev_dir:
            self._prev_streak += 1
        elif cur_dir != 0:
            self._prev_streak = 1
        else:
            self._prev_streak = 0
        self._prev_dir = cur_dir
        self._prev_body = cur_body
        self._vol_window.append(vol)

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
        self._prev_dir = 0
        self._prev_streak = 0
        self._prev_body = 0.0
        self._vol_window.clear()
        self._entry_price = None
        self.reset_pod_runtime()
