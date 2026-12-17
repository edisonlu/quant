"""Multi-coin (BTC+ETH+SOL) perpetual portfolio backtest and 27-point parameter sensitivity grid."""

from __future__ import annotations

import itertools
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pandas as pd

from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import FillModel
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType
from nautilus_trader.model.enums import OmsType
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.wranglers import BarDataWrangler

from backtest_perp_trend import _parse_money
from backtest_perp_trend import load_1h_csv
from backtest_perp_trend import load_funding_csv
from backtest_perp_trend import make_perp_instrument
from backtest_perp_trend import resample_4h
from compare_strategies import compute_metrics
from strategies.perp_atr_trend import PerpATRTrend
from strategies.perp_atr_trend import PerpATRTrendConfig


@dataclass
class PortfolioBacktestResult:
    """Result for a single- or multi-coin perpetual portfolio run."""

    name: str
    exchange: str
    period: str
    coins: list[str]
    start_equity: float
    end_equity: float
    net_pnl: float
    total_fees: float
    net_funding: float
    trades: int
    win_rate_pct: float
    daily_equity: pd.Series
    coin_breakdown: dict[str, dict[str, float | int]]


def _load_coin_data(exchange: str, coin: str, period: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Load 1h OHLCV and historical funding rates for one coin/exchange/period."""
    ex = exchange.lower()
    coin_u = coin.upper()
    bin_sym = f"{coin_u}USDT"

    if ex == "binance":
        kline_path = Path(f"data/{bin_sym}-PERP-1h-{period}.csv")
        funding_path = Path(f"data/{bin_sym}-funding-{period}.csv")
        return load_1h_csv(kline_path), load_funding_csv(funding_path)

    if ex == "okx":
        kline_path = Path(f"data/OKX-{coin_u}-SWAP-1h-{period}.csv")
        df_1h = load_1h_csv(kline_path)
        if period == "2024":
            df_fund = load_funding_csv(Path(f"data/{bin_sym}-funding-2024.csv"))
        else:
            bin_f = load_funding_csv(Path(f"data/{bin_sym}-funding-{period}.csv"))
            okx_f = load_funding_csv(Path(f"data/OKX-{coin_u}-SWAP-funding.csv"))
            if not bin_f.empty and not okx_f.empty:
                cutoff = okx_f.index[0]
                df_fund = pd.concat([bin_f.loc[bin_f.index < cutoff], okx_f]).sort_index()
            elif not okx_f.empty:
                df_fund = okx_f
            else:
                df_fund = bin_f
        return df_1h, df_fund

    raise ValueError(f"Unsupported exchange: {exchange}")


def _reconstruct_multi_coin_equity(
    starting_usdt: float,
    coins: list[str],
    inst_to_coin: dict[str, str],
    coin_1h: dict[str, pd.DataFrame],
    coin_funding: dict[str, pd.DataFrame],
    fills_report: pd.DataFrame,
    *,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
    bar_equity: bool = False,
) -> tuple[pd.Series, float, float, dict[str, dict[str, float | int]]]:
    """Replay linear, unit-multiplier fills. Funding uses post-fill inventory on ties."""
    start = start or max(df.index[0] for df in coin_1h.values())
    end = end or min(df.index[-1] for df in coin_1h.values())
    if start >= end:
        raise ValueError("No overlapping market data")
    grid = pd.date_range(start.ceil("1D"), end.floor("1D"), freq="1D")
    grid = grid.union(pd.DatetimeIndex([start, end]))
    if bar_equity:
        for df in coin_1h.values():
            grid = grid.union(df.loc[start:end].index)
    equity = pd.Series(starting_usdt, index=grid, dtype=float)
    grouped = {coin: [] for coin in coins}
    if not fills_report.empty:
        # The engine report is indexed by randomized client order IDs. Within a
        # simulated bar the numeric suffix of T-<hash>-<sequence> orders fills.
        ordered = fills_report.sort_values("ts_event", kind="stable")
        if "trade_id" in ordered and ordered.ts_event.duplicated().any():
            seq = ordered.trade_id.astype(str).str.extract(r"^T-[0-9a-fA-F]+-([0-9]+)$", expand=False)
            if seq.notna().all():
                ordered = ordered.assign(fill_sequence=seq.astype("int64")).sort_values(
                    ["ts_event", "fill_sequence"], kind="stable"
                )
        for fill in ordered.itertuples():
            grouped[inst_to_coin[str(fill.instrument_id)]].append(fill)

    breakdown = {}
    for coin in coins:
        px = coin_1h[coin]["close"].sort_index()
        rates = coin_funding[coin].loc[start:end, "funding_rate"].astype(float)
        qty = cash = fees = cycle = 0.0
        trades = wins = 0
        inventory = {}
        for fill in grouped[coin]:
            ts = pd.Timestamp(fill.ts_event)
            if ts > end:
                break
            delta = float(fill.last_qty) * (1 if fill.order_side == "BUY" else -1)
            price = float(fill.last_px)
            fee = _parse_money(fill.commission) if fill.commission else 0.0
            fees += fee
            cash -= delta * price + fee
            after = qty + delta
            if abs(after) < 1e-12:
                after = 0.0
            if qty and qty * after <= 0:
                # Split a reversing fill between the old and new trade.
                cycle += qty * price - fee * abs(qty / delta)
                trades += 1
                wins += int(cycle > 0)
                cycle = -after * price - fee * abs(after / delta)
            else:
                cycle -= delta * price + fee
            qty = after
            inventory[ts] = (qty, cash)
        funding = 0.0
        if inventory:
            timeline = grid.union(rates.index)
            states = pd.DataFrame.from_dict(inventory, orient="index", columns=["qty", "cash"])
            states = states.reindex(timeline, method="ffill").fillna(0.0)
            marks = px.reindex(timeline, method="ffill")
            if marks[states.qty != 0].isna().any():
                raise ValueError(f"{coin} 缺少持仓估值价格")
            value = states.qty * marks.fillna(0)
            flows = -value * rates.reindex(timeline, fill_value=0.0)
            funding = float(flows.sum())
            equity += (states.cash + value + flows.cumsum()).loc[grid]
        net = cash + qty * float(px.asof(end)) + funding
        breakdown[coin] = dict(trades=trades, wins=wins, fees=fees, funding=funding,
                               realized_pnl=cash if not qty else cash - cycle, net_pnl=net)
    return (equity, sum(b["fees"] for b in breakdown.values()),
            sum(b["funding"] for b in breakdown.values()), breakdown)


def run_multi_coin_portfolio(
    name: str,
    coins: list[str],
    exchange: str,
    period: str,
    starting_usdt: float = 1_000.0,
    donchian_period: int = 20,
    er_period: int = 14,
    er_threshold: float = 0.28,
    regime_ema_period: int = 100,
    atr_period: int = 14,
    risk_per_trade: float | None = None,
    stop_atr_mult: float = 2.5,
    trail_atr_mult: float = 3.0,
    max_leverage: float | None = None,
) -> PortfolioBacktestResult:
    """Run PerpATRTrend across one or multiple coins on a shared margin venue."""
    if risk_per_trade is None:
        risk_per_trade = 0.010 if len(coins) > 1 else 0.015
    if max_leverage is None:
        max_leverage = 0.90 if len(coins) > 1 else 2.0

    venue = Venue(exchange.upper())
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("BACKTESTER-001"),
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

    for idx, coin in enumerate(coins, start=1):
        coin_u = coin.upper()
        df_1h, df_fund = _load_coin_data(exchange, coin_u, period)
        df_4h = resample_4h(df_1h)
        instrument = make_perp_instrument(exchange, coin_u)
        engine.add_instrument(instrument)

        bar_type = BarType.from_str(f"{instrument.id}-4-HOUR-LAST-EXTERNAL")
        bars = BarDataWrangler(bar_type=bar_type, instrument=instrument).process(df_4h)
        engine.add_data(bars)

        strategy = PerpATRTrend(
            PerpATRTrendConfig(
                instrument_id=instrument.id,
                bar_type=bar_type,
                donchian_period=donchian_period,
                er_period=er_period,
                er_threshold=er_threshold,
                regime_ema_period=regime_ema_period,
                atr_period=atr_period,
                risk_per_trade=risk_per_trade,
                stop_atr_mult=stop_atr_mult,
                trail_atr_mult=trail_atr_mult,
                max_leverage=max_leverage,
                order_id_tag=f"{idx:03d}",
            )
        )
        engine.add_strategy(strategy)

        coin_1h[coin_u] = df_1h
        coin_funding[coin_u] = df_fund
        inst_to_coin[str(instrument.id)] = coin_u

    engine.run()
    fills = engine.trader.generate_fills_report()
    engine.dispose()

    daily_equity, total_fees, net_funding, breakdown = _reconstruct_multi_coin_equity(
        starting_usdt=starting_usdt,
        coins=[c.upper() for c in coins],
        inst_to_coin=inst_to_coin,
        coin_1h=coin_1h,
        coin_funding=coin_funding,
        fills_report=fills,
    )

    total_trades = sum(int(v["trades"]) for v in breakdown.values())
    total_wins = sum(int(v["wins"]) for v in breakdown.values())
    win_rate_pct = (total_wins / total_trades * 100.0) if total_trades > 0 else 0.0
    end_equity = float(daily_equity.iloc[-1])

    return PortfolioBacktestResult(
        name=name,
        exchange=exchange,
        period=period,
        coins=[c.upper() for c in coins],
        start_equity=starting_usdt,
        end_equity=end_equity,
        net_pnl=end_equity - starting_usdt,
        total_fees=total_fees,
        net_funding=net_funding,
        trades=total_trades,
        win_rate_pct=win_rate_pct,
        daily_equity=daily_equity,
        coin_breakdown=breakdown,
    )


def _equal_weight_buy_and_hold(
    coins: list[str],
    period: str,
    starting_usdt: float = 1_000.0,
) -> tuple[pd.Series, float]:
    """Equal-weight 1x buy-and-hold benchmark across BTC/ETH/SOL perpetual closes (no funding)."""
    coin_1h = {c: load_1h_csv(Path(f"data/{c}USDT-PERP-1h-{period}.csv")) for c in coins}
    start_ts = max(df.index[0] for df in coin_1h.values())
    end_ts = min(df.index[-1] for df in coin_1h.values())

    fee_rate = 0.0010
    alloc = starting_usdt / len(coins)
    qtys = {
        c: (alloc * (1.0 - fee_rate)) / float(coin_1h[c]["close"].asof(start_ts))
        for c in coins
    }
    daily_grid = pd.date_range(
        start=start_ts.ceil("1D"),
        end=end_ts.floor("1D"),
        freq="1D",
        tz="UTC",
    )
    eval_points = sorted({start_ts, *daily_grid.tolist(), end_ts})
    vals = [starting_usdt] + [
        sum(qtys[c] * float(coin_1h[c]["close"].asof(ts)) for c in coins)
        for ts in eval_points[1:]
    ]
    return pd.Series(vals, index=pd.DatetimeIndex(eval_points, tz="UTC")), starting_usdt * fee_rate


def _print_comparison_suite(output_dir: Path) -> None:
    """Run Suite 1: Single-Coin vs BTC+ETH+SOL Portfolio across 2024 and 2026-YTD."""
    all_rows: list[dict] = []

    for period, label in [("2024", "2024"), ("2026", "2026-YTD")]:
        ew_eq, ew_fee = _equal_weight_buy_and_hold(["BTC", "ETH", "SOL"], period)
        runs = [
            run_multi_coin_portfolio("BTC Only (OKX)", ["BTC"], "okx", period),
            run_multi_coin_portfolio("ETH Only (OKX)", ["ETH"], "okx", period),
            run_multi_coin_portfolio("SOL Only (OKX)", ["SOL"], "okx", period),
            run_multi_coin_portfolio("Portfolio BTC+ETH+SOL (Binance)", ["BTC", "ETH", "SOL"], "binance", period),
            run_multi_coin_portfolio("Portfolio BTC+ETH+SOL (OKX)", ["BTC", "ETH", "SOL"], "okx", period),
        ]

        period_rows = [
            compute_metrics(label, "Benchmark: Equal-Weight Hold (1x)", ew_eq, 3, ew_fee, 0.0)
        ]
        curves_dict: dict[str, pd.Series] = {"equal_weight_hold": ew_eq}

        for r in runs:
            period_rows.append(
                compute_metrics(
                    label, r.name, r.daily_equity,
                    r.trades, r.total_fees, r.net_funding, r.win_rate_pct,
                )
            )
            key = r.name.lower().replace(" ", "_").replace("(", "").replace(")", "").replace("+", "_")
            curves_dict[key] = r.daily_equity

        df_p = pd.DataFrame(period_rows)
        cols = [
            "strategy", "days", "end_usdt", "net_pnl", "total_ret_pct",
            "max_dd_pct", "sharpe", "calmar", "trades", "win_rate_pct", "fees_usdt", "funding_usdt",
        ]
        print("\n" + "=" * 116)
        print(f"Suite 1 | {label} Single-Coin vs Multi-Coin Portfolio (1,000.00 USDT)")
        print("=" * 116)
        print(df_p[cols].to_string(index=False))

        print(f"\n--- Per-Coin Breakdown ({label}) ---")
        for r in runs[3:]:
            parts = []
            for c, st in r.coin_breakdown.items():
                parts.append(
                    f"{c}: {st['trades']} trades, wins={st['wins']}, "
                    f"net={st['net_pnl']:+.2f}U (fees={st['fees']:.2f}, fund={st['funding']:+.2f})"
                )
            print(f"{r.name} -> " + " | ".join(parts))

        pd.DataFrame(curves_dict).to_csv(output_dir / f"portfolio_equity_{period}.csv")
        all_rows.extend(period_rows)

    pd.DataFrame(all_rows).to_csv(output_dir / "portfolio_comparison.csv", index=False)


def _run_sensitivity_grid(output_dir: Path) -> None:
    """Run Suite 2: 27-combination 3D parameter sensitivity grid on OKX 3-coin portfolio."""
    donchians = [15, 20, 25]
    ers = [0.22, 0.28, 0.34]
    trails = [2.5, 3.0, 3.5]

    grid_rows: list[dict] = []
    for dc, er_th, tr in itertools.product(donchians, ers, trails):
        r24 = run_multi_coin_portfolio(
            name=f"DC={dc},ER={er_th},TR={tr}",
            coins=["BTC", "ETH", "SOL"],
            exchange="okx",
            period="2024",
            donchian_period=dc,
            er_threshold=er_th,
            trail_atr_mult=tr,
        )
        r26 = run_multi_coin_portfolio(
            name=f"DC={dc},ER={er_th},TR={tr}",
            coins=["BTC", "ETH", "SOL"],
            exchange="okx",
            period="2026",
            donchian_period=dc,
            er_threshold=er_th,
            trail_atr_mult=tr,
        )
        m24 = compute_metrics("2024", r24.name, r24.daily_equity, r24.trades, r24.total_fees, r24.net_funding, r24.win_rate_pct)
        m26 = compute_metrics("2026-YTD", r26.name, r26.daily_equity, r26.trades, r26.total_fees, r26.net_funding, r26.win_rate_pct)

        compounded = 1000.0 * (1.0 + m24["total_ret_pct"] / 100.0) * (1.0 + m26["total_ret_pct"] / 100.0)
        worst_dd = min(m24["max_dd_pct"], m26["max_dd_pct"])
        grid_rows.append(
            {
                "donchian": dc,
                "er_threshold": er_th,
                "trail_atr_mult": tr,
                "ret_2024_pct": m24["total_ret_pct"],
                "dd_2024_pct": m24["max_dd_pct"],
                "sharpe_2024": m24["sharpe"],
                "trades_2024": m24["trades"],
                "ret_2026_pct": m26["total_ret_pct"],
                "dd_2026_pct": m26["max_dd_pct"],
                "sharpe_2026": m26["sharpe"],
                "trades_2026": m26["trades"],
                "compounded_usdt": round(compounded, 2),
                "worst_dd_pct": round(worst_dd, 2),
                "both_profitable": bool(m24["total_ret_pct"] > 0 and m26["total_ret_pct"] > 0),
            }
        )

    df_grid = pd.DataFrame(grid_rows).sort_values("compounded_usdt", ascending=False).reset_index(drop=True)
    df_grid.to_csv(output_dir / "parameter_sensitivity_grid.csv", index=False)

    n = len(df_grid)
    prof_24 = int((df_grid["ret_2024_pct"] > 0).sum())
    prof_26 = int((df_grid["ret_2026_pct"] > 0).sum())
    prof_both = int(df_grid["both_profitable"].sum())

    print("\n" + "=" * 116)
    print("Suite 2 | 27-Point Parameter Sensitivity Grid (Portfolio BTC+ETH+SOL, OKX Spec, 1,000 USDT)")
    print("=" * 116)
    print(df_grid.to_string(index=False))
    print("\n--- Sensitivity Summary ---")
    print(
        f"Profitable Sets: 2024 = {prof_24}/{n} ({prof_24/n*100:.1f}%), "
        f"2026-YTD = {prof_26}/{n} ({prof_26/n*100:.1f}%), "
        f"Both = {prof_both}/{n} ({prof_both/n*100:.1f}%)"
    )
    print(
        f"2024 Return %  : median={df_grid['ret_2024_pct'].median():+.2f}%, "
        f"mean={df_grid['ret_2024_pct'].mean():+.2f}%, "
        f"min={df_grid['ret_2024_pct'].min():+.2f}%, max={df_grid['ret_2024_pct'].max():+.2f}%"
    )
    print(
        f"2026 Return %  : median={df_grid['ret_2026_pct'].median():+.2f}%, "
        f"mean={df_grid['ret_2026_pct'].mean():+.2f}%, "
        f"min={df_grid['ret_2026_pct'].min():+.2f}%, max={df_grid['ret_2026_pct'].max():+.2f}%"
    )
    print(
        f"Compounded USDT: median={df_grid['compounded_usdt'].median():.2f}, "
        f"mean={df_grid['compounded_usdt'].mean():.2f}, "
        f"min={df_grid['compounded_usdt'].min():.2f}, max={df_grid['compounded_usdt'].max():.2f} | "
        f"Worst DD across all 27 sets = {df_grid['worst_dd_pct'].min():.2f}%"
    )


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)

    _print_comparison_suite(output_dir)
    _run_sensitivity_grid(output_dir)
    print(f"\nSaved portfolio & sensitivity reports to {output_dir.resolve()}")


if __name__ == "__main__":
    main()
