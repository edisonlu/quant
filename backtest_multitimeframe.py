"""Multi-timeframe Core-Satellite portfolio backtest for Strategy A (PerpATRTrend).

Tests 4H Core + 1H Satellite (and 1D Slow Core) across BTC+ETH+SOL on OKX
for both 2024 (bull) and 2026-YTD (bear) with exact 8h funding rates and
monthly rebalancing, plus daily return correlation and risk-matched baselines.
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
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType
from nautilus_trader.model.enums import OmsType
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.wranglers import BarDataWrangler

from backtest_perp_trend import make_perp_instrument
from backtest_perp_trend import resample_4h
from backtest_portfolio_trend import PortfolioBacktestResult
from backtest_portfolio_trend import _load_coin_data
from backtest_portfolio_trend import _reconstruct_multi_coin_equity
from strategies.perp_atr_trend import PerpATRTrend
from strategies.perp_atr_trend import PerpATRTrendConfig


def _equity_metrics(eq: pd.Series) -> dict[str, float]:
    """Compute total return %, max drawdown %, and annualized daily Sharpe ratio."""
    ret_pct = (float(eq.iloc[-1]) / float(eq.iloc[0]) - 1.0) * 100.0
    running_max = eq.cummax()
    dd_pct = float(((eq - running_max) / running_max).min() * 100.0)
    daily_rets = eq.pct_change().dropna()
    if len(daily_rets) > 1 and float(daily_rets.std()) > 0:
        sharpe = float(daily_rets.mean() / daily_rets.std() * np.sqrt(365.0))
    else:
        sharpe = 0.0
    return {"return_pct": ret_pct, "max_dd_pct": dd_pct, "sharpe": sharpe}


def resample_timeframe(df_1h: pd.DataFrame, tf: str) -> pd.DataFrame:
    """Resample 1H bar-close-indexed DataFrame to 1H / 4H / 1D."""
    freq_map = {"1H": "1h", "4H": "4h", "1D": "1D"}
    tf_u = tf.upper()
    if tf_u not in freq_map:
        raise ValueError(f"Unsupported timeframe: {tf}")
    return (
        df_1h.resample(freq_map[tf_u], label="right", closed="right")
        .agg(
            {
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "volume": "sum",
            }
        )
        .dropna()
    )


def bar_type_spec(tf: str) -> str:
    """Map timeframe string to NautilusTrader BarType aggregation spec."""
    mapping = {
        "1H": "1-HOUR-LAST-EXTERNAL",
        "4H": "4-HOUR-LAST-EXTERNAL",
        "1D": "1-DAY-LAST-EXTERNAL",
    }
    return mapping[tf.upper()]


def run_tf_portfolio(
    name: str,
    tf: str,
    coins: list[str],
    exchange: str,
    period: str,
    starting_usdt: float = 1_000.0,
    donchian_period: int = 25,
    er_period: int = 14,
    er_threshold: float = 0.28,
    regime_ema_period: int = 100,
    atr_period: int = 14,
    risk_per_trade: float = 0.006,
    stop_atr_mult: float = 2.5,
    trail_atr_mult: float = 3.0,
    max_leverage: float = 0.8,
) -> PortfolioBacktestResult:
    """Run PerpATRTrend on a given timeframe across multiple coins."""
    venue = Venue(exchange.upper())
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("MTF-BT-001"),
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
    spec = bar_type_spec(tf)

    for idx, coin in enumerate(coins, start=1):
        coin_u = coin.upper()
        df_1h, df_fund = _load_coin_data(exchange, coin_u, period)
        df_tf = resample_timeframe(df_1h, tf)
        instrument = make_perp_instrument(exchange, coin_u)
        engine.add_instrument(instrument)

        bar_type = BarType.from_str(f"{instrument.id}-{spec}")
        bars = BarDataWrangler(bar_type=bar_type, instrument=instrument).process(df_tf)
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
    pos_report = engine.trader.generate_positions_report()
    engine.dispose()

    daily_eq, total_fees, total_funding, breakdown = _reconstruct_multi_coin_equity(
        starting_usdt=starting_usdt,
        coins=[c.upper() for c in coins],
        inst_to_coin=inst_to_coin,
        coin_1h=coin_1h,
        coin_funding=coin_funding,
        positions_report=pos_report,
    )

    closed_trades = sum(int(v["trades"]) for v in breakdown.values())
    wins = sum(int(v["wins"]) for v in breakdown.values())
    win_rate = (wins / closed_trades * 100.0) if closed_trades else 0.0
    end_eq = float(daily_eq.iloc[-1])

    return PortfolioBacktestResult(
        name=name,
        exchange=exchange.upper(),
        period=period,
        coins=[c.upper() for c in coins],
        start_equity=starting_usdt,
        end_equity=end_eq,
        net_pnl=end_eq - starting_usdt,
        total_fees=total_fees,
        net_funding=total_funding,
        trades=closed_trades,
        win_rate_pct=win_rate,
        daily_equity=daily_eq,
        coin_breakdown=breakdown,
    )


def combine_monthly_rebalanced(
    eq_core: pd.Series,
    eq_sat: pd.Series,
    w_core: float,
    starting_usdt: float = 1_000.0,
) -> pd.Series:
    """Combine two daily equity curves with exact monthly rebalancing back to (w_core, 1-w_core)."""
    idx = eq_core.index.intersection(eq_sat.index).sort_values()
    r_core = eq_core.reindex(idx).pct_change().fillna(0.0)
    r_sat = eq_sat.reindex(idx).pct_change().fillna(0.0)

    w_sat = 1.0 - w_core
    cap_core = starting_usdt * w_core
    cap_sat = starting_usdt * w_sat
    vals: list[float] = []
    prev_month: tuple[int, int] | None = None

    for ts in idx:
        ym = (ts.year, ts.month)
        if prev_month is not None and ym != prev_month:
            total = cap_core + cap_sat
            cap_core = total * w_core
            cap_sat = total * w_sat
        cap_core *= 1.0 + float(r_core.loc[ts])
        cap_sat *= 1.0 + float(r_sat.loc[ts])
        vals.append(cap_core + cap_sat)
        prev_month = ym

    return pd.Series(vals, index=idx)


def main() -> None:
    coins = ["BTC", "ETH", "SOL"]
    exchange = "okx"
    periods = ["2024", "2026"]

    # Single-timeframe sleeves to test
    sleeves = [
        # (key, label, tf, kwargs)
        (
            "4H_std",
            "4H Core (risk=0.6%, lev=0.8x)",
            "4H",
            dict(donchian_period=25, er_threshold=0.28, regime_ema_period=100, risk_per_trade=0.006, max_leverage=0.8),
        ),
        (
            "4H_low",
            "4H Core LowRisk (risk=0.4%, lev=0.55x)",
            "4H",
            dict(donchian_period=25, er_threshold=0.28, regime_ema_period=100, risk_per_trade=0.004, max_leverage=0.55),
        ),
        (
            "1H_std",
            "1H Sat (dc=25, er=0.28, ema=100, risk=0.6%)",
            "1H",
            dict(donchian_period=25, er_threshold=0.28, regime_ema_period=100, risk_per_trade=0.006, max_leverage=0.8),
        ),
        (
            "1H_wide",
            "1H Sat Wide (dc=40, er=0.30, ema=200, trail=3.5, risk=0.6%)",
            "1H",
            dict(donchian_period=40, er_threshold=0.30, regime_ema_period=200, trail_atr_mult=3.5, risk_per_trade=0.006, max_leverage=0.8),
        ),
        (
            "1D_slow",
            "1D Slow (dc=15, er=0.25, ema=50, trail=2.5, risk=0.8%)",
            "1D",
            dict(donchian_period=15, er_threshold=0.25, regime_ema_period=50, trail_atr_mult=2.5, risk_per_trade=0.008, max_leverage=0.9),
        ),
    ]

    results: dict[tuple[str, str], PortfolioBacktestResult] = {}
    for period in periods:
        for key, label, tf, kw in sleeves:
            res = run_tf_portfolio(
                name=label,
                tf=tf,
                coins=coins,
                exchange=exchange,
                period=period,
                **kw,
            )
            results[(period, key)] = res

    # Print daily return correlations
    print("\n=== Daily Return Correlations (BTC+ETH+SOL, OKX) ===")
    for period in periods:
        df_ret = pd.DataFrame(
            {
                key: results[(period, key)].daily_equity.pct_change().dropna()
                for key in ["4H_std", "1H_std", "1H_wide", "1D_slow"]
            }
        )
        print(f"\n[{period}]")
        print(df_ret.corr().round(3).to_string())

    # Assemble single sleeves + Core-Satellite blends
    combos = [
        ("4H_std", None, 1.0, "Single: 4H Core (0.6% risk) [Current Demo]"),
        ("4H_low", None, 1.0, "Single: 4H LowRisk (0.4% risk) [Baseline]"),
        ("1H_std", None, 1.0, "Single: 1H Standard (dc=25, ema=100)"),
        ("1H_wide", None, 1.0, "Single: 1H Wide (dc=40, ema=200)"),
        ("1D_slow", None, 1.0, "Single: 1D Slow (dc=15, ema=50)"),
        ("4H_std", "1H_std", 0.80, "Blend 80/20: 4H Core + 1H Std"),
        ("4H_std", "1H_std", 0.70, "Blend 70/30: 4H Core + 1H Std"),
        ("4H_std", "1H_wide", 0.80, "Blend 80/20: 4H Core + 1H Wide"),
        ("4H_std", "1H_wide", 0.70, "Blend 70/30: 4H Core + 1H Wide"),
        ("4H_low", "1H_wide", 0.75, "Blend 75/25: 4H LowRisk + 1H Wide"),
        ("4H_std", "1D_slow", 0.70, "Blend 70/30: 4H Core + 1D Slow"),
        ("4H_low", "1D_slow", 0.70, "Blend 70/30: 4H LowRisk + 1D Slow"),
    ]

    rows = []
    for core_k, sat_k, w_core, label in combos:
        row: dict[str, object] = {"portfolio": label}
        comp = 1_000.0
        max_dd_worst = 0.0
        for period in periods:
            if sat_k is None:
                res = results[(period, core_k)]
                eq = res.daily_equity
                trades = res.trades
                wr = res.win_rate_pct
            else:
                eq = combine_monthly_rebalanced(
                    results[(period, core_k)].daily_equity,
                    results[(period, sat_k)].daily_equity,
                    w_core=w_core,
                )
                trades = results[(period, core_k)].trades + results[(period, sat_k)].trades
                wr = np.nan
            m = _equity_metrics(eq)
            ret = m["return_pct"]
            dd = m["max_dd_pct"]
            sharpe = m["sharpe"]
            comp *= 1.0 + ret / 100.0
            max_dd_worst = min(max_dd_worst, dd)
            row[f"ret_{period}_pct"] = round(ret, 2)
            row[f"dd_{period}_pct"] = round(dd, 2)
            row[f"sharpe_{period}"] = round(sharpe, 2)
            row[f"trades_{period}"] = trades
            if not np.isnan(wr):
                row[f"wr_{period}_pct"] = round(wr, 1)
        row["comp_usdt"] = round(comp, 2)
        row["comp_ret_pct"] = round((comp / 1_000.0 - 1.0) * 100.0, 2)
        row["worst_dd_pct"] = round(max_dd_worst, 2)
        rows.append(row)

    out_df = pd.DataFrame(rows)
    out_path = Path("output/multitimeframe_summary.csv")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_df.to_csv(out_path, index=False)

    print("\n=== Multi-Timeframe Core-Satellite Comparison (OKX BTC+ETH+SOL, 1,000 USDT) ===")
    cols = [
        "portfolio",
        "ret_2024_pct",
        "dd_2024_pct",
        "sharpe_2024",
        "ret_2026_pct",
        "dd_2026_pct",
        "sharpe_2026",
        "comp_ret_pct",
        "worst_dd_pct",
    ]
    print(out_df[cols].to_string(index=False))
    print(f"\nSaved summary to {out_path}")


if __name__ == "__main__":
    main()
