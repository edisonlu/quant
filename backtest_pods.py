"""Multi-pod isolated-capital backtest runner (reads pods.json).

Runs each enabled Pod in its own isolated BacktestEngine with its exact
initial_capital_usdt and leverage, reconstructs exact 8h funding & daily MTM,
and aggregates the combined portfolio equity curve + inter-pod correlations.
"""

from __future__ import annotations

import argparse
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import FillModel
from nautilus_trader.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import AccountType
from nautilus_trader.model.enums import OmsType
from nautilus_trader.model.identifiers import TraderId
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.objects import Money
from nautilus_trader.model.objects import Price
from nautilus_trader.model.objects import Quantity

from backtest_multitimeframe import resample_timeframe
from backtest_perp_trend import load_1h_csv
from backtest_perp_trend import make_perp_instrument
from backtest_portfolio_trend import _load_coin_data
from backtest_portfolio_trend import _reconstruct_multi_coin_equity
from pods_store import DEFAULT_PODS_PATH
from pods_store import PodConfig
from pods_store import detect_pod_conflicts
from pods_store import load_pods_config
from strategies.registry import StrategySpec
from strategies.registry import build_pod_strategies
from strategies.registry import normalize_timeframe
from strategies.registry import timeframe_to_bar_spec


def _metrics(eq: pd.Series) -> dict[str, float]:
    ret_pct = (float(eq.iloc[-1]) / float(eq.iloc[0]) - 1.0) * 100.0
    rmax = eq.cummax()
    dd_pct = float(((eq - rmax) / rmax).min() * 100.0)
    rets = eq.pct_change().dropna()
    sharpe = (
        float(rets.mean() / rets.std() * np.sqrt(365.0))
        if len(rets) > 1 and float(rets.std()) > 0
        else 0.0
    )
    return {"ret_pct": ret_pct, "dd_pct": dd_pct, "sharpe": sharpe}


def _df_to_nautilus_bars(df_tf: pd.DataFrame, bar_type: BarType, instrument: Any) -> list[Bar]:
    """Construct Nautilus Bar objects directly from OHLCV DataFrame (pandas 3.x CoW & us-unit safe)."""
    if df_tf.empty:
        return []
    pp = instrument.price_precision
    sp = instrument.size_precision
    idx_ns = df_tf.index.as_unit("ns") if hasattr(df_tf.index, "as_unit") else df_tf.index
    ts_arr = idx_ns.asi8.tolist()
    o_arr = df_tf["open"].to_numpy(dtype=np.float64, copy=True).tolist()
    h_arr = df_tf["high"].to_numpy(dtype=np.float64, copy=True).tolist()
    l_arr = df_tf["low"].to_numpy(dtype=np.float64, copy=True).tolist()
    c_arr = df_tf["close"].to_numpy(dtype=np.float64, copy=True).tolist()
    v_arr = df_tf["volume"].to_numpy(dtype=np.float64, copy=True).tolist()
    return [
        Bar(
            bar_type,
            Price(o, pp),
            Price(h, pp),
            Price(l, pp),
            Price(c, pp),
            Quantity(v if v >= 0.0 else 0.0, sp),
            ts,
            ts,
        )
        for ts, o, h, l, c, v in zip(ts_arr, o_arr, h_arr, l_arr, c_arr, v_arr)
    ]


def _load_intraday_data(exchange: str, coin: str, period: str, tf: str) -> pd.DataFrame:
    """Load 5m/15m OHLCV CSV (OKX native cache first, fallback to Binance PERP cache)."""
    coin_u = coin.upper()
    iv = "5m" if tf == "5M" else "15m"
    candidates: list[Path] = []
    if exchange.lower() == "okx":
        candidates.append(Path(f"data/OKX-{coin_u}-SWAP-{iv}-{period}.csv"))
    candidates.append(Path(f"data/{coin_u}USDT-PERP-{iv}-{period}.csv"))
    for path in candidates:
        if path.exists() and path.stat().st_size > 0:
            return load_1h_csv(path)
    raise FileNotFoundError(
        f"缺少 {coin_u} {tf} ({period}) 历史行情文件：{candidates[0]}"
    )


def _window_data(exchange, coin, period, tf):
    """Read contiguous annual caches, including the previous year for indicator history."""
    prefix = f"OKX-{coin}-SWAP" if exchange.lower() == "okx" else f"{coin}USDT-PERP"
    rolling = period in ("30d", "90d")
    if rolling:
        years = [int(p.stem[-4:]) for p in Path("data").glob(f"{prefix}-1h-????.csv")
                 if p.stem[-4:].isdigit() and p.stat().st_size]
        if not years:
            raise FileNotFoundError(f"{coin} 缺少年度行情缓存")
        year = max(years)
    else:
        year = int(period)
    intraday = tf in ("5M", "15M")
    def load(y):
        hourly, rates = _load_coin_data(exchange, coin, str(y))
        source = _load_intraday_data(exchange, coin, str(y), tf) if intraday else hourly
        return source, rates

    source, rates = load(year)
    if Path(f"data/{prefix}-1h-{year - 1}.csv").exists():
        try:
            prior, older_rates = load(year - 1)
        except FileNotFoundError:
            pass
        else:
            source = pd.concat([prior, source]).sort_index()
            rates = pd.concat([older_rates, rates]).sort_index()
    source = source[~source.index.duplicated(keep="last")]
    rates = rates[~rates.index.duplicated(keep="last")]
    bars = source if intraday else resample_timeframe(source, tf)
    bars = bars.loc[:source.index[-1]]
    if bars.empty:
        raise ValueError(f"{coin} 缺少完整 K 线")
    return bars, source, rates


