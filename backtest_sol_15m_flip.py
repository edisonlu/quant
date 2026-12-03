"""Backtest 2026 OKX SOL-USDT-SWAP 15M first-candle flip strategy (TP/SL + leverage)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import time
from typing import Literal

import numpy as np
import pandas as pd
import requests

from config_store import resolve_proxy_url

OKX_HISTORY_CANDLES_URL = "https://www.okx.com/api/v5/market/history-candles"
OKX_CANDLES_URL = "https://www.okx.com/api/v5/market/candles"
DEFAULT_DATA_PATH = Path("data/OKX-SOL-SWAP-15m-2026.csv")
DEFAULT_OUT_PATH = Path("output/sol_15m_flip_2026.csv")

BAR_MS = 15 * 60 * 1000
START_2026_UTC = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)


def download_okx_sol_15m_2026(
    out_path: Path = DEFAULT_DATA_PATH,
    force: bool = False,
) -> Path:
    """Download 2026 YTD OKX SOL-USDT-SWAP 15m klines via public REST API."""
    if out_path.exists() and not force:
        df_existing = pd.read_csv(out_path)
        if not df_existing.empty:
            print(
                f"[cache] {out_path} ({len(df_existing)} rows, "
                f"{df_existing['timestamp'].iloc[0]} -> {df_existing['timestamp'].iloc[-1]})"
            )
            return out_path

    proxy, _ = resolve_proxy_url()
    session = requests.Session()
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
        print(f"[proxy] Using {proxy}")

    start_ms = int(START_2026_UTC.timestamp() * 1000)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    cursor_ms = now_ms + BAR_MS

    rows_by_open_ts: dict[int, list[str]] = {}
    pages = 0
    print("[download] Fetching OKX SOL-USDT-SWAP 15m candles (2026 YTD)...")

    # First grab the freshest recent bars from /candles (history-candles sometimes lags by a few hours)
    try:
        r_recent = session.get(
            OKX_CANDLES_URL,
            params={"instId": "SOL-USDT-SWAP", "bar": "15m", "limit": "300"},
            timeout=30,
        )
        r_recent.raise_for_status()
        p_recent = r_recent.json()
        if p_recent.get("code") == "0":
            for item in p_recent.get("data", []):
                ts_open = int(item[0])
                if start_ms <= ts_open <= now_ms:
                    rows_by_open_ts[ts_open] = item
    except Exception as exc:
        print(f"[warn] Recent /candles fetch failed ({exc}), continuing with /history-candles")

    while cursor_ms > start_ms:
        resp = session.get(
            OKX_HISTORY_CANDLES_URL,
            params={
                "instId": "SOL-USDT-SWAP",
                "bar": "15m",
                "after": str(cursor_ms),
                "limit": "300",
            },
            timeout=30,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != "0":
            raise RuntimeError(f"OKX API error: {payload}")
        batch = payload.get("data", [])
        if not batch:
            break

        for item in batch:
            ts_open = int(item[0])
            if start_ms <= ts_open <= now_ms:
                rows_by_open_ts[ts_open] = item

        oldest_ts = min(int(item[0]) for item in batch)
        pages += 1
        if pages % 25 == 0:
            oldest_iso = datetime.fromtimestamp(oldest_ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
            print(f"  ... page {pages}, rows={len(rows_by_open_ts)}, reached {oldest_iso} UTC")
        if oldest_ts >= cursor_ms or oldest_ts <= start_ms:
            break
        cursor_ms = oldest_ts
        time.sleep(0.08)

    if not rows_by_open_ts:
        raise ValueError("No OKX 15m candles fetched for SOL-USDT-SWAP 2026.")

    raw_df = pd.DataFrame(list(rows_by_open_ts.values())).iloc[:, :6]
    raw_df.columns = ["open_time", "open", "high", "low", "close", "volume"]
    open_dt = pd.to_datetime(pd.to_numeric(raw_df["open_time"], errors="raise"), unit="ms", utc=True)
    close_dt = open_dt + pd.Timedelta(minutes=15)

    out = pd.DataFrame(
        {
            "timestamp": close_dt,
            "open": pd.to_numeric(raw_df["open"], errors="raise"),
            "high": pd.to_numeric(raw_df["high"], errors="raise"),
            "low": pd.to_numeric(raw_df["low"], errors="raise"),
            "close": pd.to_numeric(raw_df["close"], errors="raise"),
            "volume": pd.to_numeric(raw_df["volume"], errors="raise"),
        }
    )
    out = out.sort_values("timestamp").drop_duplicates(subset=["timestamp"]).reset_index(drop=True)
    if out.isna().any().any():
        raise ValueError("NaNs detected in downloaded 15m klines.")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_to_save = out.copy()
    out_to_save["timestamp"] = out_to_save["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    out_to_save.to_csv(out_path, index=False)
    print(
        f"[saved] {out_path}: {len(out_to_save)} rows "
        f"({out_to_save['timestamp'].iloc[0]} -> {out_to_save['timestamp'].iloc[-1]})"
    )
    return out_path


@dataclass(frozen=True)
class FlipBacktestResult:
    scenario: str
    pct_mode: str
    leverage: float
    reverse_on_signal: bool
    tp_pct: float
    sl_pct: float
    tp_price_pct: float
    sl_price_pct: float
    start_eq: float
    end_eq: float
    ret_pct: float
    gross_ret_pct: float
    max_dd_pct: float
    trades: int
    wins: int
    losses: int
    win_rate_pct: float
    profit_factor: float
    avg_hold_bars: float
    total_fees_usdt: float
    liquidations: int


def _simulate_flip(
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    leverage: float,
    tp_pct: float,
    sl_pct: float,
    pct_mode: Literal["margin_roi", "price_move"],
    reverse_on_signal: bool,
    taker_fee: float,
    initial_capital: float,
) -> dict[str, float | int]:
    if pct_mode == "margin_roi":
        tp_move = tp_pct / leverage
        sl_move = sl_pct / leverage
    elif pct_mode == "price_move":
        tp_move = tp_pct
        sl_move = sl_pct
    else:
        raise ValueError(f"Unsupported pct_mode: {pct_mode}")

    liq_move = 0.95 / leverage
    eff_sl_move = min(sl_move, liq_move)
    sl_is_liq = sl_move >= liq_move - 1e-12

    n = len(closes)
    # Signal at bar i (computed from bar i-1 and bar i close/open) executes at bar i+1 open.
    prev_bear = (closes[:-1] < opens[:-1])
    prev_bull = (closes[:-1] > opens[:-1])
    cur_bull = (closes[1:] > opens[1:])
    cur_bear = (closes[1:] < opens[1:])

    sig_arr = np.zeros(n, dtype=np.int8)
    sig_arr[1:] = np.where(prev_bear & cur_bull, 1, np.where(prev_bull & cur_bear, -1, 0))

    eq = initial_capital
    peak_eq = initial_capital
    max_dd = 0.0

    pos = 0  # +1 long, -1 short, 0 flat
    entry_px = 0.0
    qty = 0.0
    entry_bar = 0
    tp_px = 0.0
    sl_px = 0.0
    entry_fee = 0.0

    trades = 0
    wins = 0
    losses = 0
    gross_profit = 0.0
    gross_loss = 0.0
    total_hold_bars = 0
    total_fees = 0.0
    liquidations = 0

    def _enter(side: int, px: float, bar_idx: int) -> None:
        nonlocal pos, entry_px, qty, entry_bar, tp_px, sl_px, entry_fee, eq, total_fees
        pos = side
        entry_px = px
        notional = eq * leverage
        qty = notional / px
        entry_fee = notional * taker_fee
        eq -= entry_fee
        total_fees += entry_fee
        entry_bar = bar_idx
        if side == 1:
            tp_px = px * (1.0 + tp_move)
            sl_px = px * (1.0 - eff_sl_move)
        else:
            tp_px = px * (1.0 - tp_move)
            sl_px = px * (1.0 + eff_sl_move)

    def _exit(exit_px: float, bar_idx: int, is_liq: bool = False) -> None:
        nonlocal pos, eq, trades, wins, losses, gross_profit, gross_loss, total_hold_bars, total_fees, liquidations
        exit_fee = (qty * exit_px) * taker_fee
        raw_pnl = qty * (exit_px - entry_px) * pos
        net_trade_pnl = raw_pnl - entry_fee - exit_fee
        eq = max(0.0, eq + raw_pnl - exit_fee)
        total_fees += exit_fee
        trades += 1
        total_hold_bars += max(1, bar_idx - entry_bar + 1)
        if is_liq:
            liquidations += 1
        if net_trade_pnl > 0:
            wins += 1
            gross_profit += net_trade_pnl
        else:
            losses += 1
            gross_loss += abs(net_trade_pnl)
        pos = 0

    for i in range(2, n):
        pending_sig = int(sig_arr[i - 1])

        if pos == 0:
            if pending_sig != 0 and eq > 1.0:
                _enter(pending_sig, float(opens[i]), i)
        elif reverse_on_signal and pending_sig == -pos:
            _exit(float(opens[i]), i - 1, is_liq=False)
            if eq > 1.0:
                _enter(pending_sig, float(opens[i]), i)

        # Evaluate intra-bar SL (conservative first) then TP on bar i
        if pos == 1:
            if lows[i] <= sl_px:
                _exit(sl_px, i, is_liq=sl_is_liq)
            elif highs[i] >= tp_px:
                _exit(tp_px, i, is_liq=False)
        elif pos == -1:
            if highs[i] >= sl_px:
                _exit(sl_px, i, is_liq=sl_is_liq)
            elif lows[i] <= tp_px:
                _exit(tp_px, i, is_liq=False)

        # Mark-to-market equity for max drawdown tracking
        if pos == 0:
            mtm_eq = eq
        else:
            mtm_eq = max(0.0, eq + qty * (float(closes[i]) - entry_px) * pos)
        if mtm_eq > peak_eq:
            peak_eq = mtm_eq
        if peak_eq > 0:
            dd = (mtm_eq - peak_eq) / peak_eq * 100.0
            if dd < max_dd:
                max_dd = dd

    # Settle any still-open position at last bar close for final equity comparison
    end_eq = eq if pos == 0 else max(0.0, eq + qty * (float(closes[-1]) - entry_px) * pos)
    win_rate = (wins / trades * 100.0) if trades > 0 else 0.0
    pf = (gross_profit / gross_loss) if gross_loss > 1e-9 else (999.0 if gross_profit > 0 else 0.0)
    avg_hold = (total_hold_bars / trades) if trades > 0 else 0.0

    return {
        "tp_price_pct": tp_move * 100.0,
        "sl_price_pct": eff_sl_move * 100.0,
        "end_eq": end_eq,
        "ret_pct": (end_eq / initial_capital - 1.0) * 100.0,
        "max_dd_pct": max_dd,
        "trades": trades,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": win_rate,
        "profit_factor": pf,
        "avg_hold_bars": avg_hold,
        "total_fees_usdt": total_fees,
        "liquidations": liquidations,
    }


def run_flip_backtest(
    df: pd.DataFrame,
    scenario: str,
    leverage: float,
    tp_pct: float = 0.10,
    sl_pct: float = 0.15,
    pct_mode: Literal["margin_roi", "price_move"] = "margin_roi",
    reverse_on_signal: bool = False,
    taker_fee: float = 0.0005,
    initial_capital: float = 100.0,
) -> FlipBacktestResult:
    """Run one scenario (both net of taker fees and zero-fee gross baseline)."""
    opens = df["open"].to_numpy(dtype=np.float64)
    highs = df["high"].to_numpy(dtype=np.float64)
    lows = df["low"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)

    net = _simulate_flip(
        opens, highs, lows, closes,
        leverage=leverage, tp_pct=tp_pct, sl_pct=sl_pct,
        pct_mode=pct_mode, reverse_on_signal=reverse_on_signal,
        taker_fee=taker_fee, initial_capital=initial_capital,
    )
    gross = _simulate_flip(
        opens, highs, lows, closes,
        leverage=leverage, tp_pct=tp_pct, sl_pct=sl_pct,
        pct_mode=pct_mode, reverse_on_signal=reverse_on_signal,
        taker_fee=0.0, initial_capital=initial_capital,
    )

    return FlipBacktestResult(
        scenario=scenario,
        pct_mode=pct_mode,
        leverage=leverage,
        reverse_on_signal=reverse_on_signal,
        tp_pct=tp_pct * 100.0,
        sl_pct=sl_pct * 100.0,
        tp_price_pct=round(float(net["tp_price_pct"]), 3),
        sl_price_pct=round(float(net["sl_price_pct"]), 3),
        start_eq=initial_capital,
        end_eq=round(float(net["end_eq"]), 2),
        ret_pct=round(float(net["ret_pct"]), 2),
        gross_ret_pct=round(float(gross["ret_pct"]), 2),
        max_dd_pct=round(float(net["max_dd_pct"]), 2),
        trades=int(net["trades"]),
        wins=int(net["wins"]),
        losses=int(net["losses"]),
        win_rate_pct=round(float(net["win_rate_pct"]), 2),
        profit_factor=round(float(net["profit_factor"]), 3),
        avg_hold_bars=round(float(net["avg_hold_bars"]), 1),
        total_fees_usdt=round(float(net["total_fees_usdt"]), 2),
        liquidations=int(net["liquidations"]),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest SOL 15M candle-flip strategy on 2026 OKX data.")
    parser.add_argument("--force-download", action="store_true", help="Re-download 15m data from OKX.")
    args = parser.parse_args()

    csv_path = download_okx_sol_15m_2026(DEFAULT_DATA_PATH, force=args.force_download)
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)

    bnh_ret = (float(df["close"].iloc[-1]) / float(df["open"].iloc[0]) - 1.0) * 100.0
    opens = df["open"].to_numpy(dtype=np.float64)
    closes = df["close"].to_numpy(dtype=np.float64)
    long_sigs = int(np.sum((closes[:-1] < opens[:-1]) & (closes[1:] > opens[1:])))
    short_sigs = int(np.sum((closes[:-1] > opens[:-1]) & (closes[1:] < opens[1:])))

    print(
        f"\n[data] OKX SOL-USDT-SWAP 15M | bars={len(df)} | "
        f"{df['timestamp'].iloc[0].strftime('%Y-%m-%d %H:%M')} -> {df['timestamp'].iloc[-1].strftime('%Y-%m-%d %H:%M')} UTC"
    )
    print(
        f"[benchmark] SOL 2026 YTD Buy&Hold: {bnh_ret:+.2f}% "
        f"(open={df['open'].iloc[0]:.2f} -> close={df['close'].iloc[-1]:.2f}) | "
        f"raw flip signals: long={long_sigs}, short={short_sigs}"
    )

    specs: list[tuple[str, float, float, float, Literal["margin_roi", "price_move"], bool]] = [
        # 口径 A: 保证金 ROI 10% 止盈 / 15% 止损 (等 TP/SL)
        ("ROI 10%/15% @ 1x (等TP/SL)", 1.0, 0.10, 0.15, "margin_roi", False),
        ("ROI 10%/15% @ 3x (等TP/SL)", 3.0, 0.10, 0.15, "margin_roi", False),
        ("ROI 10%/15% @ 5x (等TP/SL)", 5.0, 0.10, 0.15, "margin_roi", False),
        ("ROI 10%/15% @ 10x (等TP/SL)", 10.0, 0.10, 0.15, "margin_roi", False),
        # 口径 B: 标的价格幅度 10% 止盈 / 15% 止损 (等 TP/SL)
        ("标的价格 10%/15% @ 1x (等TP/SL)", 1.0, 0.10, 0.15, "price_move", False),
        ("标的价格 10%/15% @ 3x (等TP/SL)", 3.0, 0.10, 0.15, "price_move", False),
        ("标的价格 10%/15% @ 5x (等TP/SL)", 5.0, 0.10, 0.15, "price_move", False),
        # 对照 1: 保证金 ROI 10%/15% + 反向信号直接反手
        ("ROI 10%/15% @ 3x (遇反向信号反手)", 3.0, 0.10, 0.15, "margin_roi", True),
        ("ROI 10%/15% @ 5x (遇反向信号反手)", 5.0, 0.10, 0.15, "margin_roi", True),
        # 对照 2: 同信号翻转盈亏比 (15% TP / 10% SL, 20% TP / 10% SL)
        ("对照 ROI 15%/10% @ 3x (正盈亏比)", 3.0, 0.15, 0.10, "margin_roi", False),
        ("对照 ROI 15%/10% @ 5x (正盈亏比)", 5.0, 0.15, 0.10, "margin_roi", False),
        ("对照 ROI 20%/10% @ 5x (2:1盈亏比)", 5.0, 0.20, 0.10, "margin_roi", False),
    ]

    results = [
        run_flip_backtest(
            df,
            scenario=name,
            leverage=lev,
            tp_pct=tp,
            sl_pct=sl,
            pct_mode=mode,
            reverse_on_signal=rev,
        )
        for name, lev, tp, sl, mode, rev in specs
    ]

    res_df = pd.DataFrame([r.__dict__ for r in results])
    DEFAULT_OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    res_df.to_csv(DEFAULT_OUT_PATH, index=False, encoding="utf-8-sig")

    pd.set_option("display.max_columns", 20)
    pd.set_option("display.width", 180)
    cols = [
        "scenario", "leverage", "tp_price_pct", "sl_price_pct",
        "end_eq", "ret_pct", "gross_ret_pct", "max_dd_pct",
        "trades", "win_rate_pct", "profit_factor", "avg_hold_bars",
        "total_fees_usdt", "liquidations",
    ]
    print("\n=== Backtest Summary (Start = 100.00 U, OKX Taker 0.05%/side) ===")
    print(res_df[cols].to_string(index=False))
    print(f"\n[saved] {DEFAULT_OUT_PATH}")


if __name__ == "__main__":
    main()
