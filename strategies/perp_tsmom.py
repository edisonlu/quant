"""Multi-horizon daily Time-Series Momentum (TSMOM / D5) strategy for perpetual futures."""

from __future__ import annotations

from collections import deque
from decimal import Decimal
import math
from typing import Any

import pandas as pd

from nautilus_trader.config import PositiveInt
from nautilus_trader.model.data import Bar
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.events import OrderFilled

from strategies.base import BasePodStrategy
from strategies.base import BasePodStrategyConfig
from strategies.base import floor_order_qty


def _fmt_px(px: float) -> str:
    if px >= 1000:
        return f"{px:,.1f}"
    if px >= 10:
        return f"{px:.2f}"
    if px >= 1:
        return f"{px:.3f}"
    return f"{px:.4f}"


class PerpTSMOMConfig(BasePodStrategyConfig, frozen=True):
    """Configuration for :class:`PerpTSMOM` (D5 multi-horizon daily momentum)."""

    lookback_1: PositiveInt = 10
    lookback_2: PositiveInt = 20
    lookback_3: PositiveInt = 60
    lookback_4: PositiveInt = 120
    atr_period: PositiveInt = 20
    risk_per_trade: float = 0.03
    stop_atr_mult: float = 2.0
    max_leverage: float = 1.0
    min_rebalance_notional_usdt: float = 5.0


