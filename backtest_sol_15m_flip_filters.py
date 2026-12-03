"""Sweep Option 1 (trend + candle-structure filters) on 2026 OKX SOL-USDT-SWAP 15M candle-flip."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

DATA_PATH = Path("data/OKX-SOL-SWAP-15m-2026.csv")
OUT_PATH = Path("output/sol_15m_flip_filters_2026.csv")
WARMUP_BARS = 400
TAKER_FEE = 0.0005
START_CAPITAL = 100.0


@dataclass(frozen=True)
class PrecomputedBars:
    timestamps_ns: np.ndarray
    h1_mask: np.ndarray
    opens: np.ndarray
    highs: np.ndarray
    lows: np.ndarray
    closes: np.ndarray
    vols: np.ndarray
    ema200: np.ndarray
    ema400: np.ndarray
    atr14: np.ndarray
    er14: np.ndarray
    vol_ma20: np.ndarray
    body: np.ndarray
    prev_body: np.ndarray
    prev_bear: np.ndarray
    prev_bull: np.ndarray
    cur_bull: np.ndarray
    cur_bear: np.ndarray
    prev_bear_streak: np.ndarray
    prev_bull_streak: np.ndarray


def load_and_precompute(csv_path: Path = DATA_PATH) -> PrecomputedBars:
    if not csv_path.exists():
        raise FileNotFoundError(f"Missing 15M dataset: {csv_path}")
    df = pd.read_csv(csv_path)
    ts = pd.to_datetime(df["timestamp"], utc=True)
    h1_cutoff = pd.Timestamp("2026-07-01T00:00:00Z")

    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    vols = df["volume"].to_numpy(dtype=np.float64)

    close_s = pd.Series(closes)
    ema200 = close_s.ewm(span=200, adjust=False).mean().to_numpy()
    ema400 = close_s.ewm(span=400, adjust=False).mean().to_numpy()

    prev_close = np.empty_like(closes)
    prev_close[0] = closes[0]
    prev_close[1:] = closes[:-1]
    tr = np.maximum.reduce(
        [
            highs - lows,
            np.abs(highs - prev_close),
            np.abs(lows - prev_close),
        ]
    )
    atr14 = pd.Series(tr).rolling(14, min_periods=14).mean().fillna(0.0).to_numpy()

    diff1 = np.abs(np.diff(closes, prepend=closes[0]))
    net14 = np.abs(closes - np.roll(closes, 14))
    net14[:14] = 0.0
    vol14 = pd.Series(diff1).rolling(14, min_periods=14).sum().fillna(0.0).to_numpy()
    er14 = np.where(vol14 > 1e-12, net14 / vol14, 0.0)

    vol_ma20 = pd.Series(vols).rolling(20, min_periods=20).mean().fillna(0.0).to_numpy()

    body = np.abs(closes - opens)
    prev_body = np.empty_like(body)
    prev_body[0] = 0.0
    prev_body[1:] = body[:-1]

    cur_bull = closes > opens
    cur_bear = closes < opens
    prev_bull = np.zeros_like(cur_bull, dtype=bool)
    prev_bear = np.zeros_like(cur_bear, dtype=bool)
    prev_bull[1:] = cur_bull[:-1]
    prev_bear[1:] = cur_bear[:-1]

    n = len(closes)
    bear_streak = np.zeros(n, dtype=np.int32)
    bull_streak = np.zeros(n, dtype=np.int32)
    for i in range(n):
        if cur_bear[i]:
            bear_streak[i] = (bear_streak[i - 1] + 1) if i > 0 else 1
        if cur_bull[i]:
            bull_streak[i] = (bull_streak[i - 1] + 1) if i > 0 else 1

    prev_bear_streak = np.zeros(n, dtype=np.int32)
    prev_bull_streak = np.zeros(n, dtype=np.int32)
    prev_bear_streak[1:] = bear_streak[:-1]
    prev_bull_streak[1:] = bull_streak[:-1]

    return PrecomputedBars(
        timestamps_ns=ts.astype("int64").to_numpy(),
        h1_mask=(ts < h1_cutoff).to_numpy(),
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        vols=vols,
        ema200=ema200,
        ema400=ema400,
        atr14=atr14,
        er14=er14,
        vol_ma20=vol_ma20,
        body=body,
        prev_body=prev_body,
        prev_bear=prev_bear,
        prev_bull=prev_bull,
        cur_bull=cur_bull,
        cur_bear=cur_bear,
        prev_bear_streak=prev_bear_streak,
        prev_bull_streak=prev_bull_streak,
    )


def build_filters(b: PrecomputedBars) -> list[tuple[str, np.ndarray]]:
    """Return list of (filter_name, signal_array) where signal in {-1, 0, +1} on bar i."""
    base_long = b.prev_bear & b.cur_bull
    base_short = b.prev_bull & b.cur_bear

    ema200_l = b.closes > b.ema200
    ema200_s = b.closes < b.ema200
    ema400_l = b.closes > b.ema400
    ema400_s = b.closes < b.ema400
    big_body = (b.atr14 > 0) & (b.body >= 0.6 * b.atr14)
    engulf = (b.atr14 > 0) & (b.body > b.prev_body) & (b.body >= 0.5 * b.atr14)
    vol_ok = (b.vol_ma20 > 0) & (b.vols >= 1.2 * b.vol_ma20)
    er_ok = b.er14 >= 0.25
    st2_l = b.prev_bear_streak >= 2
    st2_s = b.prev_bull_streak >= 2
    st3_l = b.prev_bear_streak >= 3
    st3_s = b.prev_bull_streak >= 3

    specs: list[tuple[str, Callable[[], tuple[np.ndarray, np.ndarray]]]] = [
        ("F0_无过滤(基准)", lambda: (base_long, base_short)),
        ("F1_顺EMA200", lambda: (base_long & ema200_l, base_short & ema200_s)),
        ("F2_顺EMA400(1H级趋势)", lambda: (base_long & ema400_l, base_short & ema400_s)),
        ("F3_连3根反向后首翻", lambda: (base_long & st3_l, base_short & st3_s)),
        ("F4_大实体确认(body>=0.6ATR)", lambda: (base_long & big_body, base_short & big_body)),
        ("F5_顺EMA200+连2回调+大实体", lambda: (base_long & ema200_l & st2_l & big_body, base_short & ema200_s & st2_s & big_body)),
        ("F6_顺EMA200+连3回调+大实体", lambda: (base_long & ema200_l & st3_l & big_body, base_short & ema200_s & st3_s & big_body)),
        ("F7_顺EMA400+连2回调+大实体+放量", lambda: (base_long & ema400_l & st2_l & big_body & vol_ok, base_short & ema400_s & st2_s & big_body & vol_ok)),
        ("F8_顺EMA400+ER>=0.25+大实体", lambda: (base_long & ema400_l & er_ok & big_body, base_short & ema400_s & er_ok & big_body)),
        ("F9_顺EMA200+吞没形态", lambda: (base_long & ema200_l & engulf, base_short & ema200_s & engulf)),
    ]

    out: list[tuple[str, np.ndarray]] = []
    for name, fn in specs:
        l_mask, s_mask = fn()
        sig = np.zeros(len(b.closes), dtype=np.int8)
        sig[l_mask] = 1
        sig[s_mask] = -1
        sig[:WARMUP_BARS] = 0
        out.append((name, sig))
    return out


def _run_one(
    b: PrecomputedBars,
    sig_arr: np.ndarray,
    leverage: float,
    tp_roi: float,
    sl_roi: float,
    compounding: bool,
    taker_fee: float,
) -> dict[str, float | int]:
    tp_move = tp_roi / leverage
    sl_move = min(sl_roi / leverage, 0.95 / leverage)

    opens = b.opens
    highs = b.highs
    lows = b.lows
    closes = b.closes
    h1_mask = b.h1_mask
    n = len(closes)

    eq = START_CAPITAL
    peak = START_CAPITAL
    max_dd = 0.0

    fixed_pnl = 0.0
    h1_pnl = 0.0
    h2_pnl = 0.0
    trades = 0
    wins = 0
    gross_win = 0.0
    gross_loss = 0.0

    pos = 0
    entry_px = 0.0
    qty = 0.0
    tp_px = 0.0
    sl_px = 0.0
    entry_fee = 0.0

    for i in range(WARMUP_BARS + 1, n):
        if pos == 0:
            sig = int(sig_arr[i - 1])
            if sig != 0 and (not compounding or eq > 1.0):
                margin = eq if compounding else START_CAPITAL
                entry_px = float(opens[i])
                notional = margin * leverage
                qty = notional / entry_px
                entry_fee = notional * taker_fee
                if compounding:
                    eq -= entry_fee
                pos = sig
                if pos == 1:
                    tp_px = entry_px * (1.0 + tp_move)
                    sl_px = entry_px * (1.0 - sl_move)
                else:
                    tp_px = entry_px * (1.0 - tp_move)
                    sl_px = entry_px * (1.0 + sl_move)

        if pos == 1:
            exit_px = sl_px if lows[i] <= sl_px else (tp_px if highs[i] >= tp_px else 0.0)
        elif pos == -1:
            exit_px = sl_px if highs[i] >= sl_px else (tp_px if lows[i] <= tp_px else 0.0)
        else:
            exit_px = 0.0

        if exit_px > 0.0:
            raw_pnl = qty * (exit_px - entry_px) * pos
            exit_fee = (qty * exit_px) * taker_fee
            net_pnl = raw_pnl - entry_fee - exit_fee
            if compounding:
                eq = max(0.0, eq + raw_pnl - exit_fee)
            else:
                fixed_pnl += net_pnl
                if h1_mask[i]:
                    h1_pnl += net_pnl
                else:
                    h2_pnl += net_pnl
            trades += 1
            if net_pnl > 0:
                wins += 1
                gross_win += net_pnl
            else:
                gross_loss += abs(net_pnl)
            pos = 0

        if compounding:
            mtm = eq if pos == 0 else max(0.0, eq + qty * (float(closes[i]) - entry_px) * pos)
            if mtm > peak:
                peak = mtm
            if peak > 0:
                dd = (mtm - peak) / peak * 100.0
                if dd < max_dd:
                    max_dd = dd

    if compounding:
        end_eq = eq if pos == 0 else max(0.0, eq + qty * (float(closes[-1]) - entry_px) * pos)
        return {
            "end_eq": round(end_eq, 2),
            "ret_pct": round((end_eq / START_CAPITAL - 1.0) * 100.0, 2),
            "max_dd_pct": round(max_dd, 2),
        }

    if pos != 0:
        raw_pnl = qty * (float(closes[-1]) - entry_px) * pos
        exit_fee = (qty * float(closes[-1])) * taker_fee
        net_pnl = raw_pnl - entry_fee - exit_fee
        fixed_pnl += net_pnl
        h2_pnl += net_pnl

    pf = (gross_win / gross_loss) if gross_loss > 1e-9 else (999.0 if gross_win > 0 else 0.0)
    return {
        "fixed_pnl_u": round(fixed_pnl, 2),
        "h1_pnl_u": round(h1_pnl, 2),
        "h2_pnl_u": round(h2_pnl, 2),
        "trades": trades,
        "win_rate_pct": round((wins / trades * 100.0) if trades else 0.0, 2),
        "profit_factor": round(pf, 3),
    }


def evaluate_combo(
    b: PrecomputedBars,
    filter_name: str,
    sig_arr: np.ndarray,
    leverage: float,
    tp_roi: float,
    sl_roi: float,
) -> dict[str, object]:
    comp = _run_one(b, sig_arr, leverage, tp_roi, sl_roi, compounding=True, taker_fee=TAKER_FEE)
    fixed_net = _run_one(b, sig_arr, leverage, tp_roi, sl_roi, compounding=False, taker_fee=TAKER_FEE)
    fixed_gross = _run_one(b, sig_arr, leverage, tp_roi, sl_roi, compounding=False, taker_fee=0.0)
    return {
        "filter": filter_name,
        "tp_roi_pct": int(round(tp_roi * 100)),
        "sl_roi_pct": int(round(sl_roi * 100)),
        "leverage": int(leverage),
        "raw_signals": int(np.count_nonzero(sig_arr)),
        "end_eq": comp["end_eq"],
        "ret_pct": comp["ret_pct"],
        "max_dd_pct": comp["max_dd_pct"],
        "fixed_pnl_u": fixed_net["fixed_pnl_u"],
        "gross_fixed_pnl_u": fixed_gross["fixed_pnl_u"],
        "h1_pnl_u": fixed_net["h1_pnl_u"],
        "h2_pnl_u": fixed_net["h2_pnl_u"],
        "trades": fixed_net["trades"],
        "win_rate_pct": fixed_net["win_rate_pct"],
        "profit_factor": fixed_net["profit_factor"],
    }


def main() -> None:
    bars = load_and_precompute()
    filters = build_filters(bars)

    rows: list[dict[str, object]] = []
    # Sweep A: User's 10% TP / 15% SL across 3x and 5x
    for fname, sig in filters:
        for lev in (3.0, 5.0):
            rows.append(evaluate_combo(bars, fname, sig, lev, 0.10, 0.15))

    # Sweep B: Positive R:R ratios across 3x and 5x
    for fname, sig in filters:
        for tp_roi, sl_roi in ((0.15, 0.10), (0.20, 0.10), (0.30, 0.15)):
            for lev in (3.0, 5.0):
                rows.append(evaluate_combo(bars, fname, sig, lev, tp_roi, sl_roi))

    df = pd.DataFrame(rows)
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_PATH, index=False, encoding="utf-8-sig")

    pd.set_option("display.max_columns", 20)
    pd.set_option("display.width", 200)

    print("=== Table 1: Sweep A (User 10% TP / 15% SL ROI @ 3x & 5x, OKX 0.05% Taker Fee) ===")
    sweep_a = df[(df["tp_roi_pct"] == 10) & (df["sl_roi_pct"] == 15)]
    print(sweep_a.to_string(index=False))

    print("\n=== Table 2: Top 12 Combos Ranked by Fixed-100U Full-Year Net PnL (All 80 Combos) ===")
    top12 = df.sort_values(by=["fixed_pnl_u", "profit_factor"], ascending=False).head(12)
    print(top12.to_string(index=False))

    both_pos = df[(df["h1_pnl_u"] > 0) & (df["h2_pnl_u"] > 0)].sort_values(
        by=["fixed_pnl_u", "profit_factor"], ascending=False
    )
    print(f"\n=== Combos Positive in BOTH H1 & H2 2026: {len(both_pos)} / {len(df)} ===")
    if not both_pos.empty:
        print(both_pos.to_string(index=False))

    print(f"\n[saved] {OUT_PATH}")


if __name__ == "__main__":
    main()
