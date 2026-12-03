"""Long-only EMA crossover strategy for spot crypto backtesting."""

from __future__ import annotations

from decimal import Decimal

from nautilus_trader.config import PositiveInt
from nautilus_trader.config import StrategyConfig
from nautilus_trader.core.correctness import PyCondition
from nautilus_trader.indicators import ExponentialMovingAverage
from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.instruments import Instrument
from nautilus_trader.trading.strategy import Strategy


class EMACrossLongConfig(StrategyConfig, frozen=True):
    """Configuration for :class:`EMACrossLong`."""

    instrument_id: InstrumentId
    bar_type: BarType
    fast: PositiveInt = 10
    slow: PositiveInt = 30
    trade_size: Decimal = Decimal("0.01")
    close_positions_on_stop: bool = True


class EMACrossLong(Strategy):
    """Long-only EMA crossover strategy suitable for spot CASH accounts."""

    def __init__(self, config: EMACrossLongConfig) -> None:
        PyCondition.is_true(
            config.fast < config.slow,
            f"{config.fast=} must be less than {config.slow=}",
        )
        super().__init__(config)

        self.instrument: Instrument | None = None
        self.fast_ema = ExponentialMovingAverage(config.fast)
        self.slow_ema = ExponentialMovingAverage(config.slow)
        self._prev_sign: int | None = None

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"Could not find instrument for {self.config.instrument_id}")
            self.stop()
            return

        self.register_indicator_for_bars(self.config.bar_type, self.fast_ema)
        self.register_indicator_for_bars(self.config.bar_type, self.slow_ema)
        self.subscribe_bars(self.config.bar_type)

    def on_bar(self, bar: Bar) -> None:
        if not self.indicators_initialized():
            return

        if bar.is_single_price():
            return

        diff = self.fast_ema.value - self.slow_ema.value
        if diff == 0.0:
            return

        curr_sign = 1 if diff > 0.0 else -1
        if self._prev_sign is None:
            self._prev_sign = curr_sign
            return

        if self._prev_sign < 0 < curr_sign:
            if self.portfolio.is_flat(self.config.instrument_id):
                self._buy_market()
        elif self._prev_sign > 0 > curr_sign:
            if self.portfolio.is_net_long(self.config.instrument_id):
                self.close_all_positions(self.config.instrument_id)

        self._prev_sign = curr_sign

    def _buy_market(self) -> None:
        assert self.instrument is not None
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=OrderSide.BUY,
            quantity=self.instrument.make_qty(self.config.trade_size),
            time_in_force=TimeInForce.IOC,
        )
        self.submit_order(order)

    def on_stop(self) -> None:
        self.cancel_all_orders(self.config.instrument_id)
        if self.config.close_positions_on_stop:
            self.close_all_positions(self.config.instrument_id)
        self.unsubscribe_bars(self.config.bar_type)

    def on_reset(self) -> None:
        self.fast_ema.reset()
        self.slow_ema.reset()
        self._prev_sign = None
