"""Perpetual futures backtest runner with VIP0 fees, slippage, and 8h funding cashflows."""

from __future__ import annotations

import argparse
import ast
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
from nautilus_trader.model.instruments import CryptoPerpetual
from nautilus_trader.model.objects import Money
from nautilus_trader.persistence.wranglers import BarDataWrangler
from nautilus_trader.test_kit.providers import TestInstrumentProvider

from strategies.perp_atr_trend import PerpATRTrend
from strategies.perp_atr_trend import PerpATRTrendConfig
from strategies.perp_atr_trend import PerpEMACross
from strategies.perp_atr_trend import PerpEMACrossConfig


@dataclass
class PerpBacktestResult:
    """Structured output for one perpetual backtest run."""

    name: str
    exchange: str
    start_equity: float
    end_equity: float
    net_pnl: float
    total_fees: float
    net_funding: float
    trades: int
    win_rate_pct: float
    daily_equity: pd.Series
    positions_report: pd.DataFrame


_PERP_SPECS: dict[tuple[str, str], dict] = {
    ("binance", "BTC"): {
        "id": "BTCUSDT-PERP.BINANCE",
        "raw_symbol": "BTCUSDT",
        "base_currency": "BTC",
        "price_precision": 1,
        "price_increment": "0.1",
        "min_price": "1.0",
        "max_price": "1000000.0",
        "size_precision": 3,
        "size_increment": "0.001",
        "min_quantity": "0.001",
        "max_quantity": "1000.000",
        "min_notional": "100.00000000 USDT",
    },
    ("binance", "ETH"): {
        "id": "ETHUSDT-PERP.BINANCE",
        "raw_symbol": "ETHUSDT",
        "base_currency": "ETH",
        "price_precision": 2,
        "price_increment": "0.01",
        "min_price": "0.10",
        "max_price": "100000.00",
        "size_precision": 3,
        "size_increment": "0.001",
        "min_quantity": "0.001",
        "max_quantity": "10000.000",
        "min_notional": "20.00000000 USDT",
    },
    ("binance", "SOL"): {
        "id": "SOLUSDT-PERP.BINANCE",
        "raw_symbol": "SOLUSDT",
        "base_currency": "SOL",
        "price_precision": 2,
        "price_increment": "0.01",
        "min_price": "0.01",
        "max_price": "100000.00",
        "size_precision": 2,
        "size_increment": "0.01",
        "min_quantity": "0.01",
        "max_quantity": "100000.00",
        "min_notional": "5.00000000 USDT",
    },
    ("okx", "BTC"): {
        "id": "BTC-USDT-SWAP.OKX",
        "raw_symbol": "BTC-USDT-SWAP",
        "base_currency": "BTC",
        "price_precision": 1,
        "price_increment": "0.1",
        "min_price": "1.0",
        "max_price": "1000000.0",
        "size_precision": 4,
        "size_increment": "0.0001",
        "min_quantity": "0.0001",
        "max_quantity": "1000.0000",
        "min_notional": "5.00000000 USDT",
    },
    ("okx", "ETH"): {
        "id": "ETH-USDT-SWAP.OKX",
        "raw_symbol": "ETH-USDT-SWAP",
        "base_currency": "ETH",
        "price_precision": 2,
        "price_increment": "0.01",
        "min_price": "0.10",
        "max_price": "100000.00",
        "size_precision": 3,
        "size_increment": "0.001",
        "min_quantity": "0.001",
        "max_quantity": "10000.000",
        "min_notional": "5.00000000 USDT",
    },
    ("okx", "SOL"): {
        "id": "SOL-USDT-SWAP.OKX",
        "raw_symbol": "SOL-USDT-SWAP",
        "base_currency": "SOL",
        "price_precision": 2,
        "price_increment": "0.01",
        "min_price": "0.01",
        "max_price": "100000.00",
        "size_precision": 2,
        "size_increment": "0.01",
        "min_quantity": "0.01",
        "max_quantity": "100000.00",
        "min_notional": "5.00000000 USDT",
    },
}


def make_perp_instrument(
    exchange: str,
    coin: str = "BTC",
    sample_price: float | None = None,
) -> CryptoPerpetual:
    """Create Binance or OKX USDT-M perpetual instrument with VIP0 fees."""
    ex = exchange.lower()
    coin_u = coin.upper()
    key = (ex, coin_u)

    base = CryptoPerpetual.to_dict(TestInstrumentProvider.btcusdt_perp_binance())
    base["maker_fee"] = "0.000200"
    base["taker_fee"] = "0.000500"
    if key in _PERP_SPECS:
        base.update(_PERP_SPECS[key])
        return CryptoPerpetual.from_dict(base)

    if ex not in ("okx", "binance"):
        raise ValueError(f"Unsupported exchange/coin: {key}")

    px = float(sample_price) if (sample_price is not None and sample_price > 0) else 1.0
    if px >= 1000:
        pp = 1
    elif px >= 10:
        pp = 2
    elif px >= 1:
        pp = 4
    elif px >= 0.01:
        pp = 5
    elif px >= 0.0001:
        pp = 7
    else:
        pp = 8
    inc = f"0.{'0' * (pp - 1)}1"
    inst_id = f"{coin_u}-USDT-SWAP.OKX" if ex == "okx" else f"{coin_u}USDT-PERP.BINANCE"
    raw_sym = f"{coin_u}-USDT-SWAP" if ex == "okx" else f"{coin_u}USDT"
    base.update(
        {
            "id": inst_id,
            "raw_symbol": raw_sym,
            "base_currency": coin_u,
            "price_precision": pp,
            "price_increment": inc,
            "min_price": inc,
            "max_price": f"{10_000_000:.{pp}f}",
            "size_precision": 4,
            "size_increment": "0.0001",
            "min_quantity": "0.0001",
            "max_quantity": "10000000000.0000",
            "min_notional": "1.00000000 USDT",
        }
    )
    return CryptoPerpetual.from_dict(base)


