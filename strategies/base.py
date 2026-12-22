"""Base strategy class providing independent Pod (独立仓) ledger, virtual position tracking,
daily loss circuit breaker, and contract-multiplier-aware order sizing.
"""

from __future__ import annotations

import math
import os
from datetime import date
from datetime import datetime
from datetime import timezone
from decimal import Decimal
from pathlib import Path

import pandas as pd

from nautilus_trader.config import PositiveInt
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.events import OrderDenied
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.events import OrderRejected
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.instruments import Instrument
from nautilus_trader.trading.strategy import Strategy

from fills_db import FillsDB
from fills_db import classify_fill_action
from pods_store import PodLedgerState
from pods_store import PodStateStore


def floor_order_qty(
    raw_qty: float,
    price: float,
    instrument: Instrument,
) -> Decimal | None:
    """Floor raw_qty to instrument step and validate min_quantity / min_notional."""
    step = float(instrument.size_increment)
    precision = instrument.size_precision
    if step <= 0 or price <= 0 or raw_qty <= 0:
        return None

    steps = math.floor(raw_qty / step + 1e-12)
    qty = round(steps * step, precision)
    if qty < float(instrument.min_quantity) - 1e-12:
        return None

    if instrument.min_notional is not None:
        min_notional = float(instrument.min_notional.as_decimal())
        mult = float(instrument.multiplier.as_decimal())
        if qty * mult * price < min_notional - 1e-9:
            return None

    return Decimal(f"{qty:.{precision}f}")


class BasePodStrategyConfig(StrategyConfig, kw_only=True, frozen=True):
    """Shared configuration fields for Pod-aware perpetual strategies."""

    instrument_id: InstrumentId
    bar_type: BarType
    pod_id: str = ""
    pod_initial_capital_usdt: float = 0.0
    pod_state_path: str = ""
    close_positions_on_stop: bool = True
    request_historical_bars: bool = False
    warmup_lookback_hours: PositiveInt = 500
    daily_loss_limit_pct: float = 0.0
    live_logging: bool = False
    use_uuid_client_order_ids: bool = True
    use_hyphens_in_client_order_ids: bool = False


