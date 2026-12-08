"""
Neural Momentum Strategy (Non-Repainting Python Implementation & Backtest Engine)

Fixes vs. naive snippet:
1. Proper exit signals in `long_only` and `short_only` modes (not just entries).
2. Next-bar open execution (signal computed at bar t close -> executed at bar t+1 open)
   to strictly eliminate same-bar look-ahead bias.
3. Auto higher-timeframe (HTF) inference (`htf_rule="auto"`) with strict `.shift(1)`
   non-repainting alignment.
4. Complete event-driven backtest engine with:
   - Percentage-of-equity position sizing (`equity_pct`, default 30%)
   - Realistic commission (`fee_rate`) and slippage (`slippage_rate`)
   - Intrabar ATR stop-loss (fixed or trailing)
   - Optional score deadband (threshold buffer) to reduce whipsaw
   - Full performance metrics + Buy & Hold benchmark
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd


TradeMode = Literal["both", "long_only", "short_only"]
StopType = Literal["fixed", "trailing"]


@dataclass
class TradeRecord:
    side: str
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry_price: float
    exit_price: float
    qty: float
    gross_pnl: float
    fees: float
    net_pnl: float
    return_pct: float
    bars_held: int
    exit_reason: str


class NeuralMomentumStrategy:
    def __init__(
        self,
        trade_mode: TradeMode = "both",
        short_len: int = 16,
        long_len: int = 20,
        signal_len: int = 10,
        w_cross: float = 10.0,
        w_trend: float = 30.0,
        w_accel: float = 4.0,
        use_stop: bool = False,
        stop_mult: float = 1.2,
        stop_type: StopType = "fixed",
        atr_len: int = 10,
        use_mtf: bool = True,
        htf_rule: str = "auto",
        deadband: float = 0.0,
        equity_pct: float = 0.30,
        leverage: float = 1.0,
    ) -> None:
        self.trade_mode = trade_mode
        self.short_len = short_len
        self.long_len = long_len
        self.signal_len = signal_len
        self.w_cross = w_cross
        self.w_trend = w_trend
        self.w_accel = w_accel
        self.use_stop = use_stop
        self.stop_mult = stop_mult
        self.stop_type = stop_type
        self.atr_len = atr_len
        self.use_mtf = use_mtf
        self.htf_rule = htf_rule
        self.deadband = deadband
        self.equity_pct = equity_pct
        self.leverage = leverage

    @staticmethod
    def _calc_atr(df: pd.DataFrame, period: int) -> pd.Series:
        high_low = df["high"] - df["low"]
        high_close = (df["high"] - df["close"].shift(1)).abs()
        low_close = (df["low"] - df["close"].shift(1)).abs()
        tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)
        return tr.ewm(alpha=1.0 / period, adjust=False).mean()

    @staticmethod
    def _infer_htf_rule(index: pd.DatetimeIndex) -> str:
        """Infer a 4x higher timeframe rule from the median bar interval."""
        if len(index) < 3:
            return "4h"
        diffs = index.to_series().diff().dropna()
        med_minutes = diffs.median().total_seconds() / 60.0
        if med_minutes <= 5:
            return "15min"
        if med_minutes <= 15:
            return "1h"
        if med_minutes <= 60:
            return "4h"
        if med_minutes <= 240:
            return "1D"
        return "3D"

    def calculate_score(self, df: pd.DataFrame) -> pd.Series:
        close = df["close"]
        ema_s = close.ewm(span=self.short_len, adjust=False).mean()
        ema_l = close.ewm(span=self.long_len, adjust=False).mean()

        diff = ema_s - ema_l
        accel = diff - diff.shift(1)
        atr14 = self._calc_atr(df, 14)

        # 1. Crossover score
        cross_up = (ema_s > ema_l) & (ema_s.shift(1) <= ema_l.shift(1))
        cross_down = (ema_s < ema_l) & (ema_s.shift(1) >= ema_l.shift(1))
        score_cross = np.where(
            cross_up,
            self.w_cross,
            np.where(
                cross_down,
                -self.w_cross,
                np.where(diff > 0, self.w_cross * 0.5, -self.w_cross * 0.5),
            ),
        )

        # 2. Trend strength score (normalized by ATR14)
        norm_diff = np.clip(diff / (atr14 + 1e-10), -1.0, 1.0)
        score_trend = norm_diff * self.w_trend

        # 3. Acceleration score
        score_accel = np.where(accel > 0, self.w_accel, np.where(accel < 0, -self.w_accel, 0.0))

        raw_score = score_cross + score_trend + score_accel
        smooth_score = pd.Series(raw_score, index=df.index).ewm(span=self.signal_len, adjust=False).mean()
        return smooth_score

    def generate_signals(self, df: pd.DataFrame) -> pd.DataFrame:
        data = df.copy()
        data["curr_score"] = self.calculate_score(data)
        data["curr_atr"] = self._calc_atr(data, self.atr_len)

        if self.use_mtf:
            htf_rule = self._infer_htf_rule(data.index) if self.htf_rule == "auto" else self.htf_rule
            htf_df = (
                data.resample(htf_rule, label="left", closed="left")
                .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                .dropna()
            )
            # Strictly shift(1) on HTF so only fully closed HTF bars are visible
            htf_df["htf_score"] = self.calculate_score(htf_df).shift(1)
            htf_df["htf_atr"] = self._calc_atr(htf_df, self.atr_len).shift(1)

            data["htf_score"] = htf_df["htf_score"].reindex(data.index, method="ffill")
            data["htf_atr"] = htf_df["htf_atr"].reindex(data.index, method="ffill")

            data["final_score"] = data["curr_score"] * 0.4 + data["htf_score"] * 0.6
            data["eff_atr"] = np.maximum(data["curr_atr"], data["htf_atr"] * 0.5)
        else:
            data["final_score"] = data["curr_score"]
            data["eff_atr"] = data["curr_atr"]

        prev_score = data["final_score"].shift(1)
        up_trigger = (data["final_score"] > self.deadband) & (prev_score <= self.deadband)
        down_trigger = (data["final_score"] < -self.deadband) & (prev_score >= -self.deadband)

        # Event-based triggers (supports proper exits in long_only / short_only)
        data["up_trigger"] = up_trigger.fillna(False)
        data["down_trigger"] = down_trigger.fillna(False)
        data["stop_distance"] = data["eff_atr"] * self.stop_mult if self.use_stop else np.nan
        return data

    def run_backtest(
        self,
        df: pd.DataFrame,
        initial_capital: float = 10_000.0,
        fee_rate: float = 0.0005,
        slippage_rate: float = 0.0002,
    ) -> tuple[dict, pd.DataFrame, list[TradeRecord]]:
        """
        Event-driven backtest with next-bar open execution, intrabar ATR stop-loss,
        percentage-of-equity sizing, commission, and slippage.
        """
        sig_df = self.generate_signals(df)

        opens = sig_df["open"].to_numpy()
        highs = sig_df["high"].to_numpy()
        lows = sig_df["low"].to_numpy()
        closes = sig_df["close"].to_numpy()
        up_trigs = sig_df["up_trigger"].to_numpy()
        down_trigs = sig_df["down_trigger"].to_numpy()
        stop_dists = sig_df["stop_distance"].to_numpy()
        timestamps = sig_df.index

        cash = initial_capital
        pos_side = 0  # 1 = long, -1 = short, 0 = flat
        qty = 0.0
        entry_price = 0.0
        entry_fee = 0.0
        entry_time = None
        entry_bar = 0
        stop_price = np.nan

        trades: list[TradeRecord] = []
        equity_curve = np.empty(len(sig_df), dtype=float)
        equity_curve[0] = initial_capital

        def mark_to_market(price: float) -> float:
            if pos_side == 0:
                return cash
            unrealized = (price - entry_price) * qty * pos_side
            return cash + unrealized

        def close_position(exit_px_raw: float, bar_idx: int, reason: str) -> None:
            nonlocal cash, pos_side, qty, entry_price, entry_fee, entry_time, stop_price
            if pos_side == 0:
                return
            # Adverse slippage on exit
            exit_px = exit_px_raw * (1.0 - slippage_rate) if pos_side == 1 else exit_px_raw * (1.0 + slippage_rate)
            gross_pnl = (exit_px - entry_price) * qty * pos_side
            exit_fee = abs(qty * exit_px) * fee_rate
            total_fees = entry_fee + exit_fee
            net_pnl = gross_pnl - exit_fee  # entry_fee was already deducted from cash on open
            cash += net_pnl

            notional = entry_price * qty
            ret_pct = ((gross_pnl - total_fees) / notional * 100.0) if notional > 0 else 0.0
            trades.append(
                TradeRecord(
                    side="LONG" if pos_side == 1 else "SHORT",
                    entry_time=entry_time,
                    exit_time=timestamps[bar_idx],
                    entry_price=entry_price,
                    exit_price=exit_px,
                    qty=qty,
                    gross_pnl=gross_pnl,
                    fees=total_fees,
                    net_pnl=gross_pnl - total_fees,
                    return_pct=ret_pct,
                    bars_held=bar_idx - entry_bar,
                    exit_reason=reason,
                )
            )
            pos_side = 0
            qty = 0.0
            entry_price = 0.0
            entry_fee = 0.0
            entry_time = None
            stop_price = np.nan

        def open_position(new_side: int, open_px_raw: float, bar_idx: int, dist: float) -> None:
            nonlocal cash, pos_side, qty, entry_price, entry_fee, entry_time, entry_bar, stop_price
            if cash <= 0:
                return
            exec_px = open_px_raw * (1.0 + slippage_rate) if new_side == 1 else open_px_raw * (1.0 - slippage_rate)
            notional = cash * self.equity_pct * self.leverage
            if notional <= 0 or exec_px <= 0:
                return
            q = notional / exec_px
            fee = notional * fee_rate
            cash -= fee
            pos_side = new_side
            qty = q
            entry_price = exec_px
            entry_fee = fee
            entry_time = timestamps[bar_idx]
            entry_bar = bar_idx
            if self.use_stop and np.isfinite(dist) and dist > 0:
                stop_price = exec_px - dist if new_side == 1 else exec_px + dist
            else:
                stop_price = np.nan

        for i in range(1, len(sig_df)):
            # Step 1: Execute signals confirmed at bar i-1 close on bar i open
            prev_up = bool(up_trigs[i - 1])
            prev_down = bool(down_trigs[i - 1])
            prev_dist = float(stop_dists[i - 1]) if np.isfinite(stop_dists[i - 1]) else np.nan

            if prev_up:
                if pos_side == -1:
                    close_position(opens[i], i, "signal_flip")
                if pos_side == 0 and self.trade_mode in ("both", "long_only"):
                    open_position(1, opens[i], i, prev_dist)
            elif prev_down:
                if pos_side == 1:
                    close_position(opens[i], i, "signal_flip")
                if pos_side == 0 and self.trade_mode in ("both", "short_only"):
                    open_position(-1, opens[i], i, prev_dist)

            # Step 2: Check intrabar stop-loss on bar i
            if pos_side != 0 and self.use_stop and np.isfinite(stop_price):
                if pos_side == 1 and lows[i] <= stop_price:
                    fill_px = min(opens[i], stop_price)
                    close_position(fill_px, i, "stop_loss")
                elif pos_side == -1 and highs[i] >= stop_price:
                    fill_px = max(opens[i], stop_price)
                    close_position(fill_px, i, "stop_loss")
                elif self.stop_type == "trailing":
                    cur_dist = float(stop_dists[i]) if np.isfinite(stop_dists[i]) else np.nan
                    if np.isfinite(cur_dist) and cur_dist > 0:
                        if pos_side == 1:
                            stop_price = max(stop_price, closes[i] - cur_dist)
                        else:
                            stop_price = min(stop_price, closes[i] + cur_dist)

            equity_curve[i] = mark_to_market(closes[i])

        # Close any remaining open position at final close for clean reporting
        if pos_side != 0:
            close_position(closes[-1], len(sig_df) - 1, "end_of_data")
            equity_curve[-1] = cash

        eq_series = pd.Series(equity_curve, index=timestamps, name="equity")
        running_max = eq_series.cummax()
        drawdown = (eq_series - running_max) / running_max
        max_dd_pct = float(drawdown.min() * 100.0)

        total_ret_pct = (eq_series.iloc[-1] / initial_capital - 1.0) * 100.0
        bh_ret_pct = (closes[-1] / closes[0] - 1.0) * 100.0

        # Annualized Sharpe (infer bars per year from median interval)
        med_sec = timestamps.to_series().diff().dropna().median().total_seconds()
        bars_per_year = (365.0 * 24.0 * 3600.0) / med_sec if med_sec > 0 else 8760.0
        rets = eq_series.pct_change().dropna()
        sharpe = float((rets.mean() / rets.std()) * np.sqrt(bars_per_year)) if rets.std() > 0 else 0.0

        n_trades = len(trades)
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl <= 0]
        win_rate = (len(wins) / n_trades * 100.0) if n_trades > 0 else 0.0
        gross_profit = sum(t.net_pnl for t in wins)
        gross_loss = abs(sum(t.net_pnl for t in losses))
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0)
        total_fees = sum(t.fees for t in trades)
        stop_exits = sum(1 for t in trades if t.exit_reason == "stop_loss")

        metrics = {
            "bars": len(sig_df),
            "start": str(timestamps[0]),
            "end": str(timestamps[-1]),
            "initial_capital": initial_capital,
            "final_equity": round(float(eq_series.iloc[-1]), 2),
            "total_return_pct": round(total_ret_pct, 2),
            "buy_hold_pct": round(bh_ret_pct, 2),
            "max_drawdown_pct": round(max_dd_pct, 2),
            "sharpe": round(sharpe, 2),
            "trades": n_trades,
            "win_rate_pct": round(win_rate, 2),
            "profit_factor": round(profit_factor, 2) if np.isfinite(profit_factor) else 999.0,
            "total_fees": round(total_fees, 2),
            "stop_exits": stop_exits,
            "fee_bps_side": round(fee_rate * 10000, 1),
            "slip_bps_side": round(slippage_rate * 10000, 1),
        }

        sig_df["equity"] = eq_series
        sig_df["drawdown_pct"] = drawdown * 100.0
        return metrics, sig_df, trades


def load_ohlcv(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    ts_col = "timestamp" if "timestamp" in df.columns else df.columns[0]
    df[ts_col] = pd.to_datetime(df[ts_col], utc=True)
    df = df.set_index(ts_col).sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df[["open", "high", "low", "close"]].astype(float)


def run_suite(fee_rate: float, slippage_rate: float) -> None:
    datasets = [
        ("BTC-PERP 1h 2024", Path("data/BTCUSDT-PERP-1h-2024.csv")),
        ("BTC-PERP 1h 2026", Path("data/BTCUSDT-PERP-1h-2026.csv")),
        ("ETH-PERP 1h 2024", Path("data/ETHUSDT-PERP-1h-2024.csv")),
        ("ETH-PERP 1h 2026", Path("data/ETHUSDT-PERP-1h-2026.csv")),
        ("SOL-PERP 1h 2024", Path("data/SOLUSDT-PERP-1h-2024.csv")),
        ("SOL-PERP 1h 2026", Path("data/SOLUSDT-PERP-1h-2026.csv")),
        ("SOL-SWAP 15m 2026", Path("data/OKX-SOL-SWAP-15m-2026.csv")),
    ]

    configs = [
        ("A_默认(10/25,无止损)", dict(trade_mode="both", short_len=10, long_len=25, signal_len=10, w_cross=12.0, w_trend=10.0, w_accel=4.0, use_stop=False, use_mtf=True)),
        ("B_截图(16/20,无止损)", dict(trade_mode="both", short_len=16, long_len=20, signal_len=10, w_cross=10.0, w_trend=30.0, w_accel=4.0, use_stop=False, use_mtf=True)),
        ("C_截图+1.2ATR止损", dict(trade_mode="both", short_len=16, long_len=20, signal_len=10, w_cross=10.0, w_trend=30.0, w_accel=4.0, use_stop=True, stop_mult=1.2, stop_type="fixed", use_mtf=True)),
        ("D_改进(10/25,2.5ATR移损+死区)", dict(trade_mode="both", short_len=10, long_len=25, signal_len=10, w_cross=12.0, w_trend=10.0, w_accel=4.0, use_stop=True, stop_mult=2.5, stop_type="trailing", deadband=2.0, use_mtf=True)),
        ("E_仅做多(10/25,2.5ATR移损)", dict(trade_mode="long_only", short_len=10, long_len=25, signal_len=10, w_cross=12.0, w_trend=10.0, w_accel=4.0, use_stop=True, stop_mult=2.5, stop_type="trailing", deadband=2.0, use_mtf=True)),
    ]

    rows = []
    for ds_name, path in datasets:
        if not path.exists():
            continue
        df = load_ohlcv(path)
        for cfg_name, kwargs in configs:
            strat = NeuralMomentumStrategy(**kwargs)
            m, _, _ = strat.run_backtest(df, initial_capital=10_000.0, fee_rate=fee_rate, slippage_rate=slippage_rate)
            rows.append(
                {
                    "Dataset": ds_name,
                    "Config": cfg_name,
                    "Ret%": m["total_return_pct"],
                    "B&H%": m["buy_hold_pct"],
                    "MaxDD%": m["max_drawdown_pct"],
                    "Sharpe": m["sharpe"],
                    "Trades": m["trades"],
                    "Win%": m["win_rate_pct"],
                    "PF": m["profit_factor"],
                    "Fees$": m["total_fees"],
                    "Stops": m["stop_exits"],
                }
            )

    res_df = pd.DataFrame(rows)
    out_path = Path("output/neural_momentum_summary.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    res_df.to_csv(out_path, index=False, encoding="utf-8-sig")

    pd.set_option("display.max_columns", 20)
    pd.set_option("display.width", 180)
    pd.set_option("display.max_rows", 100)
    print(f"\n=== Neural Momentum Non-Repainting Backtest Suite (Fee={fee_rate*100:.2f}%/side, Slip={slippage_rate*100:.2f}%/side) ===\n")
    print(res_df.to_string(index=False))
    print(f"\nSaved summary to: {out_path}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Non-repainting Neural Momentum Strategy Backtester")
    parser.add_argument("--suite", action="store_true", help="Run multi-dataset / multi-config comparison suite")
    parser.add_argument("--data", type=str, default="data/BTCUSDT-PERP-1h-2026.csv", help="OHLCV CSV path")
    parser.add_argument("--mode", type=str, default="both", choices=["both", "long_only", "short_only"])
    parser.add_argument("--short", type=int, default=16)
    parser.add_argument("--long", type=int, default=20)
    parser.add_argument("--signal", type=int, default=10)
    parser.add_argument("--w-cross", type=float, default=10.0)
    parser.add_argument("--w-trend", type=float, default=30.0)
    parser.add_argument("--w-accel", type=float, default=4.0)
    parser.add_argument("--use-stop", action="store_true")
    parser.add_argument("--stop-mult", type=float, default=1.2)
    parser.add_argument("--stop-type", type=str, default="fixed", choices=["fixed", "trailing"])
    parser.add_argument("--deadband", type=float, default=0.0)
    parser.add_argument("--htf", type=str, default="auto")
    parser.add_argument("--no-mtf", action="store_true")
    parser.add_argument("--equity-pct", type=float, default=0.30)
    parser.add_argument("--fee", type=float, default=0.0005, help="Commission per side (default 0.0005 = 0.05%)")
    parser.add_argument("--slippage", type=float, default=0.0002, help="Slippage per side (default 0.0002 = 0.02%)")
    parser.add_argument("--capital", type=float, default=10_000.0)
    args = parser.parse_args()

    if args.suite:
        run_suite(fee_rate=args.fee, slippage_rate=args.slippage)
        return

    df = load_ohlcv(Path(args.data))
    strat = NeuralMomentumStrategy(
        trade_mode=args.mode,
        short_len=args.short,
        long_len=args.long,
        signal_len=args.signal,
        w_cross=args.w_cross,
        w_trend=args.w_trend,
        w_accel=args.w_accel,
        use_stop=args.use_stop,
        stop_mult=args.stop_mult,
        stop_type=args.stop_type,
        use_mtf=not args.no_mtf,
        htf_rule=args.htf,
        deadband=args.deadband,
        equity_pct=args.equity_pct,
    )
    metrics, _, trades = strat.run_backtest(
        df, initial_capital=args.capital, fee_rate=args.fee, slippage_rate=args.slippage
    )
    for k, v in metrics.items():
        print(f"{k:>18}: {v}")

    if trades:
        trades_df = pd.DataFrame([t.__dict__ for t in trades])
        out_trades = Path("output/neural_momentum_trades.csv")
        out_trades.parent.mkdir(parents=True, exist_ok=True)
        trades_df.to_csv(out_trades, index=False, encoding="utf-8-sig")
        print(f"\nSaved {len(trades)} trades to: {out_trades}")


if __name__ == "__main__":
    main()