def load_1h_csv(csv_path: Path) -> pd.DataFrame:
    """Load 1h OHLCV CSV into UTC-indexed DataFrame."""
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    return df[["open", "high", "low", "close", "volume"]]


def load_funding_csv(csv_path: Path | None) -> pd.DataFrame:
    """Load funding CSV into UTC-indexed DataFrame with funding_rate column."""
    if csv_path is None or not csv_path.exists():
        return pd.DataFrame(columns=["funding_rate"]).set_index(
            pd.DatetimeIndex([], tz="UTC", name="timestamp")
        )
    df = pd.read_csv(csv_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.set_index("timestamp").sort_index()
    return df[["funding_rate"]]


def resample_4h(df_1h: pd.DataFrame) -> pd.DataFrame:
    """Resample 1h close-stamped bars into 4h close-stamped bars."""
    return (
        df_1h.resample("4h", label="right", closed="right")
        .agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
        .dropna()
    )


def _parse_money(val: object) -> float:
    return float(str(val).replace(" USDT", "").replace(",", "").strip())


def _parse_commissions(val: object) -> float:
    if pd.isna(val):
        return 0.0
    text = str(val).strip()
    if text.startswith("["):
        items = ast.literal_eval(text)
        return sum(_parse_money(item) for item in items)
    return _parse_money(text)


def _reconstruct_daily_equity(
    starting_usdt: float,
    df_1h: pd.DataFrame,
    df_funding: pd.DataFrame,
    positions_report: pd.DataFrame,
) -> tuple[pd.Series, float, float]:
    """Reconstruct daily UTC mark-to-market equity including 8h funding cashflows."""
    px_series = df_1h["close"]
    start_ts = df_1h.index[0]
    end_ts = df_1h.index[-1]

    trades: list[dict] = []
    if not positions_report.empty:
        for _, row in positions_report.iterrows():
            ts_open = pd.Timestamp(row["ts_opened"])
            if ts_open.tzinfo is None:
                ts_open = ts_open.tz_localize("UTC")
            ts_close_raw = row["ts_closed"]
            if pd.isna(ts_close_raw):
                ts_close = end_ts
                is_closed = False
            else:
                ts_close = pd.Timestamp(ts_close_raw)
                if ts_close.tzinfo is None:
                    ts_close = ts_close.tz_localize("UTC")
                is_closed = True

            side_sign = 1.0 if str(row["entry"]).upper() == "BUY" else -1.0
            qty = float(row["peak_qty"])
            avg_open = float(row["avg_px_open"])
            comm = _parse_commissions(row["commissions"])
            realized = _parse_money(row["realized_pnl"])
            trades.append(
                {
                    "ts_open": ts_open,
                    "ts_close": ts_close,
                    "is_closed": is_closed,
                    "side_sign": side_sign,
                    "qty": qty,
                    "avg_open": avg_open,
                    "comm": comm,
                    "realized": realized,
                }
            )

    funding_events: list[tuple[pd.Timestamp, float]] = []
    if not df_funding.empty and trades:
        f_sub = df_funding[(df_funding.index >= start_ts) & (df_funding.index <= end_ts)]
        for ts_f, f_row in f_sub.iterrows():
            rate = float(f_row["funding_rate"])
            px_at_f = float(px_series.asof(ts_f))
            if pd.isna(px_at_f):
                continue
            for tr in trades:
                if tr["ts_open"] <= ts_f < tr["ts_close"]:
                    cf = -tr["side_sign"] * tr["qty"] * px_at_f * rate
                    funding_events.append((ts_f, cf))

    total_funding = sum(cf for _, cf in funding_events)
    total_fees = sum(tr["comm"] for tr in trades)

    # Sample daily at 00:00 UTC plus exact start/end timestamps.
    daily_grid = pd.date_range(
        start=start_ts.ceil("1D"),
        end=end_ts.floor("1D"),
        freq="1D",
        tz="UTC",
    )
    eval_points = sorted({start_ts, *daily_grid.tolist(), end_ts})

    equity_vals: list[float] = []
    for ts in eval_points:
        px = float(px_series.asof(ts))
        cum_realized = sum(
            tr["realized"] for tr in trades if tr["is_closed"] and tr["ts_close"] <= ts
        )
        open_mtm = sum(
            tr["side_sign"] * tr["qty"] * (px - tr["avg_open"]) - 0.5 * tr["comm"]
            for tr in trades
            if tr["ts_open"] <= ts and not (tr["is_closed"] and tr["ts_close"] <= ts)
        )
        cum_fund = sum(cf for t_f, cf in funding_events if t_f <= ts)
        equity_vals.append(starting_usdt + cum_realized + open_mtm + cum_fund)

    daily_equity = pd.Series(equity_vals, index=pd.DatetimeIndex(eval_points, tz="UTC"))
    return daily_equity, total_fees, total_funding


def run_perp_backtest(
    name: str,
    exchange: str,
    klines_1h_path: Path,
    funding_path: Path | None,
    strategy_kind: str = "atr_trend",
    starting_usdt: float = 1_000.0,
) -> PerpBacktestResult:
    """Run NautilusTrader perpetual backtest and return metrics + daily equity."""
    df_1h = load_1h_csv(klines_1h_path)
    df_4h = resample_4h(df_1h)
    df_funding = load_funding_csv(funding_path)

    instrument = make_perp_instrument(exchange)
    venue = instrument.id.venue

    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("BACKTESTER-001"),
            # Use ERROR to suppress repetitive bar-only RiskEngine "no prices" warnings.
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
    engine.add_instrument(instrument)

    bar_type = BarType.from_str(f"{instrument.id}-4-HOUR-LAST-EXTERNAL")
    bars = BarDataWrangler(bar_type=bar_type, instrument=instrument).process(df_4h)
    engine.add_data(bars)

    if strategy_kind == "atr_trend":
        strategy = PerpATRTrend(
            PerpATRTrendConfig(instrument_id=instrument.id, bar_type=bar_type)
        )
    elif strategy_kind == "ema_cross":
        strategy = PerpEMACross(
            PerpEMACrossConfig(instrument_id=instrument.id, bar_type=bar_type)
        )
    else:
        raise ValueError(f"Unknown strategy_kind: {strategy_kind}")

    engine.add_strategy(strategy)
    engine.run()

    positions_report = engine.trader.generate_positions_report()
    engine.dispose()

    daily_equity, total_fees, net_funding = _reconstruct_daily_equity(
        starting_usdt=starting_usdt,
        df_1h=df_1h,
        df_funding=df_funding,
        positions_report=positions_report,
    )

    if not positions_report.empty:
        closed = positions_report[positions_report["ts_closed"].notna()]
        trades = len(closed)
        pnls = closed["realized_pnl"].map(_parse_money)
        wins = int((pnls > 0).sum())
        win_rate_pct = (wins / trades * 100.0) if trades > 0 else 0.0
    else:
        trades = 0
        win_rate_pct = 0.0

    end_equity = float(daily_equity.iloc[-1])
    net_pnl = end_equity - starting_usdt

    return PerpBacktestResult(
        name=name,
        exchange=exchange,
        start_equity=starting_usdt,
        end_equity=end_equity,
        net_pnl=net_pnl,
        total_fees=total_fees,
        net_funding=net_funding,
        trades=trades,
        win_rate_pct=win_rate_pct,
        daily_equity=daily_equity,
        positions_report=positions_report,
    )


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Backtest perpetual futures ATR trend strategy")
    parser.add_argument("--exchange", choices=["binance", "okx"], default="okx")
    parser.add_argument("--strategy", choices=["atr_trend", "ema_cross"], default="atr_trend")
    parser.add_argument("--data", type=str, default="data/OKX-BTC-SWAP-1h-2024.csv")
    parser.add_argument("--funding", type=str, default="data/BTCUSDT-funding-2024.csv")
    parser.add_argument("--capital", type=float, default=1000.0)
    args = parser.parse_args()

    res = run_perp_backtest(
        name=f"{args.strategy} ({args.exchange})",
        exchange=args.exchange,
        klines_1h_path=Path(args.data),
        funding_path=Path(args.funding) if args.funding else None,
        strategy_kind=args.strategy,
        starting_usdt=args.capital,
    )
    ret_pct = (res.net_pnl / res.start_equity) * 100.0
    max_dd = ((res.daily_equity / res.daily_equity.cummax()) - 1.0).min() * 100.0

    print("=" * 64)
    print(f"Perp Backtest: {res.name} | {args.data}")
    print(f"Start -> End : {res.start_equity:,.2f} -> {res.end_equity:,.2f} USDT ({ret_pct:+.2f}%)")
    print(f"Max Drawdown : {max_dd:.2f}%")
    print(f"Closed Trades: {res.trades} (Win Rate: {res.win_rate_pct:.2f}%)")
    print(f"Total Fees   : {res.total_fees:,.2f} USDT | Net Funding: {res.net_funding:+,.2f} USDT")
    print("=" * 64)


if __name__ == "__main__":
    main()
