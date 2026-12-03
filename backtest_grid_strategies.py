"""Backtest OKX perpetual grid strategies across 2024 (bull/volatile) and 2026 (bear/trending) ETH & SOL."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

DATA_DIR = Path("data")
OUT_CSV = Path("output/grid_strategies_comparison.csv")
MAKER_FEE = 0.0002
TAKER_FEE = 0.0005
START_CAPITAL = 100.0
WARMUP_BARS = 200


@dataclass(frozen=True)
class GridSpec:
    name: str
    mode: str  # "neutral_fixed", "neutral_reset", "trend_ema200", "er_neutral"
    levels_per_side: int
    max_leverage: float
    step_fixed: float = 0.02
    atr_mult: float = 0.0
    step_min: float = 0.01
    step_max: float = 0.03
    has_stop_reset: bool = True
    er_pause_new: float | None = None
    er_flatten: float | None = None
    cooldown_bars: int = 4


@dataclass
class GridSlot:
    side: int  # +1 long, -1 short
    entry_px: float
    tp_px: float
    qty: float = 0.0
    filled: bool = False
    entry_fee: float = 0.0
    entered_bar: int = -1
    entered_seg: int = -1
    closed_bar: int = -1


def load_coin_year(coin: str, year: str, tf: str = "1h") -> pd.DataFrame:
    if tf == "15m":
        k_path = DATA_DIR / f"OKX-{coin}-SWAP-15m-{year}.csv"
    else:
        k_path = DATA_DIR / f"OKX-{coin}-SWAP-1h-{year}.csv"
    f_path = DATA_DIR / f"{coin}USDT-funding-{year}.csv"
    if not k_path.exists():
        raise FileNotFoundError(f"Missing kline CSV: {k_path}")

    df = pd.read_csv(k_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").drop_duplicates("timestamp").reset_index(drop=True)

    if f_path.exists():
        fdf = pd.read_csv(f_path)
        fdf["timestamp"] = pd.to_datetime(fdf["timestamp"], utc=True)
        fdf = fdf.sort_values("timestamp").drop_duplicates("timestamp")
        df = df.merge(fdf[["timestamp", "funding_rate"]], on="timestamp", how="left")
        df["funding_rate"] = df["funding_rate"].fillna(0.0)
    else:
        df["funding_rate"] = 0.0

    closes = df["close"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    prev_close = np.empty_like(closes)
    prev_close[0] = closes[0]
    prev_close[1:] = closes[:-1]
    tr = np.maximum.reduce([highs - lows, np.abs(highs - prev_close), np.abs(lows - prev_close)])

    df["ema200"] = pd.Series(closes).ewm(span=200, adjust=False).mean()
    df["atr24"] = pd.Series(tr).rolling(24, min_periods=24).mean().bfill()

    diff1 = np.abs(np.diff(closes, prepend=closes[0]))
    net24 = np.abs(closes - np.roll(closes, 24))
    net24[:24] = 0.0
    vol24 = pd.Series(diff1).rolling(24, min_periods=24).sum().fillna(0.0).to_numpy()
    df["er24"] = np.where(vol24 > 1e-12, net24 / vol24, 0.0)
    return df


def _build_grid(
    anchor_px: float,
    step: float,
    levels_per_side: int,
    direction: int,  # 0=neutral, +1=long-only, -1=short-only
    max_leverage: float,
    equity: float,
) -> tuple[list[GridSlot], float, float]:
    slots: list[GridSlot] = []
    budget_notional = equity * max_leverage
    per_slot_notional = budget_notional / max(1, levels_per_side)

    if direction in (0, 1):
        for k in range(1, levels_per_side + 1):
            e_px = anchor_px / ((1.0 + step) ** k)
            tp_px = e_px * (1.0 + step)
            slots.append(GridSlot(side=1, entry_px=e_px, tp_px=tp_px, qty=per_slot_notional / e_px))

    if direction in (0, -1):
        for k in range(1, levels_per_side + 1):
            e_px = anchor_px * ((1.0 + step) ** k)
            tp_px = e_px / (1.0 + step)
            slots.append(GridSlot(side=-1, entry_px=e_px, tp_px=tp_px, qty=per_slot_notional / e_px))

    upper_stop = anchor_px * ((1.0 + step) ** (levels_per_side + 1.5))
    lower_stop = anchor_px / ((1.0 + step) ** (levels_per_side + 1.5))
    return slots, lower_stop, upper_stop


def _grid_step(spec: GridSpec, px: float, atr_val: float) -> float:
    if spec.atr_mult > 0 and px > 0 and atr_val > 0:
        raw = spec.atr_mult * atr_val / px
        return float(min(spec.step_max, max(spec.step_min, raw)))
    return spec.step_fixed


def simulate_grid(df: pd.DataFrame, spec: GridSpec, bars_per_day: int = 24) -> dict[str, object]:
    timestamps = pd.to_datetime(df["timestamp"], utc=True)
    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    frates = df["funding_rate"].to_numpy(dtype=np.float64)
    ema200 = df["ema200"].to_numpy(dtype=np.float64)
    atr24 = df["atr24"].to_numpy(dtype=np.float64)
    er24 = df["er24"].to_numpy(dtype=np.float64)

    n = len(df)
    warmup = min(WARMUP_BARS, n - 10)
    cash_eq = START_CAPITAL
    total_fees = 0.0
    total_funding = 0.0
    grid_closes = 0
    stop_resets = 0
    liquidated = False

    slots: list[GridSlot] = []
    anchor_px = 0.0
    step = spec.step_fixed
    lower_stop = 0.0
    upper_stop = 0.0
    grid_dir = 0
    cooldown = 0

    mtm_series = np.full(n - warmup, START_CAPITAL, dtype=np.float64)

    def _net_qty_and_upnl(px: float) -> tuple[float, float]:
        nq = 0.0
        upnl = 0.0
        for s in slots:
            if s.filled:
                nq += s.side * s.qty
                upnl += s.side * s.qty * (px - s.entry_px)
        return nq, upnl

    def _flatten_all(exit_px: float, fee_rate: float) -> None:
        nonlocal cash_eq, total_fees
        for s in slots:
            if s.filled:
                raw_pnl = s.side * s.qty * (exit_px - s.entry_px)
                ex_fee = s.qty * exit_px * fee_rate
                cash_eq += raw_pnl - ex_fee
                total_fees += ex_fee
                s.filled = False
                s.entry_fee = 0.0
        slots.clear()

    for idx_out, i in enumerate(range(warmup, n)):
        if liquidated:
            mtm_series[idx_out] = 0.0
            continue

        o_px = float(opens[i])
        h_px = float(highs[i])
        l_px = float(lows[i])
        c_px = float(closes[i])
        fr = float(frates[i])
        ema_v = float(ema200[i])
        atr_v = float(atr24[i])
        er_v = float(er24[i])

        # Apply 8h funding on currently held net exposure
        if fr != 0.0 and slots:
            nq, _ = _net_qty_and_upnl(c_px)
            if abs(nq) > 1e-12:
                fp = -nq * c_px * fr
                cash_eq += fp
                total_funding += fp

        # Initialize or re-anchor grid when flat & out of cooldown
        if not slots:
            if cooldown > 0:
                cooldown -= 1
            elif spec.mode == "er_neutral" and spec.er_pause_new is not None and er_v >= spec.er_pause_new:
                pass
            else:
                if spec.mode == "trend_ema200":
                    grid_dir = 1 if o_px >= ema_v else -1
                else:
                    grid_dir = 0
                anchor_px = o_px
                step = _grid_step(spec, o_px, atr_v)
                slots, lower_stop, upper_stop = _build_grid(
                    anchor_px, step, spec.levels_per_side, grid_dir, spec.max_leverage, max(0.0, cash_eq)
                )

        allow_new = True
        if spec.er_pause_new is not None and er_v >= spec.er_pause_new:
            allow_new = False

        # Conservative intra-bar path
        path = (o_px, l_px, h_px, c_px) if c_px >= o_px else (o_px, h_px, l_px, c_px)
        for seg_idx in range(3):
            p0, p1 = path[seg_idx], path[seg_idx + 1]
            if not slots or p0 == p1:
                continue

            if p1 < p0:
                # Moving down: TP shorts, then fill longs
                for s in slots:
                    if s.filled and s.side == -1 and s.entered_seg < seg_idx and p1 <= s.tp_px <= p0:
                        raw_pnl = s.side * s.qty * (s.tp_px - s.entry_px)
                        ex_fee = s.qty * s.tp_px * MAKER_FEE
                        cash_eq += raw_pnl - ex_fee
                        total_fees += ex_fee
                        s.filled = False
                        s.closed_bar = i
                        grid_closes += 1
                if allow_new:
                    for s in slots:
                        if (
                            not s.filled
                            and s.side == 1
                            and s.closed_bar != i
                            and s.entered_bar != i
                            and p1 <= s.entry_px <= p0
                        ):
                            en_fee = s.qty * s.entry_px * MAKER_FEE
                            cash_eq -= en_fee
                            total_fees += en_fee
                            s.filled = True
                            s.entry_fee = en_fee
                            s.entered_bar = i
                            s.entered_seg = seg_idx
            else:
                # Moving up: TP longs, then fill shorts
                for s in slots:
                    if s.filled and s.side == 1 and s.entered_seg < seg_idx and p0 <= s.tp_px <= p1:
                        raw_pnl = s.side * s.qty * (s.tp_px - s.entry_px)
                        ex_fee = s.qty * s.tp_px * MAKER_FEE
                        cash_eq += raw_pnl - ex_fee
                        total_fees += ex_fee
                        s.filled = False
                        s.closed_bar = i
                        grid_closes += 1
                if allow_new:
                    for s in slots:
                        if (
                            not s.filled
                            and s.side == -1
                            and s.closed_bar != i
                            and s.entered_bar != i
                            and p0 <= s.entry_px <= p1
                        ):
                            en_fee = s.qty * s.entry_px * MAKER_FEE
                            cash_eq -= en_fee
                            total_fees += en_fee
                            s.filled = True
                            s.entry_fee = en_fee
                            s.entered_bar = i
                            s.entered_seg = seg_idx

            # Check outer breakout stop within segment if enabled
            if spec.has_stop_reset and slots:
                if spec.mode in ("neutral_reset", "er_neutral"):
                    if p1 >= upper_stop or p0 >= upper_stop:
                        _flatten_all(min(p0, upper_stop) if p0 >= upper_stop else upper_stop, TAKER_FEE)
                        stop_resets += 1
                        cooldown = spec.cooldown_bars
                        break
                    if p1 <= lower_stop or p0 <= lower_stop:
                        _flatten_all(max(p0, lower_stop) if p0 <= lower_stop else lower_stop, TAKER_FEE)
                        stop_resets += 1
                        cooldown = spec.cooldown_bars
                        break
                elif spec.mode == "trend_ema200":
                    if grid_dir == 1 and (p1 <= lower_stop or p0 <= lower_stop):
                        _flatten_all(lower_stop if p0 > lower_stop else p0, TAKER_FEE)
                        stop_resets += 1
                        cooldown = spec.cooldown_bars
                        break
                    if grid_dir == -1 and (p1 >= upper_stop or p0 >= upper_stop):
                        _flatten_all(upper_stop if p0 < upper_stop else p0, TAKER_FEE)
                        stop_resets += 1
                        cooldown = spec.cooldown_bars
                        break

        # End-of-bar regime flip / ER flatten / trailing re-anchor when flat
        if slots:
            if spec.mode == "trend_ema200":
                flip_bear = grid_dir == 1 and c_px < (ema_v - 1.5 * atr_v)
                flip_bull = grid_dir == -1 and c_px > (ema_v + 1.5 * atr_v)
                if flip_bear or flip_bull:
                    _flatten_all(c_px, TAKER_FEE)
                    stop_resets += 1
                    cooldown = spec.cooldown_bars
            elif spec.mode == "er_neutral" and spec.er_flatten is not None and er_v >= spec.er_flatten:
                _flatten_all(c_px, TAKER_FEE)
                stop_resets += 1
                cooldown = spec.cooldown_bars

        # If directional grid has zero open lots and price moved > 2 steps away in trend direction, trail anchor
        if slots and spec.mode == "trend_ema200" and not any(s.filled for s in slots):
            if (grid_dir == 1 and c_px > anchor_px * ((1.0 + step) ** 2)) or (
                grid_dir == -1 and c_px < anchor_px / ((1.0 + step) ** 2)
            ):
                anchor_px = c_px
                step = _grid_step(spec, c_px, atr_v)
                slots, lower_stop, upper_stop = _build_grid(
                    anchor_px, step, spec.levels_per_side, grid_dir, spec.max_leverage, max(0.0, cash_eq)
                )

        _, upnl = _net_qty_and_upnl(c_px)
        mtm = cash_eq + upnl
        if mtm <= 5.0:
            _flatten_all(c_px, TAKER_FEE)
            cash_eq = 0.0
            mtm = 0.0
            liquidated = True
        mtm_series[idx_out] = mtm

    eq_s = pd.Series(mtm_series, index=timestamps.iloc[warmup:].to_numpy())
    daily_eq = eq_s.resample("1D").last().ffill().bfill()
    ret_pct = (float(eq_s.iloc[-1]) / START_CAPITAL - 1.0) * 100.0
    rmax = eq_s.cummax()
    max_dd = float(((eq_s - rmax) / rmax).min() * 100.0)
    d_rets = daily_eq.pct_change().dropna()
    sharpe = (
        float(d_rets.mean() / d_rets.std() * np.sqrt(365.0))
        if len(d_rets) > 1 and float(d_rets.std()) > 0
        else 0.0
    )

    return {
        "end_eq": round(float(eq_s.iloc[-1]), 2),
        "ret_pct": round(ret_pct, 2),
        "max_dd_pct": round(max_dd, 2),
        "sharpe": round(sharpe, 2),
        "grid_closes": grid_closes,
        "stop_resets": stop_resets,
        "fees_u": round(total_fees, 2),
        "funding_u": round(total_funding, 2),
        "liquidated": liquidated,
        "daily_equity": daily_eq,
    }


def main() -> None:
    specs = [
        GridSpec(
            name="G0_固定中性网(无止损,2.5%×10层,1.5x)",
            mode="neutral_fixed",
            levels_per_side=10,
            max_leverage=1.5,
            step_fixed=0.025,
            has_stop_reset=False,
        ),
        GridSpec(
            name="G1a_中性等比网+破网止损(1.5%×5层,2x)",
            mode="neutral_reset",
            levels_per_side=5,
            max_leverage=2.0,
            step_fixed=0.015,
            has_stop_reset=True,
        ),
        GridSpec(
            name="G1b_中性等比网+破网止损(2.5%×5层,2x)",
            mode="neutral_reset",
            levels_per_side=5,
            max_leverage=2.0,
            step_fixed=0.025,
            has_stop_reset=True,
        ),
        GridSpec(
            name="G2a_顺EMA200动态ATR网(2x,ER>=0.35暂停)",
            mode="trend_ema200",
            levels_per_side=5,
            max_leverage=2.0,
            atr_mult=0.8,
            step_min=0.010,
            step_max=0.030,
            has_stop_reset=True,
            er_pause_new=0.35,
        ),
        GridSpec(
            name="G2b_顺EMA200动态ATR网(1.5x,宽间距)",
            mode="trend_ema200",
            levels_per_side=5,
            max_leverage=1.5,
            atr_mult=1.2,
            step_min=0.012,
            step_max=0.035,
            has_stop_reset=True,
            er_pause_new=0.35,
        ),
        GridSpec(
            name="G3_ER震荡专属中性网(ER<0.28,2x)",
            mode="er_neutral",
            levels_per_side=5,
            max_leverage=2.0,
            atr_mult=0.8,
            step_min=0.010,
            step_max=0.025,
            has_stop_reset=True,
            er_pause_new=0.28,
            er_flatten=0.42,
        ),
    ]

    datasets: dict[tuple[str, str, str], pd.DataFrame] = {}
    for year in ("2024", "2026"):
        for coin in ("ETH", "SOL"):
            datasets[(year, coin, "1h")] = load_coin_year(coin, year, tf="1h")
    if (DATA_DIR / "OKX-SOL-SWAP-15m-2026.csv").exists():
        datasets[("2026", "SOL", "15m")] = load_coin_year("SOL", "2026", tf="15m")

    rows: list[dict[str, object]] = []
    daily_curves: dict[tuple[str, str, str], pd.Series] = {}

    for (year, coin, tf), df in datasets.items():
        bnh = (float(df["close"].iloc[-1]) / float(df["open"].iloc[min(WARMUP_BARS, len(df) - 1)]) - 1.0) * 100.0
        for sp in specs:
            res = simulate_grid(df, sp, bars_per_day=(96 if tf == "15m" else 24))
            daily_curves[(sp.name, year, f"{coin}_{tf}")] = res["daily_equity"]  # type: ignore[assignment]
            rows.append(
                {
                    "strategy": sp.name,
                    "period": year,
                    "coin": f"{coin} ({tf.upper()})",
                    "bnh_pct": round(bnh, 2),
                    "end_eq": res["end_eq"],
                    "ret_pct": res["ret_pct"],
                    "max_dd_pct": res["max_dd_pct"],
                    "sharpe": res["sharpe"],
                    "grid_closes": res["grid_closes"],
                    "stop_resets": res["stop_resets"],
                    "fees_u": res["fees_u"],
                    "funding_u": res["funding_u"],
                    "liquidated": res["liquidated"],
                }
            )

    # Combined 50% ETH + 50% SOL portfolio per year
    combo_rows: list[dict[str, object]] = []
    combo_daily: dict[tuple[str, str], pd.Series] = {}
    for year in ("2024", "2026"):
        for sp in specs:
            s_eth = daily_curves[(sp.name, year, "ETH_1h")]
            s_sol = daily_curves[(sp.name, year, "SOL_1h")]
            comb = (0.5 * s_eth + 0.5 * s_sol).dropna()
            combo_daily[(sp.name, year)] = comb
            rmax = comb.cummax()
            dd = float(((comb - rmax) / rmax).min() * 100.0)
            rets = comb.pct_change().dropna()
            sh = float(rets.mean() / rets.std() * np.sqrt(365.0)) if len(rets) > 1 and float(rets.std()) > 0 else 0.0
            combo_rows.append(
                {
                    "strategy": sp.name,
                    "period": year,
                    "ret_pct": round((float(comb.iloc[-1]) / float(comb.iloc[0]) - 1.0) * 100.0, 2),
                    "max_dd_pct": round(dd, 2),
                    "sharpe": round(sh, 2),
                }
            )

    out_df = pd.DataFrame(rows)
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    out_df.to_csv(OUT_CSV, index=False, encoding="utf-8-sig")

    pd.set_option("display.max_columns", 20)
    pd.set_option("display.width", 200)
    print("=== Table 1: Per-Coin Grid Backtest (OKX 2024 Bull/Volatile & 2026 Bear/Trending, Maker=0.02%/Taker=0.05%) ===")
    print(out_df.to_string(index=False))

    print("\n=== Table 2: Equal-Weight 50% ETH + 50% SOL Grid Portfolio ===")
    print(pd.DataFrame(combo_rows).to_string(index=False))

    # Portfolio synergy check vs existing Strategy A (output/pods_equity_2024.csv & 2026)
    synergy_rows: list[dict[str, object]] = []
    for year in ("2024", "2026"):
        eq_file = Path(f"output/pods_equity_{year}.csv")
        if not eq_file.exists():
            continue
        edf = pd.read_csv(eq_file)
        edf["timestamp"] = pd.to_datetime(edf["timestamp"], utc=True)
        edf = edf.set_index("timestamp")
        if "TOTAL" not in edf.columns:
            continue
        strat_a = (edf["TOTAL"] / float(edf["TOTAL"].iloc[0])) * 100.0
        a_rets = strat_a.pct_change().dropna()
        a_rmax = strat_a.cummax()
        a_dd = float(((strat_a - a_rmax) / a_rmax).min() * 100.0)
        a_sh = float(a_rets.mean() / a_rets.std() * np.sqrt(365.0)) if float(a_rets.std()) > 0 else 0.0
        a_ret = (float(strat_a.iloc[-1]) / 100.0 - 1.0) * 100.0

        for sp in specs:
            g = combo_daily[(sp.name, year)].copy()
            g.index = pd.to_datetime(g.index, utc=True)
            joined = pd.concat([strat_a.rename("A"), g.rename("G")], axis=1).dropna()
            if len(joined) < 10:
                continue
            r_df = joined.pct_change().dropna()
            corr = float(r_df["A"].corr(r_df["G"]))
            blend = 0.7 * (joined["A"] / float(joined["A"].iloc[0]) * 100.0) + 0.3 * (joined["G"] / float(joined["G"].iloc[0]) * 100.0)
            b_rmax = blend.cummax()
            b_dd = float(((blend - b_rmax) / b_rmax).min() * 100.0)
            b_rets = blend.pct_change().dropna()
            b_sh = float(b_rets.mean() / b_rets.std() * np.sqrt(365.0)) if float(b_rets.std()) > 0 else 0.0
            b_ret = (float(blend.iloc[-1]) / 100.0 - 1.0) * 100.0
            synergy_rows.append(
                {
                    "period": year,
                    "grid": sp.name,
                    "A_ret%": round(a_ret, 2),
                    "A_dd%": round(a_dd, 2),
                    "A_sh": round(a_sh, 2),
                    "corr(A,G)": round(corr, 3),
                    "70A+30G_ret%": round(b_ret, 2),
                    "70A+30G_dd%": round(b_dd, 2),
                    "70A+30G_sh": round(b_sh, 2),
                }
            )

    if synergy_rows:
        print("\n=== Table 3: Synergy with Strategy A (70% Strategy A + 30% Grid) ===")
        print(pd.DataFrame(synergy_rows).to_string(index=False))

    print(f"\n[saved] {OUT_CSV}")


if __name__ == "__main__":
    main()