def run_single_pod_backtest(
    pod: PodConfig,
    period: str,
    exchange: str = "okx",
    db_path: Path | None = None,
    spec_override: StrategySpec | None = None,
    *,
    window: tuple[str, str] | None = None,
    include_fills: bool = False,
) -> dict[str, object]:
    """Run one Pod in its own isolated capital BacktestEngine."""
    venue = Venue(exchange.upper())
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("POD-BT-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=venue,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(pod.initial_capital_usdt, USDT)],
        default_leverage=Decimal(str(pod.leverage)),
        fill_model=FillModel(prob_slippage=1.0, random_seed=42),
    )

    coin_1h: dict[str, pd.DataFrame] = {}
    coin_funding: dict[str, pd.DataFrame] = {}
    inst_to_coin: dict[str, str] = {}
    norm_tf = normalize_timeframe(pod.timeframe)
    bar_spec = timeframe_to_bar_spec(norm_tf)
    built = build_pod_strategies(
        pod=pod,
        exchange=exchange,
        live=False,
        close_on_stop=True,
        state_path="",
        tag_index_start=1,
        db_path=db_path,
        spec_override=spec_override,
    )
    data = {c.upper(): _window_data(exchange, c.upper(), period, norm_tf) for c in pod.coins}
    end = min(bars.index[-1] for bars, _, _ in data.values())
    rolling = period in ("30d", "90d")
    start = end - pd.Timedelta(days=int(period[:-1])) if rolling else pd.Timestamp(f"{period}-01-01", tz="UTC")
    if not rolling:
        start = max(start, *(src.index[0] for _, src, _ in data.values()))
    if window is not None:
        # UTC (start, end]. Feed earlier bars to warm up, never to trade.
        left, right = (pd.to_datetime(t, utc=True) for t in window)
        if left < start or right > end or any(
            left not in bars.index or right not in bars.index for bars, _, _ in data.values()
        ):
            raise ValueError("指定区间超出行情范围或未对齐 K 线收盘时间")
        start, end = left, right
    if start >= end:
        raise ValueError("回测区间无共同数据")
    warmup_counts = {}
    for coin_u, (bars, source, df_fund) in data.items():
        if rolling and source.index[0] > start:
            raise ValueError(f"{coin_u} 行情不足 {period}，请补充跨年数据")
        warmup = pd.Timedelta(hours=built[0][1].config.warmup_lookback_hours)
        df_tf = bars.loc[start - warmup:end]
        warmup_counts[coin_u] = int((df_tf.index <= start).sum())
        if df_tf.empty or df_tf.index[-1] <= start:
            raise ValueError(f"{coin_u} 在所选区间 ({period}) 暂无足够历史 K 线数据")
        df_1h = source.loc[:end]
        sample_px = float(df_tf["close"].median())
        instrument = make_perp_instrument(exchange, coin_u, sample_price=sample_px)
        engine.add_instrument(instrument)

        bar_type = BarType.from_str(f"{instrument.id}-{bar_spec}")
        bars = _df_to_nautilus_bars(df_tf, bar_type, instrument)
        engine.add_data(bars)

        coin_1h[coin_u] = df_1h
        coin_funding[coin_u] = df_fund
        inst_to_coin[str(instrument.id)] = coin_u

    for _, strat in built:
        strat.trading_start_ns = start.value + 1
        engine.add_strategy(strat)

    try:
        engine.run()
        fills = engine.trader.generate_fills_report()
    finally:
        engine.dispose()

    bar_eq, total_fees, total_funding, breakdown = _reconstruct_multi_coin_equity(
        starting_usdt=pod.initial_capital_usdt,
        coins=[c.upper() for c in pod.coins],
        inst_to_coin=inst_to_coin,
        coin_1h=coin_1h,
        coin_funding=coin_funding,
        fills_report=fills,
        start=start, end=end, bar_equity=True,
    )
    daily_eq = bar_eq[(bar_eq.index == start) | (bar_eq.index == end) | (bar_eq.index == bar_eq.index.normalize())]
    trades = sum(int(v["trades"]) for v in breakdown.values())
    wins = sum(int(v["wins"]) for v in breakdown.values())
    win_rate = (wins / trades * 100.0) if trades else 0.0
    m = _metrics(daily_eq)

    return {
        "pod_id": pod.pod_id,
        "name": pod.name,
        "period": period,
        "initial_usdt": pod.initial_capital_usdt,
        "end_usdt": round(float(daily_eq.iloc[-1]), 2),
        "ret_pct": round(m["ret_pct"], 2),
        "dd_pct": round(m["dd_pct"], 2),
        "bar_dd_pct": round(float((bar_eq / bar_eq.cummax() - 1).min() * 100), 2),
        "warmup_bars": warmup_counts,
        "start_utc": start.isoformat(),
        "end_utc": end.isoformat(),
        "sharpe": round(m["sharpe"], 2),
        "trades": trades,
        "win_rate_pct": round(win_rate, 1),
        "fees": round(total_fees, 2),
        "funding": round(total_funding, 2),
        "daily_equity": daily_eq,
        **({"fills": fills} if include_fills else {}),
    }


