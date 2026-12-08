"""
Neural Momentum Strategy V2 — Quantitative Research Iteration
=============================================================
Structural upgrades over V1 (strictly non-repainting, next-bar open execution):

1. Signal Horizon & Noise Reduction:
   - Operates on cleaner swing horizons (e.g. 4h resampled from 1h, or slower 1h EMAs)
     to slash turnover and fee drag (from ~160 trades/yr down to ~25-60 trades/yr).
2. Strict Macro Regime Filter (HTF Alignment):
   - Computes slow macro trend on higher timeframe (strictly shifted by 1 closed HTF bar).
   - Longs only allowed in bullish macro regime; Shorts only allowed in bearish macro regime.
     Eliminates fighting major trends (2024 bull shorts & 2026 bear longs).
3. Chop / Sideways Filter (Kaufman Efficiency Ratio / ADX):
   - Avoids entering new trades during low-efficiency sideways chop where EMA whipsaws bleed.
4. Volatility-Targeted Risk Sizing (Fixed Fractional Risk):
   - Instead of fixed 30% equity regardless of volatility, sizes each trade so that
     hitting the initial ATR stop loses a fixed `risk_pct` (e.g. 1.5%) of equity,
     capped at `max_notional_pct` (e.g. 100% equity / 1x leverage).
5. Chandelier / Wide ATR Trailing Stop + Cooldown:
   - Uses high-water-mark Chandelier trailing stop (`highest_high - k*ATR` for longs,
     `lowest_low + k*ATR` for shorts) with a wide `3.0-4.0x ATR` buffer so crypto wicks
     don't shake out big multi-day trend winners.
   - Optional signal exit only when macro trend flips (letting winners ride minor pullbacks).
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


@dataclass
class TradeV2:
    side: str
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry_price: float
    exit_price: float
    qty: float
    notional: float
    gross_pnl: float
    fees: float
    funding_pnl: float
    net_pnl: float
    r_multiple: float
    bars_held: int
    exit_reason: str


def calc_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift(1)).abs()
    lc = (df["low"] - df["close"].shift(1)).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def calc_adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    high = df["high"]
    low = df["low"]
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    atr = calc_atr(df, period).replace(0, np.nan)
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    dx = (100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)).fillna(0.0)
    return dx.ewm(alpha=1.0 / period, adjust=False).mean()


def calc_efficiency_ratio(close: pd.Series, period: int = 20) -> pd.Series:
    direction = (close - close.shift(period)).abs()
    volatility = close.diff().abs().rolling(period).sum().replace(0, np.nan)
    return (direction / volatility).fillna(0.0)


class NeuralMomentumV2:
    def __init__(
        self,
        trade_mode: TradeMode = "both",
        exec_tf: str | None = None,        # Optional resample before running (e.g. "4h")
        short_len: int = 12,
        long_len: int = 26,
        signal_len: int = 9,
        w_cross: float = 12.0,
        w_trend: float = 10.0,
        w_accel: float = 4.0,
        deadband: float = 2.0,
        # MTF & Regime Filter
        use_mtf: bool = True,
        htf_rule: str = "4h",
        use_regime_filter: bool = True,
        regime_tf: str = "1D",
        regime_ema_fast: int = 10,
        regime_ema_slow: int = 30,
        # Chop Filter
        use_adx_filter: bool = True,
        adx_len: int = 14,
        adx_min: float = 20.0,
        # Entry logic: "cross" (final_score crosses deadband) vs "pullback_resume"
        # (curr_score crosses deadband while HTF/regime is aligned)
        entry_mode: Literal["cross", "pullback_resume"] = "cross",
        # Risk & Stop Management
        atr_len: int = 14,
        init_stop_atr: float = 2.5,
        trail_stop_atr: float = 3.5,
        exit_on_score_flip: bool = False,  # If False, let Chandelier trail or regime flip exit
        risk_pct: float = 0.015,           # 1.5% equity risk per trade
        max_notional_pct: float = 0.80,    # Cap notional at 80% of equity (<= 0.8x lev)
        fixed_equity_pct: float | None = None,  # Override risk sizing if set
    ) -> None:
        self.trade_mode = trade_mode
        self.exec_tf = exec_tf
        self.short_len = short_len
        self.long_len = long_len
        self.signal_len = signal_len
        self.w_cross = w_cross
        self.w_trend = w_trend
        self.w_accel = w_accel
        self.deadband = deadband
        self.use_mtf = use_mtf
        self.htf_rule = htf_rule
        self.use_regime_filter = use_regime_filter
        self.regime_tf = regime_tf
        self.regime_ema_fast = regime_ema_fast
        self.regime_ema_slow = regime_ema_slow
        self.use_adx_filter = use_adx_filter
        self.adx_len = adx_len
        self.adx_min = adx_min
        self.entry_mode = entry_mode
        self.atr_len = atr_len
        self.init_stop_atr = init_stop_atr
        self.trail_stop_atr = trail_stop_atr
        self.exit_on_score_flip = exit_on_score_flip
        self.risk_pct = risk_pct
        self.max_notional_pct = max_notional_pct
        self.fixed_equity_pct = fixed_equity_pct

    def calculate_score(self, df: pd.DataFrame) -> pd.Series:
        close = df["close"]
        ema_s = close.ewm(span=self.short_len, adjust=False).mean()
        ema_l = close.ewm(span=self.long_len, adjust=False).mean()
        diff = ema_s - ema_l
        accel = diff - diff.shift(1)
        atr = calc_atr(df, 14)

        cross_up = (ema_s > ema_l) & (ema_s.shift(1) <= ema_l.shift(1))
        cross_down = (ema_s < ema_l) & (ema_s.shift(1) >= ema_l.shift(1))
        score_cross = np.where(
            cross_up,
            self.w_cross,
            np.where(cross_down, -self.w_cross, np.where(diff > 0, self.w_cross * 0.5, -self.w_cross * 0.5)),
        )
        score_trend = np.clip(diff / (atr + 1e-10), -1.0, 1.0) * self.w_trend
        score_accel = np.where(accel > 0, self.w_accel, np.where(accel < 0, -self.w_accel, 0.0))

        raw = score_cross + score_trend + score_accel
        return pd.Series(raw, index=df.index).ewm(span=self.signal_len, adjust=False).mean()

    def prepare_features(self, df: pd.DataFrame) -> pd.DataFrame:
        if self.exec_tf:
            data = (
                df.resample(self.exec_tf, label="left", closed="left")
                .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                .dropna()
            )
        else:
            data = df.copy()

        data["curr_score"] = self.calculate_score(data)
        data["atr"] = calc_atr(data, self.atr_len)
        data["adx"] = calc_adx(data, self.adx_len)

        # 1. Non-repainting MTF score
        if self.use_mtf:
            htf = (
                data.resample(self.htf_rule, label="left", closed="left")
                .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                .dropna()
            )
            htf["htf_score"] = self.calculate_score(htf).shift(1)
            data["htf_score"] = htf["htf_score"].reindex(data.index, method="ffill")
            data["final_score"] = data["curr_score"] * 0.4 + data["htf_score"] * 0.6
        else:
            data["final_score"] = data["curr_score"]

        # 2. Non-repainting Macro Regime Filter (e.g. 1D EMA fast vs slow, strictly shifted by 1)
        if self.use_regime_filter:
            reg = (
                df.resample(self.regime_tf, label="left", closed="left")
                .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                .dropna()
            )
            ema_f = reg["close"].ewm(span=self.regime_ema_fast, adjust=False).mean()
            ema_s = reg["close"].ewm(span=self.regime_ema_slow, adjust=False).mean()
            # Regime: +1 bull, -1 bear (strictly from last CLOSED regime bar)
            reg_dir = np.where(ema_f > ema_s, 1, -1)
            reg["regime"] = pd.Series(reg_dir, index=reg.index).shift(1)
            data["regime"] = reg["regime"].reindex(data.index, method="ffill").fillna(0).astype(int)
        else:
            data["regime"] = 0  # 0 = unrestricted

        # 3. Entry triggers
        prev_score = data["final_score"].shift(1)
        adx_ok = (data["adx"] >= self.adx_min) if self.use_adx_filter else pd.Series(True, index=data.index)

        raw_long = (data["final_score"] > self.deadband) & (prev_score <= self.deadband)
        raw_short = (data["final_score"] < -self.deadband) & (prev_score >= -self.deadband)

        if self.entry_mode == "pullback_resume":
            # Re-enter when execution-TF momentum hooks back in direction of macro trend
            prev_curr = data["curr_score"].shift(1)
            pb_long = (data["curr_score"] > self.deadband) & (prev_curr <= self.deadband) & (data["final_score"] > 0)
            pb_short = (data["curr_score"] < -self.deadband) & (prev_curr >= -self.deadband) & (data["final_score"] < 0)
            trig_long = raw_long | pb_long
            trig_short = raw_short | pb_short
        else:
            trig_long = raw_long
            trig_short = raw_short

        if self.use_regime_filter:
            data["long_entry"] = (trig_long & adx_ok & (data["regime"] == 1)).fillna(False)
            data["short_entry"] = (trig_short & adx_ok & (data["regime"] == -1)).fillna(False)
        else:
            data["long_entry"] = (trig_long & adx_ok).fillna(False)
            data["short_entry"] = (trig_short & adx_ok).fillna(False)

        data["score_flip_down"] = raw_short.fillna(False)
        data["score_flip_up"] = raw_long.fillna(False)
        return data

    def run_backtest(
        self,
        df: pd.DataFrame,
        initial_capital: float = 10_000.0,
        fee_rate: float = 0.0005,
        slippage_rate: float = 0.0002,
        funding_series: pd.Series | None = None,
    ) -> tuple[dict, pd.DataFrame, list[TradeV2]]:
        data = self.prepare_features(df)

        opens = data["open"].to_numpy()
        highs = data["high"].to_numpy()
        lows = data["low"].to_numpy()
        closes = data["close"].to_numpy()
        atrs = data["atr"].to_numpy()
        regimes = data["regime"].to_numpy()
        long_entries = data["long_entry"].to_numpy()
        short_entries = data["short_entry"].to_numpy()
        flip_downs = data["score_flip_down"].to_numpy()
        flip_ups = data["score_flip_up"].to_numpy()
        timestamps = data.index

        if funding_series is not None:
            # Align 8h funding settlements (00:00, 08:00, 16:00 UTC) onto bar timestamps
            fr_aligned = funding_series.reindex(timestamps).fillna(0.0).to_numpy()
        else:
            fr_aligned = np.zeros(len(data), dtype=float)

        cash = initial_capital
        pos_side = 0
        qty = 0.0
        entry_price = 0.0
        entry_fee = 0.0
        trade_funding = 0.0
        entry_time = None
        entry_bar = 0
        init_risk_dollars = 1.0
        stop_price = np.nan
        extreme_price = np.nan  # highest high (long) / lowest low (short) since entry

        trades: list[TradeV2] = []
        equity = np.empty(len(data), dtype=float)
        equity[0] = initial_capital

        def mtm(px: float) -> float:
            return cash if pos_side == 0 else cash + (px - entry_price) * qty * pos_side

        def close_pos(px_raw: float, idx: int, reason: str) -> None:
            nonlocal cash, pos_side, qty, entry_price, entry_fee, trade_funding, entry_time, stop_price, extreme_price
            if pos_side == 0:
                return
            exit_px = px_raw * (1.0 - slippage_rate) if pos_side == 1 else px_raw * (1.0 + slippage_rate)
            gross = (exit_px - entry_price) * qty * pos_side
            exit_fee = abs(qty * exit_px) * fee_rate
            total_fees = entry_fee + exit_fee
            cash += gross - exit_fee
            net = gross - total_fees + trade_funding
            trades.append(
                TradeV2(
                    side="LONG" if pos_side == 1 else "SHORT",
                    entry_time=entry_time,
                    exit_time=timestamps[idx],
                    entry_price=entry_price,
                    exit_price=exit_px,
                    qty=qty,
                    notional=entry_price * qty,
                    gross_pnl=gross,
                    fees=total_fees,
                    funding_pnl=trade_funding,
                    net_pnl=net,
                    r_multiple=net / init_risk_dollars if init_risk_dollars > 0 else 0.0,
                    bars_held=idx - entry_bar,
                    exit_reason=reason,
                )
            )
            pos_side = 0
            qty = 0.0
            entry_price = 0.0
            entry_fee = 0.0
            trade_funding = 0.0
            entry_time = None
            stop_price = np.nan
            extreme_price = np.nan

        def open_pos(side: int, px_raw: float, idx: int, bar_atr: float) -> None:
            nonlocal cash, pos_side, qty, entry_price, entry_fee, trade_funding, entry_time, entry_bar, init_risk_dollars, stop_price, extreme_price
            if cash <= 0 or not np.isfinite(bar_atr) or bar_atr <= 0:
                return
            exec_px = px_raw * (1.0 + slippage_rate) if side == 1 else px_raw * (1.0 - slippage_rate)
            stop_dist = self.init_stop_atr * bar_atr
            if stop_dist <= 0:
                return

            if self.fixed_equity_pct is not None:
                notional = cash * self.fixed_equity_pct
                q = notional / exec_px
                risk_usd = q * stop_dist
            else:
                target_risk = cash * self.risk_pct
                q_risk = target_risk / stop_dist
                q_cap = (cash * self.max_notional_pct) / exec_px
                q = min(q_risk, q_cap)
                notional = q * exec_px
                risk_usd = q * stop_dist

            if q <= 0 or notional <= 0:
                return

            fee = notional * fee_rate
            cash -= fee
            pos_side = side
            qty = q
            entry_price = exec_px
            entry_fee = fee
            trade_funding = 0.0
            entry_time = timestamps[idx]
            entry_bar = idx
            init_risk_dollars = max(risk_usd, 1e-6)
            stop_price = exec_px - stop_dist if side == 1 else exec_px + stop_dist
            extreme_price = exec_px

        for i in range(1, len(data)):
            # 0. Settle funding rate for any position held into bar i's timestamp
            if pos_side != 0 and fr_aligned[i] != 0.0:
                # Positive funding_rate: LONG pays (-), SHORT receives (+)
                f_cf = -pos_side * (qty * opens[i]) * fr_aligned[i]
                cash += f_cf
                trade_funding += f_cf

            # 1. Execute exits/entries at bar i open based on bar i-1 close
            prev_atr = atrs[i - 1]
            prev_reg = regimes[i - 1]

            # Exit on macro regime reversal (if regime filter enabled)
            if pos_side == 1 and self.use_regime_filter and prev_reg == -1:
                close_pos(opens[i], i, "regime_flip")
            elif pos_side == -1 and self.use_regime_filter and prev_reg == 1:
                close_pos(opens[i], i, "regime_flip")

            # Optional exit on score flip
            if self.exit_on_score_flip:
                if pos_side == 1 and flip_downs[i - 1]:
                    close_pos(opens[i], i, "score_flip")
                elif pos_side == -1 and flip_ups[i - 1]:
                    close_pos(opens[i], i, "score_flip")

            # Entries (when flat)
            if pos_side == 0:
                if long_entries[i - 1] and self.trade_mode in ("both", "long_only"):
                    open_pos(1, opens[i], i, prev_atr)
                elif short_entries[i - 1] and self.trade_mode in ("both", "short_only"):
                    open_pos(-1, opens[i], i, prev_atr)

            # 2. Intrabar Chandelier Stop-Loss check & update
            if pos_side != 0 and np.isfinite(stop_price):
                if pos_side == 1:
                    if lows[i] <= stop_price:
                        close_pos(min(opens[i], stop_price), i, "trailing_stop")
                    else:
                        extreme_price = max(extreme_price, highs[i])
                        if np.isfinite(atrs[i]) and atrs[i] > 0:
                            new_stop = extreme_price - self.trail_stop_atr * atrs[i]
                            stop_price = max(stop_price, new_stop)
                else:
                    if highs[i] >= stop_price:
                        close_pos(max(opens[i], stop_price), i, "trailing_stop")
                    else:
                        extreme_price = min(extreme_price, lows[i])
                        if np.isfinite(atrs[i]) and atrs[i] > 0:
                            new_stop = extreme_price + self.trail_stop_atr * atrs[i]
                            stop_price = min(stop_price, new_stop)

            equity[i] = mtm(closes[i])

        if pos_side != 0:
            close_pos(closes[-1], len(data) - 1, "end_of_data")
            equity[-1] = cash

        eq_s = pd.Series(equity, index=timestamps, name="equity")
        dd = (eq_s - eq_s.cummax()) / eq_s.cummax()
        max_dd = float(dd.min() * 100.0)
        tot_ret = (eq_s.iloc[-1] / initial_capital - 1.0) * 100.0
        bh_ret = (closes[-1] / closes[0] - 1.0) * 100.0

        med_sec = timestamps.to_series().diff().dropna().median().total_seconds()
        bars_yr = (365.0 * 24.0 * 3600.0) / med_sec if med_sec > 0 else 2190.0
        rets = eq_s.pct_change().dropna()
        sharpe = float((rets.mean() / rets.std()) * np.sqrt(bars_yr)) if rets.std() > 0 else 0.0
        calmar = (tot_ret / abs(max_dd)) if max_dd < 0 else 0.0

        n = len(trades)
        wins = [t for t in trades if t.net_pnl > 0]
        losses = [t for t in trades if t.net_pnl <= 0]
        wr = (len(wins) / n * 100.0) if n > 0 else 0.0
        gp = sum(t.net_pnl for t in wins)
        gl = abs(sum(t.net_pnl for t in losses))
        pf = (gp / gl) if gl > 0 else (999.0 if gp > 0 else 0.0)
        avg_r = float(np.mean([t.r_multiple for t in trades])) if n > 0 else 0.0
        fees_tot = sum(t.fees for t in trades)
        funding_tot = sum(t.funding_pnl for t in trades)

        metrics = {
            "ret_pct": round(tot_ret, 2),
            "bh_pct": round(bh_ret, 2),
            "max_dd_pct": round(max_dd, 2),
            "sharpe": round(sharpe, 2),
            "calmar": round(calmar, 2),
            "trades": n,
            "win_rate": round(wr, 2),
            "pf": round(pf, 2),
            "avg_R": round(avg_r, 2),
            "fees": round(fees_tot, 2),
            "funding": round(funding_tot, 2),
        }
        data["equity"] = eq_s
        return metrics, data, trades


def load_ohlcv(csv_path: Path) -> pd.DataFrame:
    df = pd.read_csv(csv_path)
    ts_col = "timestamp" if "timestamp" in df.columns else df.columns[0]
    df[ts_col] = pd.to_datetime(df[ts_col], utc=True)
    df = df.set_index(ts_col).sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df[["open", "high", "low", "close"]].astype(float)


def load_funding(csv_path: Path) -> pd.Series | None:
    if not csv_path.exists():
        return None
    df = pd.read_csv(csv_path)
    ts_col = "timestamp" if "timestamp" in df.columns else df.columns[0]
    df[ts_col] = pd.to_datetime(df[ts_col], utc=True)
    df = df.set_index(ts_col).sort_index()
    df = df[~df.index.duplicated(keep="last")]
    return df["funding_rate"].astype(float)


def run_ablation(fee_rate: float = 0.0005, slippage_rate: float = 0.0002, use_funding: bool = True) -> None:
    datasets = [
        ("BTC 2024 (牛)", Path("data/BTCUSDT-PERP-1h-2024.csv"), Path("data/BTCUSDT-funding-2024.csv")),
        ("ETH 2024 (牛)", Path("data/ETHUSDT-PERP-1h-2024.csv"), Path("data/ETHUSDT-funding-2024.csv")),
        ("SOL 2024 (牛)", Path("data/SOLUSDT-PERP-1h-2024.csv"), Path("data/SOLUSDT-funding-2024.csv")),
        ("BTC 2026 (熊)", Path("data/BTCUSDT-PERP-1h-2026.csv"), Path("data/BTCUSDT-funding-2026.csv")),
        ("ETH 2026 (熊)", Path("data/ETHUSDT-PERP-1h-2026.csv"), Path("data/ETHUSDT-funding-2026.csv")),
        ("SOL 2026 (熊)", Path("data/SOLUSDT-PERP-1h-2026.csv"), Path("data/SOLUSDT-funding-2026.csv")),
    ]

    variants = [
        (
            "V1_原版1h(10/25,固定30%仓)",
            dict(
                exec_tf=None, short_len=10, long_len=25, signal_len=10, deadband=0.0,
                use_mtf=True, htf_rule="4h", use_regime_filter=False, use_adx_filter=False,
                init_stop_atr=99.0, trail_stop_atr=99.0, exit_on_score_flip=True,
                fixed_equity_pct=0.30,
            ),
        ),
        (
            "V2c_稳健4h(1.5%风险,3.5ATR)",
            dict(
                exec_tf="4h", short_len=10, long_len=25, signal_len=9, deadband=1.0,
                use_mtf=True, htf_rule="1D", use_regime_filter=True, regime_tf="1D",
                regime_ema_fast=10, regime_ema_slow=30, use_adx_filter=False,
                init_stop_atr=2.5, trail_stop_atr=3.5, exit_on_score_flip=False,
                risk_pct=0.015, max_notional_pct=0.80,
            ),
        ),
        (
            "V2d_平衡4h(1.2%风险,回调再入)",
            dict(
                exec_tf="4h", short_len=10, long_len=25, signal_len=9, deadband=1.0,
                use_mtf=True, htf_rule="1D", use_regime_filter=True, regime_tf="1D",
                regime_ema_fast=10, regime_ema_slow=30, use_adx_filter=False,
                entry_mode="pullback_resume",
                init_stop_atr=2.5, trail_stop_atr=4.0, exit_on_score_flip=False,
                risk_pct=0.012, max_notional_pct=0.60,
            ),
        ),
        (
            "V2d_进取4h(2.0%风险,回调再入)",
            dict(
                exec_tf="4h", short_len=10, long_len=25, signal_len=9, deadband=1.0,
                use_mtf=True, htf_rule="1D", use_regime_filter=True, regime_tf="1D",
                regime_ema_fast=10, regime_ema_slow=30, use_adx_filter=False,
                entry_mode="pullback_resume",
                init_stop_atr=2.5, trail_stop_atr=4.0, exit_on_score_flip=False,
                risk_pct=0.020, max_notional_pct=1.00,
            ),
        ),
    ]

    rows = []
    portfolio_curves: dict[str, dict[str, list[pd.Series]]] = {v[0]: {"2024": [], "2026": []} for v in variants}

    for ds_name, path, f_path in datasets:
        if not path.exists():
            continue
        df = load_ohlcv(path)
        fr = load_funding(f_path) if use_funding else None
        yr = "2024" if "2024" in ds_name else "2026"
        for v_name, kwargs in variants:
            strat = NeuralMomentumV2(**kwargs)
            m, eq_df, _ = strat.run_backtest(
                df, initial_capital=10_000.0, fee_rate=fee_rate, slippage_rate=slippage_rate, funding_series=fr
            )
            portfolio_curves[v_name][yr].append(eq_df["equity"])
            rows.append({"Dataset": ds_name, "Variant": v_name, **m})

    res_df = pd.DataFrame(rows)
    out_csv = Path("output/neural_momentum_v2_funding_backtest.csv")
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    res_df.to_csv(out_csv, index=False, encoding="utf-8-sig")

    pd.set_option("display.max_columns", 20)
    pd.set_option("display.width", 200)
    pd.set_option("display.max_rows", 100)

    tag = "WITH Real 8h Funding" if use_funding else "NO Funding"
    print(f"\n=== V1 vs V2 Full-Cost Backtest ({tag} | Fee={fee_rate*100:.2f}%/side | Slip={slippage_rate*100:.2f}%/side) ===\n")
    print(res_df[["Dataset", "Variant", "ret_pct", "bh_pct", "max_dd_pct", "sharpe", "trades", "win_rate", "pf", "fees", "funding"]].to_string(index=False))

    print("\n=== Equal-Weight 3-Coin Portfolio Summary (BTC + ETH + SOL) ===")
    port_rows = []
    for v_name, yrs in portfolio_curves.items():
        for yr in ("2024", "2026"):
            curves = yrs[yr]
            if not curves:
                continue
            aligned = pd.concat(curves, axis=1).ffill().bfill()
            tot_eq = aligned.sum(axis=1)
            init_eq = tot_eq.iloc[0]
            ret = (tot_eq.iloc[-1] / init_eq - 1.0) * 100.0
            dd = ((tot_eq - tot_eq.cummax()) / tot_eq.cummax()).min() * 100.0
            med_sec = tot_eq.index.to_series().diff().dropna().median().total_seconds()
            bars_yr = (365.0 * 24.0 * 3600.0) / med_sec if med_sec > 0 else 2190.0
            r = tot_eq.pct_change().dropna()
            sh = float((r.mean() / r.std()) * np.sqrt(bars_yr)) if r.std() > 0 else 0.0
            calmar = ret / abs(dd) if dd < 0 else 0.0
            port_rows.append(
                {
                    "Variant": v_name,
                    "Year": yr,
                    "Port_Ret%": round(ret, 2),
                    "Port_MaxDD%": round(dd, 2),
                    "Port_Sharpe": round(sh, 2),
                    "Port_Calmar": round(calmar, 2),
                }
            )
    port_df = pd.DataFrame(port_rows)
    print(port_df.to_string(index=False))
    print(f"\nSaved full-cost backtest table to: {out_csv}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--fee", type=float, default=0.0005)
    parser.add_argument("--slippage", type=float, default=0.0002)
    args = parser.parse_args()
    run_ablation(fee_rate=args.fee, slippage_rate=args.slippage)
