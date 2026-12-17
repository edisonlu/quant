"""MACD EMA Trend V1 (DIF zero-cross + EMA21 2/3 body + pullback retest) live/backtest strategy."""

from __future__ import annotations

from types import SimpleNamespace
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
from strategies.macd_ema import Setup


def _fmt_px(px: float) -> str:
    if px >= 1000:
        return f"{px:,.1f}"
    if px >= 10:
        return f"{px:.2f}"
    if px >= 1:
        return f"{px:.3f}"
    return f"{px:.4f}"


class PerpMacdEmaConfig(BasePodStrategyConfig, frozen=True):
    """Configuration for :class:`PerpMacdEma` (MACD EMA Trend V1)."""

    fast_period: PositiveInt = 12
    slow_period: PositiveInt = 26
    ema_period: PositiveInt = 21
    retests: int = 1
    hold_144: bool = False
    exposure: float = 0.25


class PerpMacdEma(BasePodStrategy):
    """Closed-bar DIF zero-cross + EMA21 >2/3 body confirmation + pullback retest strategy."""

    def __init__(self, config: PerpMacdEmaConfig) -> None:
        super().__init__(config)
        self._fast_p: int = int(config.fast_period)
        self._slow_p: int = int(config.slow_period)
        self._ema_p: int = int(config.ema_period)
        self._retests: int = max(0, min(2, int(config.retests)))
        self._hold_144: bool = bool(config.hold_144)
        self._exposure: float = max(0.01, float(config.exposure))

        self._bar_count: int = 0
        self._ema_fast: float | None = None
        self._ema_slow: float | None = None
        self._ema21: float | None = None
        self._ema55: float | None = None
        self._ema144: float | None = None
        self._prev_dif: float | None = None
        self._last_close: float = 0.0

        self._setup: Setup = Setup()
        self._pending_fill_reason: str = ""

    def _resolve_fill_reason(self, event: OrderFilled, action: str) -> str:
        return self._pending_fill_reason or action

    def on_stop(self) -> None:
        self._stop_bar_watchdog()
        if self.config.close_positions_on_stop and self.instrument is not None and not self.pod_is_flat():
            if self._last_close > 0.0:
                self._pending_fill_reason = "停止平仓"
                self.close_pod_position(self._last_close)

    def _reset_indicators(self) -> None:
        self._bar_count = 0
        self._ema_fast = None
        self._ema_slow = None
        self._ema21 = None
        self._ema55 = None
        self._ema144 = None
        self._prev_dif = None

    @staticmethod
    def _ewm_step(prev: float | None, value: float, span: int) -> float:
        if prev is None:
            return value
        alpha = 2.0 / (span + 1.0)
        return alpha * value + (1.0 - alpha) * prev

    def _update_indicators(self, bar: Bar) -> SimpleNamespace:
        o = float(bar.open)
        h = float(bar.high)
        l = float(bar.low)
        c = float(bar.close)
        self._last_close = c
        self._bar_count += 1

        self._ema_fast = self._ewm_step(self._ema_fast, c, self._fast_p)
        self._ema_slow = self._ewm_step(self._ema_slow, c, self._slow_p)
        self._ema21 = self._ewm_step(self._ema21, c, self._ema_p)
        self._ema55 = self._ewm_step(self._ema55, c, 55)
        self._ema144 = self._ewm_step(self._ema144, c, 144)

        dif = self._ema_fast - self._ema_slow
        cross = 0
        if self._prev_dif is not None:
            if dif > 0.0 and self._prev_dif <= 0.0:
                cross = 1
            elif dif < 0.0 and self._prev_dif >= 0.0:
                cross = -1
        self._prev_dif = dif

        top = max(o, c)
        bottom = min(o, c)
        length = top - bottom
        above = min(max(top - self._ema21, 0.0), length)
        below = min(max(self._ema21 - bottom, 0.0), length)
        threshold = 2.0 * length + 1e-12
        if 3.0 * above > threshold:
            body = 1
        elif 3.0 * below > threshold:
            body = -1
        else:
            body = 0

        if self._ema21 > self._ema144 and self._ema55 > self._ema144 and c >= self._ema144:
            structure = 1
        elif self._ema21 < self._ema144 and self._ema55 < self._ema144 and c <= self._ema144:
            structure = -1
        else:
            structure = 0

        return SimpleNamespace(
            open=o,
            high=h,
            low=l,
            close=c,
            ema21=self._ema21,
            ema55=self._ema55,
            ema144=self._ema144,
            dif=dif,
            cross=cross,
            body=body,
            structure=structure,
        )

    def _pack_state(self) -> dict[str, Any]:
        return {
            "kind": "perp_macd_ema",
            "side": int(self._setup.side),
            "confirmed": bool(self._setup.confirmed),
            "touching": bool(self._setup.touching),
            "touches": int(self._setup.touches),
        }

    def _restore_state(self) -> None:
        if not self.is_pod_isolated or self._ledger is None:
            return
        rs = self._ledger.rule_state or {}
        if not isinstance(rs, dict) or rs.get("kind") != "perp_macd_ema":
            return
        try:
            self._setup = Setup(
                side=int(rs.get("side", 0) or 0),
                confirmed=bool(rs.get("confirmed", False)),
                touching=bool(rs.get("touching", False)),
                touches=int(rs.get("touches", 0) or 0),
            )
        except (TypeError, ValueError):
            self._setup = Setup()

    def _save_state(self) -> None:
        if not self.is_pod_isolated or self._ledger is None or self._state_store is None:
            return
        self._ledger.rule_state = self._pack_state()
        self._persist_ledger()

    def _before_fill_save(self, event: OrderFilled, qty_before: float, qty_after: float) -> None:
        if self._ledger is not None:
            self._ledger.rule_state = self._pack_state()

    def on_start(self) -> None:
        self.instrument = self.cache.instrument(self.config.instrument_id)
        if self.instrument is None:
            self.log.error(f"{self.log_prefix} Could not find instrument for {self.config.instrument_id}")
            self.stop()
            return

        self._init_pod_ledger()
        self._restore_state()
        if self.is_pod_isolated and self._ledger is not None and self.config.live_logging:
            self.log.info(
                f"{self.log_prefix} Pod ledger ready: initial={self._ledger.initial_capital_usdt:.2f} USDT, "
                f"eq={self._ledger.equity_usdt():.2f} USDT, virtual_qty={self._ledger.virtual_qty:.4f}, "
                f"setup_side={self._setup.side}, touches={self._setup.touches}/{self._retests}"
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
        self._reset_indicators()

        if len(closed_bars) >= 2:
            for bar in closed_bars[:-1]:
                self._update_indicators(bar)

            last_closed = closed_bars[-1]
            period_sec = max(1, int(self.config.bar_type.spec.timedelta.total_seconds()))
            bar_close_sec = (int(last_closed.ts_event) // 1_000_000_000) + period_sec
            bar_age_sec = self.clock.utc_now().timestamp() - bar_close_sec
            catchup_max_sec = min(period_sec * 0.5, 3600.0)
            persisted_last_ts = self._ledger.last_bar_ts_ns if self._ledger is not None else 0
            should_catchup = (
                self._bar_count >= 143
                and self.pod_is_flat()
                and not self._halted_today
                and int(last_closed.ts_event) > persisted_last_ts
                and 0.0 <= bar_age_sec <= catchup_max_sec
            )

            if not should_catchup:
                self._update_indicators(last_closed)
                self._last_processed_bar_ts_ns = int(last_closed.ts_event)
            else:
                self._last_processed_bar_ts_ns = int(closed_bars[-2].ts_event)

            if self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} Historical warmup finished "
                    f"(initialized={self._bar_count >= 144}, closed_bars={len(closed_bars)}, catchup={should_catchup})."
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
                self._update_indicators(bar)
            if self.config.live_logging:
                self.log.info(
                    f"{self.log_prefix} Historical warmup finished "
                    f"(initialized={self._bar_count >= 144}, closed_bars={len(closed_bars)})."
                )
            self.subscribe_bars(self.config.bar_type)
            self._start_bar_watchdog(int(closed_bars[-1].ts_event) if closed_bars else 0)

    def _submit_open(self, side_int: int, price: float, eq: float) -> Any:
        if self.instrument is None or eq <= 0.0 or price <= 0.0:
            return None
        mult = self._instrument_multiplier()
        raw_contracts = (eq * self._exposure) / (price * mult)
        qty_dec = floor_order_qty(raw_contracts, price, self.instrument)
        if qty_dec is None:
            return None
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=OrderSide.BUY if side_int > 0 else OrderSide.SELL,
            quantity=self.instrument.make_qty(qty_dec),
            time_in_force=TimeInForce.IOC,
            reduce_only=False,
        )
        self.submit_order(order)
        return qty_dec

    def _log_bar_close(self, snap: SimpleNamespace, eq: float, qty: float, action: str, detail: str) -> None:
        if not self.config.live_logging:
            return
        pos_str = "FLAT" if abs(qty) <= 1e-12 else ("LONG" if qty > 0 else "SHORT")
        self.log.info(
            f"{self.log_prefix} BarClose close={snap.close:.4f} | ATR=0.0000 | SL=- | "
            f"pos={pos_str} | eq={eq:.2f} | {action} | detail={detail}"
        )

    def on_bar(self, bar: Bar) -> None:
        if self.instrument is None:
            return
        if not self._accept_bar_once(bar):
            return
        bar_ts_ns = int(bar.ts_event)

        snap = self._update_indicators(bar)
        if self._bar_count < 144:
            return
        if bar_ts_ns < self.trading_start_ns:
            return

        if self.check_pod_daily_loss_limit(bar, snap.close):
            return

        qty = self.pod_virtual_qty()
        pos_side = 1 if qty > 1e-12 else (-1 if qty < -1e-12 else 0)
        eq = self.pod_equity_usdt(mark_price=snap.close)

        if snap.cross:
            self._setup = Setup(side=snap.cross)

        exited = False
        if pos_side and pos_side * snap.dif <= 0.0:
            if self._hold_144 and snap.structure == pos_side:
                detail = (
                    f"DIF={snap.dif:+.4f}翻向但EMA144结构({_fmt_px(snap.ema144)})未破，继续持有"
                )
                self._save_state()
                self._log_bar_close(snap, eq, qty, "HOLD", detail)
                return
            detail = f"DIF={snap.dif:+.4f}过零轴离场 · EMA21={_fmt_px(snap.ema21)}"
            self._pending_fill_reason = detail
            self.close_pod_position(snap.close)
            pos_side = 0
            exited = True

        if not pos_side and self._setup.ready(snap, self._retests):
            open_side = self._setup.side
            touches_done = self._setup.touches
            self._setup = Setup()
            dir_cn = "多" if open_side > 0 else "空"
            retest_txt = f" · 回踩EMA21({touches_done}/{self._retests})" if self._retests > 0 else ""
            detail = (
                f"✓ DIF={snap.dif:+.4f}同向 · ✓ 实体>2/3站{'上' if open_side > 0 else '破'}EMA21({_fmt_px(snap.ema21)})"
                f"{retest_txt} · 敞口{self._exposure:.2f}x"
            )
            self._pending_fill_reason = detail
            submitted = self._submit_open(open_side, snap.close, eq)
            self._save_state()
            action = (
                f"{'OPEN_BUY' if open_side > 0 else 'OPEN_SELL'}(qty={submitted})"
                if submitted is not None
                else "SKIP_MIN_QTY"
            )
            self._log_bar_close(snap, eq, qty, action, detail)
            return

        self._save_state()
        if exited:
            self._log_bar_close(
                snap,
                eq,
                qty,
                "DIF_EXIT",
                f"DIF={snap.dif:+.4f}过零平仓 · EMA21={_fmt_px(snap.ema21)}",
            )
            return

        if pos_side:
            detail = f"持{'多' if pos_side > 0 else '空'}中 · DIF={snap.dif:+.4f} · EMA21={_fmt_px(snap.ema21)}"
        elif self._setup.side:
            s_cn = "做多" if self._setup.side > 0 else "做空"
            if not self._setup.confirmed:
                detail = f"✗ 等待{s_cn}实体>2/3确认EMA21({_fmt_px(snap.ema21)}) · DIF={snap.dif:+.4f}"
            else:
                detail = (
                    f"✓ 实体已确认 · ✗ 等待{s_cn}回踩EMA21({self._setup.touches}/{self._retests}) "
                    f"· DIF={snap.dif:+.4f}"
                )
        else:
            detail = f"✗ 等待DIF过零触发 · DIF={snap.dif:+.4f} · EMA21={_fmt_px(snap.ema21)}"
        self._log_bar_close(snap, eq, qty, "HOLD", detail)