def run_all_pods_backtest(
    pods_path: Path = DEFAULT_PODS_PATH,
    exchange: str = "okx",
    periods: tuple[str, ...] = ("2024", "2026"),
    output_dir: Path = Path("output"),
    db_path: Path | None = None,
) -> pd.DataFrame:
    """Run all enabled pods across periods and save summary + equity CSVs."""
    cfg = load_pods_config(pods_path, create_if_missing=True)
    enabled = cfg.enabled_pods()
    if not enabled:
        raise ValueError("No enabled pods in config.")

    backtestable = [p for p in enabled if p.timeframe.strip().upper() not in ("5M", "5MIN", "15M", "15MIN")]
    skipped = [p for p in enabled if p.timeframe.strip().upper() in ("5M", "5MIN", "15M", "15MIN")]
    if not backtestable:
        raise ValueError(
            "当前启用的独立仓均为 5M/15M 分钟级周期，本地离线回测历史数据为 1H 粒度，"
            "暂无可回测仓位（不影响 OKX 模拟盘/实盘运行）。"
        )
    if skipped:
        skipped_desc = ", ".join(f"{p.pod_id}({p.timeframe})" for p in skipped)
        print(f"[INFO] 跳过分钟级仓位离线回测（历史数据为 1H 粒度）: {skipped_desc}")

    warnings = detect_pod_conflicts(cfg)
    for w in warnings:
        print(f"[WARN] {w}")

    rows: list[dict[str, object]] = []
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for period in periods:
        eq_map: dict[str, pd.Series] = {}
        total_initial = 0.0
        total_trades = 0
        total_fees = 0.0
        total_funding = 0.0

        for pod in backtestable:
            res = run_single_pod_backtest(pod, period=period, exchange=exchange, db_path=db_path)
            eq_map[pod.pod_id] = res["daily_equity"]  # type: ignore[assignment]
            total_initial += float(pod.initial_capital_usdt)
            total_trades += int(res["trades"])
            total_fees += float(res["fees"])
            total_funding += float(res["funding"])
            rows.append({k: v for k, v in res.items() if k != "daily_equity"})

        # Combined isolated portfolio = sum of independent pod equities (no cross-pod bailout)
        eq_df = pd.DataFrame(eq_map).ffill().bfill()
        eq_df["TOTAL"] = eq_df.sum(axis=1)
        eq_df.to_csv(out_dir / f"pods_equity_{period}.csv", index_label="timestamp")

        m_tot = _metrics(eq_df["TOTAL"])
        rows.append(
            {
                "pod_id": "TOTAL_PORTFOLIO",
                "name": f"合并总账户 ({len(backtestable)} 仓合计)",
                "period": period,
                "initial_usdt": round(total_initial, 2),
                "end_usdt": round(float(eq_df["TOTAL"].iloc[-1]), 2),
                "ret_pct": round(m_tot["ret_pct"], 2),
                "dd_pct": round(m_tot["dd_pct"], 2),
                "sharpe": round(m_tot["sharpe"], 2),
                "trades": total_trades,
                "win_rate_pct": np.nan,
                "fees": round(total_fees, 2),
                "funding": round(total_funding, 2),
            }
        )

        if len(backtestable) > 1:
            corr = eq_df[[p.pod_id for p in backtestable]].pct_change().dropna().corr().round(3)
            print(f"\n=== Pod Daily Return Correlation ({period}) ===")
            print(corr.to_string())

    summary_df = pd.DataFrame(rows)
    summary_path = out_dir / "pods_backtest_summary.csv"
    summary_df.to_csv(summary_path, index=False)
    print(f"\n=== Multi-Pod Isolated Backtest Summary ({exchange.upper()}) ===")
    print(summary_df.to_string(index=False))
    print(f"\nSaved to {summary_path}")
    return summary_df


def main() -> None:
    parser = argparse.ArgumentParser(description="Backtest multi-pod isolated portfolio")
    parser.add_argument("--pods-config", default=str(DEFAULT_PODS_PATH), help="Path to pods.json")
    parser.add_argument("--exchange", choices=["okx", "binance"], default="okx")
    args = parser.parse_args()
    run_all_pods_backtest(Path(args.pods_config), exchange=args.exchange)


if __name__ == "__main__":
    main()
