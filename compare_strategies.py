"""Side-by-side comparison of Strategy A (Perp ATR Trend), Strategy B (Funding Arb), and Benchmarks."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pandas as pd

from backtest_funding_arb import run_b1_spot_perp
from backtest_funding_arb import run_b2_cross_exchange
from backtest_perp_trend import load_1h_csv
from backtest_perp_trend import load_funding_csv
from backtest_perp_trend import run_perp_backtest


def compute_metrics(
    period: str,
    strategy: str,
    daily_equity: pd.Series,
    trades: int,
    total_fees: float,
    net_funding: float,
    win_rate_pct: float | None = None,
) -> dict:
    """Compute unified performance metrics from a UTC daily equity series."""
    start_eq = float(daily_equity.iloc[0])
    end_eq = float(daily_equity.iloc[-1])
    net_pnl = end_eq - start_eq
    total_ret_pct = (net_pnl / start_eq) * 100.0

    days = max((daily_equity.index[-1] - daily_equity.index[0]).total_seconds() / 86400.0, 1.0)
    ann_ret_pct = ((end_eq / start_eq) ** (365.0 / days) - 1.0) * 100.0 if end_eq > 0 else -100.0

    max_dd_pct = float(((daily_equity / daily_equity.cummax()) - 1.0).min() * 100.0)
    daily_ret = daily_equity.pct_change().dropna()
    if len(daily_ret) > 1 and float(daily_ret.std()) > 1e-12:
        sharpe = float(daily_ret.mean() / daily_ret.std() * math.sqrt(365.0))
    else:
        sharpe = 0.0
    calmar = (ann_ret_pct / abs(max_dd_pct)) if abs(max_dd_pct) > 1e-9 else 0.0

    return {
        "period": period,
        "strategy": strategy,
        "days": round(days, 1),
        "start_usdt": round(start_eq, 2),
        "end_usdt": round(end_eq, 2),
        "net_pnl": round(net_pnl, 2),
        "total_ret_pct": round(total_ret_pct, 2),
        "ann_ret_pct": round(ann_ret_pct, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "trades": int(trades),
        "win_rate_pct": round(win_rate_pct, 2) if win_rate_pct is not None else None,
        "fees_usdt": round(total_fees, 2),
        "funding_usdt": round(net_funding, 2),
    }


def _buy_and_hold_daily(spot_1h_path: Path, starting_usdt: float = 1_000.0) -> tuple[pd.Series, float]:
    df = load_1h_csv(spot_1h_path)
    px = df["close"].astype(float)
    fee_rate = 0.0010
    qty = (starting_usdt * (1.0 - fee_rate)) / float(px.iloc[0])
    equity_1h = qty * px
    daily_grid = pd.date_range(
        start=px.index[0].ceil("1D"),
        end=px.index[-1].floor("1D"),
        freq="1D",
        tz="UTC",
    )
    eval_points = sorted({px.index[0], *daily_grid.tolist(), px.index[-1]})
    vals = [starting_usdt] + [float(equity_1h.asof(ts)) for ts in eval_points[1:]]
    daily_eq = pd.Series(vals, index=pd.DatetimeIndex(eval_points, tz="UTC"))
    # Deduct entry fee in reported fees (sell fee not deducted on hold benchmark).
    return daily_eq, starting_usdt * fee_rate


def _build_okx_2026_combined_funding(out_path: Path) -> Path:
    """Combine Binance Jan-Aug funding proxy with actual OKX Sep-Nov funding for 2026 YTD OKX perp test."""
    bin_f = load_funding_csv(Path("data/BTCUSDT-funding-2026.csv"))
    okx_f = load_funding_csv(Path("data/OKX-BTC-SWAP-funding.csv"))
    cutoff = okx_f.index[0]
    combined = pd.concat([bin_f.loc[bin_f.index < cutoff], okx_f]).sort_index()
    out_df = combined.reset_index()
    out_df["timestamp"] = out_df["timestamp"].dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    out_df.to_csv(out_path, index=False)
    return out_path


def _print_table(title: str, rows: list[dict]) -> None:
    df = pd.DataFrame(rows)
    cols = [
        "strategy",
        "days",
        "end_usdt",
        "net_pnl",
        "total_ret_pct",
        "ann_ret_pct",
        "max_dd_pct",
        "sharpe",
        "calmar",
        "trades",
        "fees_usdt",
        "funding_usdt",
    ]
    print("\n" + "=" * 116)
    print(title)
    print("=" * 116)
    print(df[cols].to_string(index=False))


def run_period(
    period_label: str,
    spot_1h: Path,
    bin_perp_1h: Path,
    okx_swap_1h: Path,
    bin_funding: Path,
    okx_funding: Path,
    starting_usdt: float = 1_000.0,
) -> tuple[list[dict], pd.DataFrame]:
    """Run all single-period strategies + benchmarks on 1,000 USDT."""
    bh_eq, bh_fee = _buy_and_hold_daily(spot_1h, starting_usdt)
    base_ema = run_perp_backtest(
        name="Baseline: Perp EMA(20,50) (OKX)",
        exchange="okx",
        klines_1h_path=okx_swap_1h,
        funding_path=okx_funding,
        strategy_kind="ema_cross",
        starting_usdt=starting_usdt,
    )
    strat_a_bin = run_perp_backtest(
        name="A: ATR Trend (Binance 0.001)",
        exchange="binance",
        klines_1h_path=bin_perp_1h,
        funding_path=bin_funding,
        strategy_kind="atr_trend",
        starting_usdt=starting_usdt,
    )
    strat_a_okx = run_perp_backtest(
        name="A: ATR Trend (OKX 0.0001)",
        exchange="okx",
        klines_1h_path=okx_swap_1h,
        funding_path=okx_funding,
        strategy_kind="atr_trend",
        starting_usdt=starting_usdt,
    )
    b1_hold = run_b1_spot_perp(
        name="B1-Hold: Spot+Perp Arb (Always)",
        spot_1h_path=spot_1h,
        perp_1h_path=bin_perp_1h,
        funding_path=bin_funding,
        filtered=False,
        starting_usdt=starting_usdt,
    )
    b1_filt = run_b1_spot_perp(
        name="B1-Filter: Spot+Perp Arb (Filtered)",
        spot_1h_path=spot_1h,
        perp_1h_path=bin_perp_1h,
        funding_path=bin_funding,
        filtered=True,
        starting_usdt=starting_usdt,
    )

    rows = [
        compute_metrics(period_label, "Benchmark: Buy & Hold (1x Spot)", bh_eq, 1, bh_fee, 0.0),
        compute_metrics(
            period_label, base_ema.name, base_ema.daily_equity,
            base_ema.trades, base_ema.total_fees, base_ema.net_funding, base_ema.win_rate_pct,
        ),
        compute_metrics(
            period_label, strat_a_bin.name, strat_a_bin.daily_equity,
            strat_a_bin.trades, strat_a_bin.total_fees, strat_a_bin.net_funding, strat_a_bin.win_rate_pct,
        ),
        compute_metrics(
            period_label, strat_a_okx.name, strat_a_okx.daily_equity,
            strat_a_okx.trades, strat_a_okx.total_fees, strat_a_okx.net_funding, strat_a_okx.win_rate_pct,
        ),
        compute_metrics(
            period_label, b1_hold.name, b1_hold.daily_equity,
            b1_hold.trades, b1_hold.total_fees, b1_hold.net_funding,
        ),
        compute_metrics(
            period_label, b1_filt.name, b1_filt.daily_equity,
            b1_filt.trades, b1_filt.total_fees, b1_filt.net_funding,
        ),
    ]

    curves = pd.DataFrame(
        {
            "buy_and_hold": bh_eq,
            "baseline_ema_okx": base_ema.daily_equity,
            "strat_a_binance": strat_a_bin.daily_equity,
            "strat_a_okx": strat_a_okx.daily_equity,
            "b1_hold": b1_hold.daily_equity,
            "b1_filter": b1_filt.daily_equity,
        }
    )
    return rows, curves


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)

    okx_2026_combined_funding = _build_okx_2026_combined_funding(
        Path("data/OKX-BTC-SWAP-funding-2026-combined.csv")
    )

    rows_2024, curves_2024 = run_period(
        period_label="2024",
        spot_1h=Path("data/BTCUSDT-1h.csv"),
        bin_perp_1h=Path("data/BTCUSDT-PERP-1h-2024.csv"),
        okx_swap_1h=Path("data/OKX-BTC-SWAP-1h-2024.csv"),
        bin_funding=Path("data/BTCUSDT-funding-2024.csv"),
        okx_funding=Path("data/BTCUSDT-funding-2024.csv"),  # Binance BTC funding proxy for 2024 OKX test
    )

    rows_2026, curves_2026 = run_period(
        period_label="2026-YTD",
        spot_1h=Path("data/BTCUSDT-1h-2026.csv"),
        bin_perp_1h=Path("data/BTCUSDT-PERP-1h-2026.csv"),
        okx_swap_1h=Path("data/OKX-BTC-SWAP-1h-2026.csv"),
        bin_funding=Path("data/BTCUSDT-funding-2026.csv"),
        okx_funding=okx_2026_combined_funding,
    )

    # Strategy B2: Binance <-> OKX Cross-Exchange Funding Spread Arb over exact overlap.
    b2_maker = run_b2_cross_exchange(
        name="B2-Maker: Binance<->OKX (0.02%/leg)",
        bin_perp_1h_path=Path("data/BTCUSDT-PERP-1h-2026.csv"),
        okx_swap_1h_path=Path("data/OKX-BTC-SWAP-1h-2026.csv"),
        bin_funding_path=Path("data/BTCUSDT-funding-2026.csv"),
        okx_funding_path=Path("data/OKX-BTC-SWAP-funding.csv"),
        fee_mode="maker",
    )
    b2_taker = run_b2_cross_exchange(
        name="B2-Taker: Binance<->OKX (0.05%+1bp/leg)",
        bin_perp_1h_path=Path("data/BTCUSDT-PERP-1h-2026.csv"),
        okx_swap_1h_path=Path("data/OKX-BTC-SWAP-1h-2026.csv"),
        bin_funding_path=Path("data/BTCUSDT-funding-2026.csv"),
        okx_funding_path=Path("data/OKX-BTC-SWAP-funding.csv"),
        fee_mode="taker",
    )
    overlap_label = (
        f"{b2_maker.daily_equity.index[0].strftime('%Y-%m-%d')}.."
        f"{b2_maker.daily_equity.index[-1].strftime('%Y-%m-%d')}"
    )
    rows_b2 = [
        compute_metrics(
            overlap_label, b2_maker.name, b2_maker.daily_equity,
            b2_maker.trades, b2_maker.total_fees, b2_maker.net_funding,
        ),
        compute_metrics(
            overlap_label, b2_taker.name, b2_taker.daily_equity,
            b2_taker.trades, b2_taker.total_fees, b2_taker.net_funding,
        ),
    ]

    _print_table("2024 Full Year Comparison (Initial Capital: 1,000.00 USDT)", rows_2024)
    _print_table("2026 YTD Comparison (Initial Capital: 1,000.00 USDT)", rows_2026)
    _print_table(f"Strategy B2 Cross-Exchange Overlap ({overlap_label}, 1,000.00 USDT)", rows_b2)

    all_rows = rows_2024 + rows_2026 + rows_b2
    pd.DataFrame(all_rows).to_csv(output_dir / "comparison_summary.csv", index=False)
    curves_2024.to_csv(output_dir / "equity_curves_2024.csv")
    curves_2026.to_csv(output_dir / "equity_curves_2026.csv")
    pd.DataFrame(
        {"b2_maker": b2_maker.daily_equity, "b2_taker": b2_taker.daily_equity}
    ).to_csv(output_dir / "cross_exchange_b2.csv")

    print(f"\nSaved comparison reports to {output_dir.resolve()}")


if __name__ == "__main__":
    main()
