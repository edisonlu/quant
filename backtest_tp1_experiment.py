"""Experiment: Adding TP1 partial take-profit (+ optional breakeven stop) to Strategy A.

Evaluates OKX BTC+ETH+SOL (1,000 USDT) across 2024 (bull) and 2026-YTD (bear)
using fill-accurate remaining-quantity MTM and 8h funding cashflows.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import FillModel
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType
from nautilus_trader.model.enums import OmsType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.enums import TimeInForce
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.wranglers import BarDataWrangler

from backtest_perp_trend import _parse_money
from backtest_perp_trend import make_perp_instrument
from backtest_perp_trend import resample_4h
from backtest_portfolio_trend import _load_coin_data
from strategies.perp_atr_trend import PerpATRTrend
from strategies.perp_atr_trend import PerpATRTrendConfig
from strategies.perp_atr_trend import _floor_order_qty


class PerpATRTrendTP1Config(PerpATRTrendConfig, frozen=True):
    """PerpATRTrend config extended with optional TP1 partial take-profit."""

    tp1_atr_mult: float = 0.0
    tp1_close_ratio: float = 0.5
    tp1_move_stop_to_be: bool = False


class PerpATRTrendTP1(PerpATRTrend):
    """Strategy A with optional TP1 partial take-profit on bar close."""

    def __init__(self, config: PerpATRTrendTP1Config) -> None:
        super().__init__(config)
        self._entry_atr: float | None = None
        self._tp1_hit: bool = False
        self.tp1_hits: int = 0
        self.entries_count: int = 0

    def on_bar(self, bar: Bar) -> None:
        if not self.indicators_initialized() or bar.is_single_price():
            return

        close = float(bar.close)
        high = float(bar.high)
        low = float(bar.low)
        atr_val = float(self.atr.value)

        if self._prev_dc_upper is None or self._prev_dc_lower is None:
            self._prev_dc_upper = float(self.dc.upper)
            self._prev_dc_lower = float(self.dc.lower)
            return

        if self.portfolio.is_net_long(self.config.instrument_id):
            self._sync_open_entry(high, low)
            if self._entry_price is not None:
                self._extreme_price = max(self._extreme_price or high, high)
                stop_px = max(
                    self._entry_price - self.config.stop_atr_mult * atr_val,
                    self._extreme_price - self.config.trail_atr_mult * atr_val,
                )
                if self._tp1_hit and self.config.tp1_move_stop_to_be:
                    stop_px = max(stop_px, self._entry_price)

                if close <= stop_px:
                    self.close_all_positions(self.config.instrument_id)
                    self._entry_price = None
                    self._extreme_price = None
                    self._entry_atr = None
                    self._tp1_hit = False
                elif (
                    self.config.tp1_atr_mult > 0.0
                    and not self._tp1_hit
                    and self._entry_atr is not None
                    and close >= self._entry_price + self.config.tp1_atr_mult * self._entry_atr
                ):
                    self._execute_tp1(OrderSide.SELL, close)

        elif self.portfolio.is_net_short(self.config.instrument_id):
            self._sync_open_entry(high, low)
            if self._entry_price is not None:
                self._extreme_price = min(self._extreme_price or low, low)
                stop_px = min(
                    self._entry_price + self.config.stop_atr_mult * atr_val,
                    self._extreme_price + self.config.trail_atr_mult * atr_val,
                )
                if self._tp1_hit and self.config.tp1_move_stop_to_be:
                    stop_px = min(stop_px, self._entry_price)

                if close >= stop_px:
                    self.close_all_positions(self.config.instrument_id)
                    self._entry_price = None
                    self._extreme_price = None
                    self._entry_atr = None
                    self._tp1_hit = False
                elif (
                    self.config.tp1_atr_mult > 0.0
                    and not self._tp1_hit
                    and self._entry_atr is not None
                    and close <= self._entry_price - self.config.tp1_atr_mult * self._entry_atr
                ):
                    self._execute_tp1(OrderSide.BUY, close)

        elif self.portfolio.is_flat(self.config.instrument_id):
            self._entry_price = None
            self._extreme_price = None
            self._entry_atr = None
            self._tp1_hit = False
            er_val = float(self.er.value)
            ema_val = float(self.regime_ema.value)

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
                equity = self._current_equity_usdt()
                stop_dist = self.config.stop_atr_mult * atr_val
                mult = float(self.instrument.multiplier.as_decimal())
                raw_qty = (equity * self.config.risk_per_trade) / (stop_dist * mult)
                lev_cap_qty = (equity * self.config.max_leverage) / (close * mult)
                qty_dec = _floor_order_qty(min(raw_qty, lev_cap_qty), close, self.instrument)
                if qty_dec is not None:
                    order = self.order_factory.market(
                        instrument_id=self.config.instrument_id,
                        order_side=side,
                        quantity=self.instrument.make_qty(qty_dec),
                        time_in_force=TimeInForce.IOC,
                    )
                    self.submit_order(order)
                    self._entry_price = close
                    self._extreme_price = high if side == OrderSide.BUY else low
                    self._entry_atr = atr_val
                    self._tp1_hit = False
                    self.entries_count += 1

        self._prev_dc_upper = float(self.dc.upper)
        self._prev_dc_lower = float(self.dc.lower)

    def _execute_tp1(self, close_side: OrderSide, price: float) -> None:
        open_positions = self.cache.positions_open(instrument_id=self.config.instrument_id)
        if not open_positions:
            return
        cur_qty = float(open_positions[0].quantity)
        part_raw = cur_qty * self.config.tp1_close_ratio
        part_dec = _floor_order_qty(part_raw, price, self.instrument)
        if part_dec is None or float(part_dec) >= cur_qty - 1e-12:
            return
        order = self.order_factory.market(
            instrument_id=self.config.instrument_id,
            order_side=close_side,
            quantity=self.instrument.make_qty(part_dec),
            time_in_force=TimeInForce.IOC,
            reduce_only=True,
        )
        self.submit_order(order)
        self._tp1_hit = True
        self.tp1_hits += 1


def _reconstruct_fill_accurate_equity(
    starting_usdt: float,
    coins: list[str],
    inst_to_coin: dict[str, str],
    coin_1h: dict[str, pd.DataFrame],
    coin_funding: dict[str, pd.DataFrame],
    fills_report: pd.DataFrame,
) -> tuple[pd.Series, float, float]:
    """Reconstruct exact daily equity & 8h funding from fill-by-fill signed position history."""
    start_ts = max(df.index[0] for df in coin_1h.values())
    end_ts = min(df.index[-1] for df in coin_1h.values())

    # Build per-coin fill events sorted by timestamp
    coin_fills: dict[str, list[dict]] = {c: [] for c in coins}
    total_fees = 0.0

    if not fills_report.empty:
        # Nautilus fills_report has columns: instrument_id, order_side, last_qty, last_px, commission, ts_last
        df_f = fills_report.copy()
        ts_col = next((c for c in ("ts_event", "ts_last", "ts_init") if c in df_f.columns), None)
        if ts_col is None:
            raise KeyError(f"No timestamp column in fills_report: {list(df_f.columns)}")
        df_f["_ts"] = pd.to_datetime(df_f[ts_col], utc=True)
        df_f = df_f.sort_values("_ts")

        side_col = "order_side" if "order_side" in df_f.columns else "side"
        qty_col = "last_qty" if "last_qty" in df_f.columns else "filled_qty"
        px_col = "last_px" if "last_px" in df_f.columns else "avg_px"

        for _, row in df_f.iterrows():
            inst_id = str(row["instrument_id"])
            if inst_id not in inst_to_coin:
                continue
            coin = inst_to_coin[inst_id]
            side = str(row[side_col]).upper()
            sign = 1.0 if side == "BUY" else -1.0
            qty = float(row[qty_col])
            px = float(row[px_col])
            comm = _parse_money(row["commission"]) if "commission" in row and pd.notna(row["commission"]) else 0.0
            total_fees += comm
            coin_fills[coin].append(
                {
                    "ts": row["_ts"],
                    "signed_qty": sign * qty,
                    "px": px,
                    "comm": comm,
                }
            )

    # Track cashflow + net position per coin over time
    # For linear USDT perp: equity(t) = starting_usdt + sum_coins [ cash_pnl_i(t) + pos_i(t) * mark_px_i(t) ] + cum_funding(t)
    # where buying qty at px changes cash by -qty*px - comm, selling changes cash by +qty*px - comm.
    funding_events: list[tuple[pd.Timestamp, float]] = []
    for coin in coins:
        f_df = coin_funding[coin]
        if f_df.empty or not coin_fills[coin]:
            continue
        fills = coin_fills[coin]
        px_series = coin_1h[coin]["close"]
        f_sub = f_df[(f_df.index >= start_ts) & (f_df.index <= end_ts)]
        fill_idx = 0
        pos = 0.0
        for ts_f, f_row in f_sub.iterrows():
            while fill_idx < len(fills) and fills[fill_idx]["ts"] <= ts_f:
                pos += fills[fill_idx]["signed_qty"]
                fill_idx += 1
            if abs(pos) > 1e-12:
                px_at_f = float(px_series.asof(ts_f))
                if not pd.isna(px_at_f):
                    rate = float(f_row["funding_rate"])
                    funding_events.append((ts_f, -pos * px_at_f * rate))

    funding_events.sort(key=lambda x: x[0])
    total_funding = sum(cf for _, cf in funding_events)

    daily_grid = pd.date_range(
        start=start_ts.ceil("1D"),
        end=end_ts.floor("1D"),
        freq="1D",
        tz="UTC",
    )
    eval_points = sorted({start_ts, *daily_grid.tolist(), end_ts})

    # Fast forward sweep across eval_points
    pos_state = {c: 0.0 for c in coins}
    cash_state = {c: 0.0 for c in coins}
    fill_ptr = {c: 0 for c in coins}
    fund_ptr = 0
    cum_fund = 0.0

    eq_vals: list[float] = []
    for ts in eval_points:
        while fund_ptr < len(funding_events) and funding_events[fund_ptr][0] <= ts:
            cum_fund += funding_events[fund_ptr][1]
            fund_ptr += 1

        mtm_total = 0.0
        for c in coins:
            fills = coin_fills[c]
            ptr = fill_ptr[c]
            while ptr < len(fills) and fills[ptr]["ts"] <= ts:
                sq = fills[ptr]["signed_qty"]
                px = fills[ptr]["px"]
                pos_state[c] += sq
                cash_state[c] += -sq * px - fills[ptr]["comm"]
                ptr += 1
            fill_ptr[c] = ptr
            if abs(pos_state[c]) > 1e-12:
                mark_px = float(coin_1h[c]["close"].asof(ts))
                mtm_total += cash_state[c] + pos_state[c] * mark_px
            else:
                mtm_total += cash_state[c]

        eq_vals.append(starting_usdt + mtm_total + cum_fund)

    daily_eq = pd.Series(eq_vals, index=pd.DatetimeIndex(eval_points, tz="UTC"))
    return daily_eq, total_fees, total_funding


def _metrics(eq: pd.Series) -> dict[str, float]:
    ret_pct = (float(eq.iloc[-1]) / float(eq.iloc[0]) - 1.0) * 100.0
    rmax = eq.cummax()
    dd_pct = float(((eq - rmax) / rmax).min() * 100.0)
    rets = eq.pct_change().dropna()
    sharpe = float(rets.mean() / rets.std() * np.sqrt(365.0)) if len(rets) > 1 and float(rets.std()) > 0 else 0.0
    return {"ret_pct": ret_pct, "dd_pct": dd_pct, "sharpe": sharpe}


def run_variant(
    period: str,
    tp1_atr_mult: float,
    tp1_close_ratio: float,
    tp1_move_stop_to_be: bool,
    starting_usdt: float = 1_000.0,
) -> dict[str, float | int]:
    coins = ["BTC", "ETH", "SOL"]
    exchange = "okx"
    venue = Venue("OKX")
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("TP1-EXP-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=venue,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(starting_usdt, USDT)],
        default_leverage=Decimal("3"),
        fill_model=FillModel(prob_slippage=1.0, random_seed=42),
    )

    coin_1h: dict[str, pd.DataFrame] = {}
    coin_funding: dict[str, pd.DataFrame] = {}
    inst_to_coin: dict[str, str] = {}
    strategies: list[PerpATRTrendTP1] = []

    for idx, coin in enumerate(coins, start=1):
        df_1h, df_fund = _load_coin_data(exchange, coin, period)
        df_4h = resample_4h(df_1h)
        instrument = make_perp_instrument(exchange, coin)
        engine.add_instrument(instrument)

        bar_type = BarType.from_str(f"{instrument.id}-4-HOUR-LAST-EXTERNAL")
        bars = BarDataWrangler(bar_type=bar_type, instrument=instrument).process(df_4h)
        engine.add_data(bars)

        strat = PerpATRTrendTP1(
            PerpATRTrendTP1Config(
                instrument_id=instrument.id,
                bar_type=bar_type,
                donchian_period=25,
                er_period=14,
                er_threshold=0.28,
                regime_ema_period=100,
                atr_period=14,
                risk_per_trade=0.006,
                stop_atr_mult=2.5,
                trail_atr_mult=3.0,
                max_leverage=0.8,
                tp1_atr_mult=tp1_atr_mult,
                tp1_close_ratio=tp1_close_ratio,
                tp1_move_stop_to_be=tp1_move_stop_to_be,
                order_id_tag=f"{idx:03d}",
            )
        )
        engine.add_strategy(strat)
        strategies.append(strat)
        coin_1h[coin] = df_1h
        coin_funding[coin] = df_fund
        inst_to_coin[str(instrument.id)] = coin

    engine.run()
    pos_report = engine.trader.generate_positions_report()
    fills_report = engine.trader.generate_fills_report()
    engine.dispose()

    daily_eq, total_fees, total_funding = _reconstruct_fill_accurate_equity(
        starting_usdt=starting_usdt,
        coins=coins,
        inst_to_coin=inst_to_coin,
        coin_1h=coin_1h,
        coin_funding=coin_funding,
        fills_report=fills_report,
    )
    m = _metrics(daily_eq)

    closed_pos = pos_report[pos_report["ts_closed"].notna()] if not pos_report.empty else pos_report
    n_trades = len(closed_pos)
    wins = sum(1 for _, r in closed_pos.iterrows() if _parse_money(r["realized_pnl"]) > 0) if n_trades else 0
    win_rate = (wins / n_trades * 100.0) if n_trades else 0.0
    tp1_hits = sum(s.tp1_hits for s in strategies)
    entries = sum(s.entries_count for s in strategies)
    tp1_rate = (tp1_hits / entries * 100.0) if entries else 0.0

    return {
        "ret_pct": round(m["ret_pct"], 2),
        "dd_pct": round(m["dd_pct"], 2),
        "sharpe": round(m["sharpe"], 2),
        "trades": n_trades,
        "win_rate": round(win_rate, 1),
        "tp1_rate": round(tp1_rate, 1),
        "fees": round(total_fees, 2),
        "funding": round(total_funding, 2),
    }


def main() -> None:
    variants = [
        ("Baseline (No TP1) [Current Demo]", 0.0, 0.5, False),
        ("TP1=1.5 ATR, Close 50%", 1.5, 0.5, False),
        ("TP1=1.5 ATR, Close 50% + BE Stop", 1.5, 0.5, True),
        ("TP1=2.0 ATR, Close 50%", 2.0, 0.5, False),
        ("TP1=2.0 ATR, Close 50% + BE Stop", 2.0, 0.5, True),
        ("TP1=2.0 ATR, Close 33% + BE Stop", 2.0, 0.33, True),
        ("TP1=2.5 ATR, Close 50% + BE Stop", 2.5, 0.5, True),
        ("TP1=3.0 ATR, Close 50%", 3.0, 0.5, False),
    ]

    rows = []
    for label, mult, ratio, be in variants:
        r24 = run_variant("2024", mult, ratio, be)
        r26 = run_variant("2026", mult, ratio, be)
        comp = 1_000.0 * (1.0 + r24["ret_pct"] / 100.0) * (1.0 + r26["ret_pct"] / 100.0)
        rows.append(
            {
                "variant": label,
                "ret_24": r24["ret_pct"],
                "dd_24": r24["dd_pct"],
                "wr_24": r24["win_rate"],
                "sh_24": r24["sharpe"],
                "ret_26": r26["ret_pct"],
                "dd_26": r26["dd_pct"],
                "wr_26": r26["win_rate"],
                "sh_26": r26["sharpe"],
                "tp1_hit_avg": round((r24["tp1_rate"] + r26["tp1_rate"]) / 2.0, 1),
                "comp_ret": round((comp / 1_000.0 - 1.0) * 100.0, 2),
                "worst_dd": round(min(r24["dd_pct"], r26["dd_pct"]), 2),
            }
        )

    df = pd.DataFrame(rows)
    out_path = Path("output/tp1_experiment_summary.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out_path, index=False)
    print("\n=== Strategy A + TP1 Partial Take-Profit Experiment (OKX BTC+ETH+SOL, 1,000 USDT) ===")
    print(df.to_string(index=False))
    print(f"\nSaved to {out_path}")


if __name__ == "__main__":
    main()