class BasePodStrategy(Strategy):
    """Base strategy with optional per-pod isolated capital & virtual position ledger.

    When ``pod_id`` is non-empty and ``pod_initial_capital_usdt > 0``:
      - Equity is tracked independently as ``initial + realized - fees + unrealized``.
      - Position state is tracked per-strategy via ``on_order_filled`` so multiple pods
        never interfere with each other on OKX's NETTING execution client.
      - Closing a position submits an exact opposite-side order for this pod's own qty
        rather than ``close_all_positions(instrument_id)``.

    When ``pod_id`` is empty (legacy mode), it falls back to account-level portfolio
    queries for 100% backward compatibility with existing single-strategy scripts.
    """

    def __init__(self, config: BasePodStrategyConfig) -> None:
        super().__init__(config)
        self.instrument: Instrument | None = None
        self._ledger: PodLedgerState | None = None
        self._state_store: PodStateStore | None = None
        self._day_date: date | None = None
        self._day_start_equity: float | None = None
        self._halted_today: bool = False
        self._last_processed_bar_ts_ns: int = 0
        self._watchdog_timer_name: str = ""
        self._backfill_in_flight: bool = False
        self._backfill_started_ts: float = 0.0

    @property
    def is_pod_isolated(self) -> bool:
        return bool(self.config.pod_id and self.config.pod_initial_capital_usdt > 0.0)

    @property
    def log_prefix(self) -> str:
        if self.config.pod_id:
            return f"[{self.config.pod_id}|{self.config.instrument_id}]"
        return f"[{self.config.instrument_id}]"

    # Backtests feed earlier bars to indicators without allowing any trade.
    trading_start_ns = 0

    def _init_pod_ledger(self) -> None:
        if not self.is_pod_isolated:
            self._ledger = None
            self._state_store = None
            return
        if self.config.pod_state_path:
            from pathlib import Path

            self._state_store = PodStateStore(Path(self.config.pod_state_path))
            self._ledger = self._state_store.load_or_init(
                pod_id=self.config.pod_id,
                instrument_id=str(self.config.instrument_id),
                initial_capital_usdt=self.config.pod_initial_capital_usdt,
            )
            if self._ledger.reconciliation:
                raise ValueError("存在待对账订单，已禁止启动")
        else:
            self._state_store = None
            self._ledger = PodLedgerState(
                pod_id=self.config.pod_id,
                instrument_id=str(self.config.instrument_id),
                initial_capital_usdt=self.config.pod_initial_capital_usdt,
            )

    def _persist_ledger(self) -> None:
        if self._state_store is not None and self._ledger is not None:
            self._state_store.save(self._ledger)

    def _fills_db_path(self) -> Path | None:
        if self.config.pod_state_path:
            return Path(self.config.pod_state_path).parent / "quant.db"
        return None

    def _resolve_fill_reason(self, event: OrderFilled, action: str) -> str:
        return ""

    def _instrument_multiplier(self) -> float:
        if self.instrument is None:
            return 1.0
        return float(self.instrument.multiplier.as_decimal())

    def pod_is_long(self) -> bool:
        if self.is_pod_isolated and self._ledger is not None:
            return self._ledger.virtual_qty > 1e-12
        return self.portfolio.is_net_long(self.config.instrument_id)

    def pod_is_short(self) -> bool:
        if self.is_pod_isolated and self._ledger is not None:
            return self._ledger.virtual_qty < -1e-12
        return self.portfolio.is_net_short(self.config.instrument_id)

    def pod_is_flat(self) -> bool:
        if self.is_pod_isolated and self._ledger is not None:
            return abs(self._ledger.virtual_qty) <= 1e-12
        return self.portfolio.is_flat(self.config.instrument_id)

    def pod_virtual_qty(self) -> float:
        if self.is_pod_isolated and self._ledger is not None:
            return self._ledger.virtual_qty
        return float(self.portfolio.net_position(self.config.instrument_id))

    def pod_equity_usdt(self, mark_price: float | None = None) -> float:
        """Return isolated pod equity in USDT, or account USDT equity in legacy mode."""
        if self.is_pod_isolated and self._ledger is not None:
            return max(
                0.0,
                self._ledger.equity_usdt(
                    mark_price=mark_price,
                    multiplier=self._instrument_multiplier(),
                ),
            )
        venue = self.config.instrument_id.venue
        account = self.portfolio.account(venue)
        if account is None:
            return 0.0
        bal = account.balance_total(USDT)
        eq = float(bal.as_decimal()) if bal is not None else 0.0
        upnls = self.portfolio.unrealized_pnls(venue)
        if upnls and USDT in upnls and upnls[USDT] is not None:
            eq += float(upnls[USDT].as_decimal())
        return eq

    def _submit_exit(self, order) -> None:
        self.submit_order(order)

    def close_pod_position(self, price: float) -> bool:
        """Close only this pod's virtual position (or full instrument position in legacy mode)."""
        if not self.is_pod_isolated or self._ledger is None:
            self.close_all_positions(self.config.instrument_id)
            return True

        qty = self._ledger.virtual_qty
        if abs(qty) <= 1e-12 or self.instrument is None:
            return False

        close_side = OrderSide.SELL if qty > 0 else OrderSide.BUY
        qty_dec = floor_order_qty(abs(qty), price, self.instrument)
        if qty_dec is None:
            # Fallback to exact rounded quantity if below min_notional
            precision = self.instrument.size_precision
            step = float(self.instrument.size_increment)
            steps = round(abs(qty) / step) if step > 0 else 0
            if steps <= 0:
                return False
            qty_dec = Decimal(f"{round(steps * step, precision):.{precision}f}")

        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=close_side,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
            reduce_only=True,
        )
        self._submit_exit(order)
        return True

    def reduce_pod_position(self, qty_to_close: float, price: float) -> bool:
        """Partially close this pod's position by ``qty_to_close``, falling back to full close for dust."""
        if self.instrument is None or qty_to_close <= 0.0:
            return False
        cur_qty = self.pod_virtual_qty()
        abs_cur = abs(cur_qty)
        if abs_cur <= 1e-12:
            return False
        if qty_to_close >= abs_cur - 1e-12:
            return self.close_pod_position(price)

        qty_dec = floor_order_qty(qty_to_close, price, self.instrument)
        if qty_dec is None:
            return False
        remaining = abs_cur - float(qty_dec)
        min_qty = float(self.instrument.min_quantity)
        if remaining < min_qty - 1e-12:
            return self.close_pod_position(price)

        close_side = OrderSide.SELL if cur_qty > 0 else OrderSide.BUY
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=close_side,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
            reduce_only=True,
        )
        self._submit_exit(order)
        return True

    def _before_fill_save(self, event: OrderFilled, qty_before: float, qty_after: float) -> None:
        """Allow strategy-specific state to be written atomically with the fill."""

    def on_order_filled(self, event: OrderFilled) -> None:
        """Update this pod's isolated virtual ledger on every fill belonging to this strategy."""
        if not self.is_pod_isolated or self._ledger is None:
            return
        if event.instrument_id != self.config.instrument_id:
            return

        fill_qty = float(event.last_qty)
        fill_px = float(event.last_px)
        signed_fill = fill_qty if event.order_side == OrderSide.BUY else -fill_qty
        mult = self._instrument_multiplier()

        fee_usdt = 0.0
        if event.commission is not None:
            comm_val = float(event.commission.as_decimal())
            if str(event.commission.currency) == "USDT":
                fee_usdt = comm_val
            else:
                fee_usdt = comm_val * fill_px

        st = self._ledger
        old_qty = st.virtual_qty
        action = classify_fill_action(old_qty, signed_fill)
        realized_val: float | None = None
        if abs(old_qty) <= 1e-12:
            st.virtual_qty = signed_fill
            st.entry_price = fill_px
            st.extreme_price = fill_px
        elif old_qty * signed_fill > 0:
            total_abs = abs(old_qty) + fill_qty
            prev_px = st.entry_price if st.entry_price is not None else fill_px
            st.entry_price = (abs(old_qty) * prev_px + fill_qty * fill_px) / total_abs
            st.virtual_qty = old_qty + signed_fill
        else:
            closed_abs = min(abs(old_qty), fill_qty)
            old_sign = 1.0 if old_qty > 0 else -1.0
            prev_px = st.entry_price if st.entry_price is not None else fill_px
            realized = old_sign * closed_abs * mult * (fill_px - prev_px)
            realized_val = realized
            st.realized_pnl_usdt += realized
            new_qty = old_qty + signed_fill
            if abs(new_qty) <= 1e-12:
                st.virtual_qty = 0.0
                st.entry_price = None
                st.extreme_price = None
                st.trades_count += 1
                if realized > 0:
                    st.wins_count += 1
            elif new_qty * old_qty < 0:
                st.trades_count += 1
                if realized > 0:
                    st.wins_count += 1
                st.virtual_qty = new_qty
                st.entry_price = fill_px
                st.extreme_price = fill_px
            else:
                st.virtual_qty = new_qty

        st.total_fees_usdt += fee_usdt
        self._before_fill_save(event, old_qty, st.virtual_qty)
        self._persist_ledger()

        eq_after = st.equity_usdt(fill_px, mult)
        db_path = self._fills_db_path()
        if db_path is not None:
            try:
                ts_ns = int(getattr(event, "ts_event", 0) or 0)
                if ts_ns > 0:
                    ts_utc = datetime.fromtimestamp(ts_ns / 1_000_000_000.0, tz=timezone.utc).isoformat()
                else:
                    ts_utc = datetime.now(timezone.utc).isoformat()
                inst_str = str(event.instrument_id)
                coin = inst_str.split("-")[0] if "-" in inst_str else ""
                net_pnl_val = (realized_val - fee_usdt) if realized_val is not None else None
                FillsDB(db_path).record_fill(
                    {
                        "ts_utc": ts_utc,
                        "ts_ns": ts_ns,
                        "pod_id": self.config.pod_id,
                        "coin": coin,
                        "instrument_id": inst_str,
                        "strategy_id": os.getenv("QL_POD_STRATEGY_ID") or type(self).__name__,
                        "side": event.order_side.name,
                        "action": action,
                        "reason": self._resolve_fill_reason(event, action),
                        "order_type": event.order_type.name,
                        "liquidity": event.liquidity_side.name,
                        "qty": fill_qty,
                        "price": fill_px,
                        "notional_usdt": fill_qty * mult * fill_px,
                        "fee_usdt": fee_usdt,
                        "realized_pnl_usdt": realized_val,
                        "net_pnl_usdt": net_pnl_val,
                        "pos_before": old_qty,
                        "pos_after": st.virtual_qty,
                        "entry_price_after": st.entry_price,
                        "equity_after": eq_after,
                        "venue_order_id": str(event.venue_order_id),
                        "trade_id": str(event.trade_id),
                        "source": "live",
                    }
                )
            except Exception as exc:
                self.log.warning(f"{self.log_prefix} Failed to persist fill to SQLite: {exc}")

        if self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Fill {event.order_side.name} qty={fill_qty} @ {fill_px:.4f} | "
                f"pod_qty={st.virtual_qty:.4f} | pod_eq={eq_after:.2f} USDT"
            )

    def check_pod_daily_loss_limit(self, bar: Bar, mark_price: float) -> bool:
        """Evaluate UTC daily drawdown limit; returns True if newly tripped on this bar."""
        if self.config.daily_loss_limit_pct <= 0.0:
            return False

        bar_date = pd.Timestamp(bar.ts_event, unit="ns", tz="UTC").date()
        equity_now = self.pod_equity_usdt(mark_price)
        if self._day_date != bar_date:
            self._day_date = bar_date
            self._day_start_equity = equity_now
            self._halted_today = False
            return False

        if (
            not self._halted_today
            and self._day_start_equity is not None
            and self._day_start_equity > 0.0
        ):
            dd_today = (equity_now - self._day_start_equity) / self._day_start_equity
            if dd_today <= -self.config.daily_loss_limit_pct:
                self.log.error(
                    f"{self.log_prefix} Daily loss limit hit ({dd_today * 100:.2f}%, "
                    f"eq={equity_now:.2f} USDT). Closing pod position and halting new entries today."
                )
                self.close_pod_position(mark_price)
                self._halted_today = True
                return True
        return False

    def reset_pod_runtime(self) -> None:
        self._day_date = None
        self._day_start_equity = None
        self._halted_today = False
        self._last_processed_bar_ts_ns = 0
        self._backfill_in_flight = False
        self._backfill_started_ts = 0.0
        if self.is_pod_isolated and not self.config.pod_state_path:
            self._ledger = PodLedgerState(
                pod_id=self.config.pod_id,
                instrument_id=str(self.config.instrument_id),
                initial_capital_usdt=self.config.pod_initial_capital_usdt,
            )

    def _bar_period_ns(self) -> int:
        return max(1, int(self.config.bar_type.spec.timedelta.total_seconds())) * 1_000_000_000

    def _latest_closed_bar_open_ns(self, now_ts: pd.Timestamp | None = None) -> int:
        now = now_ts if now_ts is not None else self.clock.utc_now()
        period_sec = max(1, int(self.config.bar_type.spec.timedelta.total_seconds()))
        cur_open_sec = (int(now.timestamp()) // period_sec) * period_sec
        return (cur_open_sec - period_sec) * 1_000_000_000

    def _closed_cached_bars(self) -> list[Bar]:
        """Return deduplicated, time-sorted cached bars whose period has already closed."""
        cutoff_ns = self._latest_closed_bar_open_ns()
        by_ts: dict[int, Bar] = {}
        for bar in self.cache.bars(self.config.bar_type):
            ts_ns = int(bar.ts_event)
            if ts_ns <= cutoff_ns:
                by_ts[ts_ns] = bar
        return [by_ts[ts] for ts in sorted(by_ts)]

    def _accept_bar_once(self, bar: Bar) -> bool:
        """Deduplicate bars in live mode and persist last processed bar timestamp."""
        if not self.config.request_historical_bars:
            return True
        ts_ns = int(bar.ts_event)
        if ts_ns <= self._last_processed_bar_ts_ns:
            return False
        self._last_processed_bar_ts_ns = ts_ns
        if self._ledger is not None:
            self._ledger.last_bar_ts_ns = ts_ns
            self._persist_ledger()
        return True

    def _start_bar_watchdog(self, last_bar_ts_ns: int) -> None:
        """Start repeating 20s timer to detect and backfill bars missed during WS reconnects."""
        if not self.config.request_historical_bars:
            return
        self._last_processed_bar_ts_ns = max(self._last_processed_bar_ts_ns, int(last_bar_ts_ns))
        if self._ledger is not None and self._last_processed_bar_ts_ns > self._ledger.last_bar_ts_ns:
            self._ledger.last_bar_ts_ns = self._last_processed_bar_ts_ns
            self._persist_ledger()
        self._stop_bar_watchdog()
        self._watchdog_timer_name = f"{self.id}_bar_watchdog"
        self.clock.set_timer(
            name=self._watchdog_timer_name,
            interval=pd.Timedelta(seconds=20),
            callback=self._on_bar_watchdog,
        )

    def _stop_bar_watchdog(self) -> None:
        if self._watchdog_timer_name and self._watchdog_timer_name in self.clock.timer_names:
            self.clock.cancel_timer(self._watchdog_timer_name)

    def _on_bar_watchdog(self, _event: object) -> None:
        if not self.config.request_historical_bars or self._last_processed_bar_ts_ns <= 0:
            return

        now = self.clock.utc_now()
        period_sec = max(1, int(self.config.bar_type.spec.timedelta.total_seconds()))
        period_ns = period_sec * 1_000_000_000
        cur_open_sec = (int(now.timestamp()) // period_sec) * period_sec
        expected_open_ns = (cur_open_sec - period_sec) * 1_000_000_000

        # Wait 20s past bar close so normal WebSocket pushes arrive first.
        if (now.timestamp() - cur_open_sec) < 20.0:
            return
        if self._last_processed_bar_ts_ns >= expected_open_ns:
            return

        if self._backfill_in_flight:
            if (now.timestamp() - self._backfill_started_ts) < 60.0:
                return
            self._backfill_in_flight = False

        self._backfill_in_flight = True
        self._backfill_started_ts = now.timestamp()
        next_open_ns = max(
            self._last_processed_bar_ts_ns + period_ns,
            expected_open_ns - 4 * period_ns,
        )
        start = pd.Timestamp(next_open_ns, unit="ns", tz="UTC") - pd.Timedelta(seconds=1)
        end = pd.Timestamp(expected_open_ns, unit="ns", tz="UTC") + pd.Timedelta(seconds=1)
        if self.config.live_logging:
            last_str = pd.Timestamp(self._last_processed_bar_ts_ns, unit="ns", tz="UTC").isoformat()
            exp_str = pd.Timestamp(expected_open_ns, unit="ns", tz="UTC").isoformat()
            self.log.info(
                f"{self.log_prefix} Bar watchdog detected missed bar(s): "
                f"last={last_str}, expected={exp_str}, requesting REST backfill."
            )
        self.request_bars(
            self.config.bar_type,
            start=start,
            end=end,
            callback=self._on_backfill_bars_loaded,
        )

    def _on_backfill_bars_loaded(self, _request_id: object) -> None:
        self._backfill_in_flight = False
        expected_open_ns = self._latest_closed_bar_open_ns()
        missed = [
            bar
            for bar in self._closed_cached_bars()
            if self._last_processed_bar_ts_ns < int(bar.ts_event) <= expected_open_ns
        ]
        for bar in missed:
            if self.config.live_logging:
                ts_str = pd.Timestamp(int(bar.ts_event), unit="ns", tz="UTC").isoformat()
                self.log.info(
                    f"{self.log_prefix} Bar watchdog replaying missed bar ts={ts_str} close={float(bar.close):.4f}"
                )
            self.on_bar(bar)

    def on_order_rejected(self, event: OrderRejected) -> None:
        """Surface exchange order rejections in pod logs."""
        if self.config.live_logging:
            self.log.error(
                f"{self.log_prefix} OrderRejected: "
                f"client_order_id={event.client_order_id}, reason={event.reason}"
            )

    def on_order_denied(self, event: OrderDenied) -> None:
        """Surface local/risk order denials in pod logs."""
        if self.config.live_logging:
            self.log.error(
                f"{self.log_prefix} OrderDenied: "
                f"client_order_id={event.client_order_id}, reason={event.reason}"
            )
