"""Minimal NautilusTrader backtest for a long-only EMA crossover on Binance BTCUSDT 1h."""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal
from pathlib import Path

import pandas as pd

from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType
from nautilus_trader.model.enums import OmsType
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.wranglers import BarDataWrangler
from nautilus_trader.test_kit.providers import TestInstrumentProvider

from strategies.ema_cross_long import EMACrossLong
from strategies.ema_cross_long import EMACrossLongConfig


def parse_pnl_usdt(series: pd.Series) -> pd.Series:
    """Parse Nautilus Money strings like '12.34 USDT' into floats."""
    return (
        series.astype(str)
        .str.replace(" USDT", "", regex=False)
        .str.replace(",", "", regex=False)
        .astype(float)
    )


def load_bars_df(csv_path: Path) -> pd.DataFrame:
    """Load OHLCV CSV into a UTC-indexed DataFrame sorted by timestamp."""
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    return df[["open", "high", "low", "close", "volume"]]


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Backtest long-only EMA crossover on BTCUSDT 1h")
    parser.add_argument("--fast", type=int, default=10, help="Fast EMA period (default: 10)")
    parser.add_argument("--slow", type=int, default=30, help="Slow EMA period (default: 30)")
    parser.add_argument("--size", type=str, default="0.01", help="Trade size in BTC (default: 0.01)")
    parser.add_argument("--data", type=str, default="data/BTCUSDT-1h.csv", help="Path to OHLCV CSV")
    args = parser.parse_args()

    csv_path = Path(args.data)
    if not csv_path.exists():
        raise FileNotFoundError(
            f"Data file not found: {csv_path}. Run `python scripts/download_binance_klines.py` first."
        )

    df = load_bars_df(csv_path)
    starting_usdt = 10_000.0

    config = BacktestEngineConfig(
        trader_id=TraderId("BACKTESTER-001"),
        # Use ERROR to suppress repetitive bar-only RiskEngine "no prices" warnings.
        logging=LoggingConfig(log_level="ERROR"),
    )
    engine = BacktestEngine(config=config)

    binance = Venue("BINANCE")
    engine.add_venue(
        venue=binance,
        oms_type=OmsType.NETTING,
        account_type=AccountType.CASH,
        base_currency=None,  # Multi-currency spot cash account (USDT + BTC)
        starting_balances=[Money(starting_usdt, USDT)],
    )

    instrument = TestInstrumentProvider.btcusdt_binance()
    engine.add_instrument(instrument)

    bar_type = BarType.from_str(f"{instrument.id}-1-HOUR-LAST-EXTERNAL")
    wrangler = BarDataWrangler(bar_type=bar_type, instrument=instrument)
    bars = wrangler.process(df)
    engine.add_data(bars)

    strategy_config = EMACrossLongConfig(
        instrument_id=instrument.id,
        bar_type=bar_type,
        fast=args.fast,
        slow=args.slow,
        trade_size=Decimal(args.size),
    )
    strategy = EMACrossLong(config=strategy_config)
    engine.add_strategy(strategy)

    engine.run()

    fills_report = engine.trader.generate_order_fills_report()
    positions_report = engine.trader.generate_positions_report()
    account_report = engine.trader.generate_account_report(binance)

    output_dir = Path("output")
    output_dir.mkdir(parents=True, exist_ok=True)
    fills_report.to_csv(output_dir / "order_fills.csv")
    positions_report.to_csv(output_dir / "positions.csv")
    account_report.to_csv(output_dir / "account.csv")

    account = engine.portfolio.account(binance)
    final_usdt_money = account.balance_total(USDT) if account is not None else None
    final_usdt = float(final_usdt_money.as_decimal()) if final_usdt_money is not None else starting_usdt
    total_pnl = final_usdt - starting_usdt
    strategy_return_pct = (total_pnl / starting_usdt) * 100.0

    # In NETTING mode, closed trade cycles are recorded as snapshots (plus any closed position).
    if not positions_report.empty:
        closed_mask = positions_report["ts_closed"].notna()
        closed_positions = positions_report[closed_mask]
        pnls = parse_pnl_usdt(closed_positions["realized_pnl"])
        num_positions = len(closed_positions)
        wins = int((pnls > 0).sum())
        win_rate_pct = (wins / num_positions * 100.0) if num_positions > 0 else 0.0
    else:
        num_positions = 0
        wins = 0
        win_rate_pct = 0.0

    num_fills = len(fills_report)

    first_close = float(df["close"].iloc[0])
    last_close = float(df["close"].iloc[-1])
    buy_hold_pct = ((last_close / first_close) - 1.0) * 100.0
    # Also compute buy-and-hold PnL for the same fixed BTC trade_size for an apples-to-apples notional comparison.
    fixed_size = float(args.size)
    buy_hold_fixed_pnl = (last_close - first_close) * fixed_size

    print("=" * 60)
    print(f"NautilusTrader Backtest Summary | BTCUSDT 1h | EMA({args.fast}, {args.slow}) | size={args.size} BTC")
    print(f"Period          : {df.index[0]} -> {df.index[-1]} ({len(df)} bars)")
    print(f"Starting Balance: {starting_usdt:,.2f} USDT")
    print(f"Final Balance   : {final_usdt:,.2f} USDT")
    print(f"Total PnL       : {total_pnl:+,.2f} USDT ({strategy_return_pct:+.2f}% on 10,000 USDT)")
    print(f"Order Fills     : {num_fills}")
    print(f"Closed Trades   : {num_positions} (Wins: {wins}, Win Rate: {win_rate_pct:.2f}%)")
    print(f"Buy & Hold BTC  : {first_close:,.2f} -> {last_close:,.2f} ({buy_hold_pct:+.2f}%)")
    print(f"Buy & Hold ({args.size} BTC notional): {buy_hold_fixed_pnl:+,.2f} USDT")
    print(f"Reports saved to: {output_dir.resolve()}")
    print("=" * 60)

    engine.dispose()


if __name__ == "__main__":
    main()