class PerpTSMOM(BasePodStrategy):
    """Multi-horizon daily TSMOM with 4-horizon voting (full / half / flat) and 2x ATR daily-close stop."""

    def __init__(self, config: PerpTSMOMConfig) -> None:
        super().__init__(config)
        self._lookbacks: tuple[int, ...] = (
            int(config.lookback_1),
            int(config.lookback_2),
            int(config.lookback_3),
            int(config.lookback_4),
        )
        self._max_lb: int = max(self._lookbacks)
        self._atr_period: int = max(2, int(config.atr_period))

        self._closes: deque[float] = deque(maxlen=self._max_lb + 5)
        self._trs: deque[float] = deque(maxlen=self._atr_period + 5)
        self._last_atr: float | None = None

        self._base_unit: float = 0.0
        self._stop_price: float | None = None
        self._prev_vote: float = 0.0
        self._pending_open_atr: float | None = None
        self._pending_fill_reason: str = ""

    def _resolve_fill_reason(self, event: OrderFilled, action: str) -> str:
        return self._pending_fill_reason or action

    def on_stop(self) -> None:
        self._stop_bar_watchdog()
        if self.config.close_positions_on_stop and self.instrument is not None and not self.pod_is_flat():
            last_px = self._closes[-1] if self._closes else 0.0
            if last_px > 0.0:
                self._pending_fill_reason = "停止平仓"
                self.close_pod_position(last_px)

    def _is_warmed_up(self) -> bool:
        return len(self._closes) >= self._max_lb + 1 and len(self._trs) >= self._atr_period

    def _push_bar_stats(self, bar: Bar) -> tuple[float, float | None]:
        high = float(bar.high)
        low = float(bar.low)
        close = float(bar.close)
        prev_close = self._closes[-1] if self._closes else None
        if prev_close is None:
            tr = max(0.0, high - low)
        else:
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        self._closes.append(close)
        self._trs.append(tr)
        if len(self._trs) >= self._atr_period:
            recent = list(self._trs)[-self._atr_period :]
            self._last_atr = sum(recent) / len(recent)
        return close, self._last_atr

    def _compute_vote(self) -> tuple[float, list[tuple[int, int]]]:
        closes = list(self._closes)
        cur = closes[-1]
        votes: list[tuple[int, int]] = []
        total = 0
        for lb in self._lookbacks:
            ref = closes[-1 - lb]
            s = 1 if cur > ref else (-1 if cur < ref else 0)
            votes.append((lb, s))
            total += s
        return total / float(len(self._lookbacks)), votes

    def _restore_tsmom_state(self) -> None:
        if not self.is_pod_isolated or self._ledger is None:
            return
        rs = self._ledger.rule_state or {}
        if not isinstance(rs, dict) or rs.get("kind") != "perp_tsmom":
            return
        try:
            self._base_unit = float(rs.get("base_unit", 0.0) or 0.0)
            sp = rs.get("stop_price")
            self._stop_price = float(sp) if sp is not None else None
            self._prev_vote = float(rs.get("prev_vote", 0.0) or 0.0)
        except (TypeError, ValueError):
            self._base_unit = 0.0
            self._stop_price = None
            self._prev_vote = 0.0

    def _pack_tsmom_state(self) -> dict[str, Any]:
        return {
            "kind": "perp_tsmom",
            "base_unit": float(self._base_unit),
            "stop_price": float(self._stop_price) if self._stop_price is not None else None,
            "prev_vote": float(self._prev_vote),
        }

    def _save_tsmom_state(self) -> None:
        if not self.is_pod_isolated or self._ledger is None or self._state_store is None:
            return
        self._ledger.rule_state = self._pack_tsmom_state()
        self._persist_ledger()

    def _before_fill_save(self, event: OrderFilled, qty_before: float, qty_after: float) -> None:
        fill_px = float(event.last_px)
        if abs(qty_before) <= 1e-12 and abs(qty_after) > 1e-12:
            atr = self._pending_open_atr or self._last_atr
            if atr is not None and atr > 0.0:
                self._stop_price = fill_px - math.copysign(self.config.stop_atr_mult * atr, qty_after)
            self._pending_open_atr = None
        elif abs(qty_after) <= 1e-12:
            self._stop_price = None
            self._base_unit = 0.0
            self._pending_open_atr = None
        if self._ledger is not None:
            self._ledger.rule_state = self._pack_tsmom_state()

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"{self.log_prefix} Could not find instrument for {self.config.instrument_id}")
            self.stop()
            return

        self._init_pod_ledger()
        self._restore_tsmom_state()
        if self.is_pod_isolated and self._ledger is not None and self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Pod ledger ready: initial={self._ledger.initial_capital_usdt:.2f} USDT, "
                f"eq={self._ledger.equity_usdt():.2f} USDT, virtual_qty={self._ledger.virtual_qty:.4f}, "
                f"prev_vote={self._prev_vote:+.2f}, stop={self._stop_price}"
            )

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
        bar_age_sec = 0.0

        self._closes.clear()
        self._trs.clear()
        self._last_atr = None

        if len(closed_bars) >= 2:
            for bar in closed_bars[:-1]:
                self._push_bar_stats(bar)

            last_closed = closed_bars[-1]
            period_sec = max(1, int(self.config.bar_type.spec.timedelta.total_seconds()))
            bar_close_sec = (int(last_closed.ts_event) // 1_000_000_000) + period_sec
            bar_age_sec = self.clock.utc_now().timestamp() - bar_close_sec
            catchup_max_sec = min(period_sec * 0.5, 3600.0)
            persisted_last_ts = self._ledger.last_bar_ts_ns if self._ledger is not None else 0
            should_catchup = (
                len(self._closes) >= self._max_lb
                and len(self._trs) >= self._atr_period - 1
                and self.pod_is_flat()
                and not self._halted_today
                and int(last_closed.ts_event) > persisted_last_ts
                and 0.0 <= bar_age_sec <= catchup_max_sec
            )

            if not should_catchup:
                self._push_bar_stats(last_closed)
                self._last_processed_bar_ts_ns = int(last_closed.ts_event)
            else:
                self._last_processed_bar_ts_ns = int(closed_bars[-2].ts_event)

            if self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} Historical warmup finished "
                    f"(initialized={self._is_warmed_up()}, closed_bars={len(closed_bars)}, catchup={should_catchup})."
                )
            self.subscribe_bars(self.config.bar_type)

            if should_catchup:
                if self.config.live_logging:
                    ts_str = pd.Timestamp(int(last_closed.ts_event), unit="ns", tz="UTC").isoformat()
                    self.log.info(
                        f"{self.log_prefix} Startup catch-up: evaluating recently closed bar "
                        f"ts={ts_str} (age={bar_age_sec:.0f}s)."
                    )
                self.on_bar(last_closed)

            self._start_bar_watchdog(int(last_closed.ts_event))
        else:
            for bar in closed_bars:
                self._push_bar_stats(bar)
            if self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} Historical warmup finished "
                    f"(initialized={self._is_warmed_up()}, closed_bars={len(closed_bars)})."
                )
            self.subscribe_bars(self.config.bar_type)
            self._start_bar_watchdog(int(closed_bars[-1].ts_event) if closed_bars else 0)

    def _floor_signed_contracts(self, signed_qty: float, price: float) -> float:
        if self.instrument is None or abs(signed_qty) <= 1e-12:
            return 0.0
        step = float(self.instrument.size_increment)
        if step <= 0.0:
            return 0.0
        lots = math.floor(abs(signed_qty) / step + 1e-10)
        if lots <= 0:
            return 0.0
        precision = self.instrument.size_precision
        rounded = round(lots * step, precision)
        min_qty = float(self.instrument.min_quantity)
        if rounded < min_qty - 1e-12:
            return 0.0
        return math.copysign(rounded, signed_qty)

    def _submit_market_delta(self, signed_delta: float, price: float, reduce_only: bool = False) -> Decimal | None:
        if self.instrument is None or abs(signed_delta) <= 1e-12:
            return None
        qty_dec = floor_order_qty(abs(signed_delta), price, self.instrument)
        if qty_dec is None:
            return None
        side = OrderSide.BUY if signed_delta > 0 else OrderSide.SELL
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=side,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
            reduce_only=reduce_only,
        )
        if reduce_only:
            self._submit_exit(order)
        else:
            self.submit_order(order)
        return qty_dec

    def _format_vote_detail(self, vote: float, votes: list[tuple[int, int]]) -> str:
        parts = [f"{lb}日{'↑' if s > 0 else ('↓' if s < 0 else '=')}" for lb, s in votes]
        tier = "满仓" if abs(vote) >= 0.99 else ("半仓" if abs(vote) >= 0.49 else "空仓")
        direction = "多" if vote > 0 else ("空" if vote < 0 else "平")
        return f"投票{vote:+.2f}({direction}/{tier}: {' '.join(parts)})"

    def _log_bar_close(
        self,
        close: float,
        atr: float,
        eq: float,
        qty: float,
        action: str,
        detail: str,
    ) -> None:
        if not self.config.live_logging:
            return
        pos_str = "FLAT" if abs(qty) <= 1e-12 else ("LONG" if qty > 0 else "SHORT")
        sl_str = f"{self._stop_price:.4f}" if self._stop_price is not None else "-"
        self.log.info(
            f"{self.log_prefix} BarClose close={close:.4f} | ATR={atr:.4f} | SL={sl_str} | "
            f"pos={pos_str} | eq={eq:.2f} | {action} | detail={detail}"
        )

    def on_bar(self, bar: Bar) -> None:
        if self.instrument is None:
            return
        if not self._accept_bar_once(bar):
            return
        bar_ts_ns = int(bar.ts_event)

        close, atr = self._push_bar_stats(bar)
        if not self._is_warmed_up() or atr is None or atr <= 0.0:
            return
        if bar_ts_ns < self.trading_start_ns:
            return

        if self.check_pod_daily_loss_limit(bar, close):
            return

        vote, votes = self._compute_vote()
        vote_desc = self._format_vote_detail(vote, votes)
        qty = self.pod_virtual_qty()
        eq = self.pod_equity_usdt(mark_price=close)
        mult = self._instrument_multiplier()

        if abs(qty) > 1e-12:
            hit_signal_exit = vote * qty <= 0.0
            hit_stop = self._stop_price is not None and (close - self._stop_price) * qty <= 0.0
            if hit_signal_exit or hit_stop:
                reason_code = "SIGNAL_EXIT" if hit_signal_exit else "STOP_LOSS"
                if hit_signal_exit:
                    detail = f"{vote_desc} · 信号反转/归零平仓"
                else:
                    detail = f"收盘{_fmt_px(close)}触发日线止损{_fmt_px(self._stop_price or 0.0)} · {vote_desc}"
                self._pending_fill_reason = detail
                self.close_pod_position(close)
                self._stop_price = None
                self._base_unit = 0.0
                self._prev_vote = 0.0
                self._save_tsmom_state()
                self._log_bar_close(close, atr, eq, qty, reason_code, detail)
                return

        if abs(qty) <= 1e-12:
            if vote == 0.0 or eq <= 0.0:
                self._prev_vote = 0.0
                self._save_tsmom_state()
                self._log_bar_close(close, atr, eq, qty, "HOLD", f"{vote_desc} · 分歧观望")
                return

            risk_unit = (eq * self.config.risk_per_trade) / (self.config.stop_atr_mult * atr * mult)
            cap_unit = (eq * self.config.max_leverage) / (close * mult)
            base_unit = min(cap_unit, risk_unit)
            desired_signed = self._floor_signed_contracts(base_unit * vote, close)

            if abs(desired_signed) <= 1e-12 or abs(desired_signed) * mult * close < self.config.min_rebalance_notional_usdt:
                self._prev_vote = vote
                self._save_tsmom_state()
                self._log_bar_close(close, atr, eq, qty, "HOLD", f"{vote_desc} · 算量低于最小下单额")
                return

            self._base_unit = base_unit
            self._prev_vote = vote
            self._pending_open_atr = atr
            self._stop_price = close - math.copysign(self.config.stop_atr_mult * atr, desired_signed)
            detail = (
                f"{vote_desc} · 初始止损{_fmt_px(self._stop_price)}"
                f"(2×ATR={_fmt_px(self.config.stop_atr_mult * atr)})"
            )
            self._pending_fill_reason = detail
            submitted = self._submit_market_delta(desired_signed, close, reduce_only=False)
            if submitted is None:
                self._base_unit = 0.0
                self._stop_price = None
                self._pending_open_atr = None
            self._save_tsmom_state()
            action = ("OPEN_BUY" if desired_signed > 0 else "OPEN_SELL") + f"(qty={submitted or 0})"
            self._log_bar_close(close, atr, eq, qty, action, detail)
            return

        # Holding same direction: check if vote tier changed (e.g. 0.5 <-> 1.0)
        if abs(vote - self._prev_vote) <= 1e-9:
            sl_txt = f"止损{_fmt_px(self._stop_price)}" if self._stop_price is not None else "止损-"
            self._log_bar_close(close, atr, eq, qty, "HOLD", f"{vote_desc} · {sl_txt} · 持仓不变")
            return

        if self._base_unit <= 0.0:
            # Recover base unit if ledger predates rule_state
            self._base_unit = abs(qty) / max(0.5, abs(self._prev_vote or vote))

        desired_signed = self._floor_signed_contracts(self._base_unit * vote, close)
        delta = desired_signed - qty
        notional_delta = abs(delta) * mult * close
        prev_vote = self._prev_vote
        self._prev_vote = vote

        if abs(delta) <= 1e-12 or notional_delta < self.config.min_rebalance_notional_usdt:
            self._save_tsmom_state()
            self._log_bar_close(close, atr, eq, qty, "HOLD", f"{vote_desc} · 变动低于最小调仓额")
            return

        if delta * qty < 0.0:
            detail = f"{vote_desc} · 信号减弱({prev_vote:+.2f}→{vote:+.2f})减仓"
            self._pending_fill_reason = detail
            self.reduce_pod_position(abs(delta), close)
            action = "REDUCE_LONG" if qty > 0 else "REDUCE_SHORT"
        else:
            detail = f"{vote_desc} · 信号增强({prev_vote:+.2f}→{vote:+.2f})加仓"
            self._pending_fill_reason = detail
            self._submit_market_delta(delta, close, reduce_only=False)
            action = "ADD_BUY" if delta > 0 else "ADD_SELL"

        self._save_tsmom_state()
        self._log_bar_close(close, atr, eq, qty, action, detail)
