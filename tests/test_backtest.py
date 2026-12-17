"""Deterministic offline tests for cash flows and rolling-window warmup."""
from pathlib import Path
import tempfile
from contextlib import chdir
import unittest
from unittest.mock import patch

import pandas as pd

from backtest_pods import run_single_pod_backtest
from backtest_portfolio_trend import _reconstruct_multi_coin_equity
from pods_store import PodConfig
from strategies.registry import spec_from_custom_record
from strategies_store import CustomStrategyRecord


class EquityTests(unittest.TestCase):
    def replay(self, orders, prices, rates):
        times = pd.date_range("2026-01-01", freq="8h", periods=len(prices), tz="UTC")
        fills = pd.DataFrame([dict(instrument_id="i", ts_event=times[i], order_side=side,
                                   last_qty=q, last_px=px, commission="1 USDT")
                              for i, side, q, px in orders])
        return _reconstruct_multi_coin_equity(
            1000, ["BTC"], {"i": "BTC"},
            {"BTC": pd.DataFrame({"close": prices}, index=times)},
            {"BTC": pd.DataFrame({"funding_rate": rates}, index=times)},
            fills, bar_equity=True)

    def test_same_bar_fill_sequence_precedes_random_order_id(self):
        times = pd.date_range("2026-01-01", freq="8h", periods=3, tz="UTC")
        # Flatten the existing long before buying again, across the 9 -> 10 boundary.
        fills = pd.DataFrame([dict(instrument_id="i", ts_event=times[i], order_side=side,
                                   last_qty=1, last_px=px, trade_id=f"T-aa-{seq}", commission="0 USDT")
                              for i, side, px, seq in [(1,"BUY",100,8),(2,"BUY",111,10),(2,"SELL",110,9)]])
        eq, _, _, stats = _reconstruct_multi_coin_equity(
            1000, ["BTC"], {"i":"BTC"}, {"BTC":pd.DataFrame({"close":[100,100,111]},index=times)},
            {"BTC":pd.DataFrame({"funding_rate":[0,0,0]}, index=times)}, fills)
        self.assertEqual(stats["BTC"]["trades"], 1)
        self.assertEqual(stats["BTC"]["wins"], 1)
        self.assertEqual(eq.iloc[-1], 1010)

    def test_partial_exit_and_funding(self):
        eq, fees, funding, stats = self.replay(
            [(1, "BUY", 10, 100), (2, "SELL", 5, 110), (4, "SELL", 5, 90)],
            [100, 100, 110, 120, 90], [0, 0, 0, .01, .01])
        self.assertEqual(list(eq), [1000, 999, 1098, 1142, 991])
        self.assertEqual((fees, funding), (3, -6))
        self.assertEqual(stats["BTC"]["trades"], 1)
        self.assertEqual(stats["BTC"]["wins"], 0)

    def test_short_reversal_and_open_mark(self):
        eq, fees, funding, stats = self.replay(
            [(1, "SELL", 2, 100), (3, "BUY", 3, 90)], [100, 100, 100, 95], [0, 0, .01, 0])
        self.assertEqual(list(eq), [1000, 999, 1001, 1025])
        self.assertEqual(stats["BTC"]["wins"], 1)
        self.assertEqual((fees, funding), (2, 2))

    def test_cross_year_warmup_no_early_fills(self):
        record = CustomStrategyRecord("test", 1, "test", "", "custom_tpsl", 1, "1H",
            dict(conditions=[dict(type="price_ema", period=20)],
                 tp_tiers=[dict(target=.5, close_pct=50), dict(target=1.5, close_pct=50)]), "", "")
        pod = PodConfig("p", "test", timeframe="1H", strategy_id="test", initial_capital_usdt=1000)
        dates = pd.date_range("2025-11-01", "2026-01-12", freq="h", tz="UTC")
        prices = [100 + (i % 25) for i in range(len(dates))]
        df = pd.DataFrame(dict(timestamp=dates, open=prices, close=prices, volume=100,
                               high=[p+1 for p in prices], low=[p-1 for p in prices]))
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("data").mkdir()
            for year, frame in df.groupby(df.timestamp.dt.year):
                frame.to_csv(f"data/OKX-BTC-SWAP-1h-{year}.csv", index=False)
            with patch("backtest_pods._reconstruct_multi_coin_equity", wraps=_reconstruct_multi_coin_equity) as replay:
                result = run_single_pod_backtest(pod, "30d", spec_override=spec_from_custom_record(record))
                fills = replay.call_args.kwargs["fills_report"]
                self.assertFalse(fills.empty)
                self.assertGreater(fills.ts_event.min(), pd.Timestamp(result["start_utc"]))
                self.assertGreater(result["warmup_bars"]["BTC"], 100)
                self.assertEqual(result["daily_equity"].iloc[0], 1000)
                self.assertLessEqual(result["bar_dd_pct"], result["dd_pct"])

                # Explicit windows may preheat on earlier bars, but must never see later prices.
                left, right = "2026-01-02", "2026-01-08"
                result = run_single_pod_backtest(pod, "2026", window=(left, right),
                                                 spec_override=spec_from_custom_record(record))
                fills = replay.call_args.kwargs["fills_report"]
                self.assertGreater(fills.ts_event.min(), pd.Timestamp(left, tz="UTC"))
                self.assertLessEqual(fills.ts_event.max(), pd.Timestamp(right, tz="UTC"))
                self.assertEqual(result["daily_equity"].index[-1], pd.Timestamp(right, tz="UTC"))
                self.assertEqual(result["daily_equity"].iloc[0], 1000)
                with self.assertRaises(ValueError):
                    run_single_pod_backtest(pod, "2026", window=(left, "2026-01-20"),
                                            spec_override=spec_from_custom_record(record))
