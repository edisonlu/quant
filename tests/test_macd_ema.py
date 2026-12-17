import unittest

import pandas as pd

from backtest_macd_ema import backtest
from strategies.macd_ema import indicators, signals


class MacdEmaTests(unittest.TestCase):
    def test_strict_two_thirds_no_wicks_and_no_doji(self):
        # Previous close 100, new close 111 -> EMA21 is 101, with 10 above.
        for opening, expected in [(96, 0), (97, 1), (105, 1), (111, 0)]:
            for direction in (1, -1):
                bars = pd.DataFrame({
                    "open": [100, 100 + direction * (opening - 100)],
                    "close": [100, 100 + direction * 11],
                    "high": [100, 150], "low": [100, 50],
                })
                self.assertEqual(indicators(bars).body.iloc[-1], expected * direction)

    def test_cross_then_body_and_distinct_retests(self):
        frame = pd.DataFrame({
            "cross": [1, 0, 0, 0, 0, 0, -1],
            "body": [0, 1, 1, 1, 1, 1, -1],
            "dif": [1, 1, 1, 1, 1, 1, -1],
            "structure": [0] * 7, "ema21": [100] * 7,
            "low": [99, 101, 99, 99, 101, 99, 97],
            "high": [102] * 7, "close": [101] * 6 + [98],
        })
        history = pd.concat([pd.DataFrame(0, index=range(143), columns=frame.columns), frame],
                            ignore_index=True)
        self.assertEqual(signals(history).target.tail(7).tolist(), [0, 1, 1, 1, 1, 1, -1])
        self.assertEqual(signals(history, 1).target.tail(7).tolist(), [0, 0, 1, 1, 1, 1, 0])
        self.assertEqual(signals(history, 2).target.tail(7).tolist(), [0, 0, 0, 0, 0, 1, 0])

    def test_structure_extends_short_until_close_breaks_144(self):
        prices = [100] * 144 + [90, 91, 110]
        frame = indicators(pd.DataFrame({key: prices for key in ("open", "high", "low", "close")}))
        frame.loc[144:, "body"] = [-1, 0, 0]
        frame.loc[144:, "dif"] = [-1, 1, 1]
        frame.loc[144:, "cross"] = [-1, 1, 0]
        result = signals(frame, hold_144=True)
        self.assertEqual(result.target.tail(3).tolist(), [-1, -1, 0])
        self.assertEqual(result.review.tail(3).tolist(), [False, True, False])
        self.assertEqual(signals(frame).target.tail(3).tolist(), [-1, 0, 0])

    def test_next_open_reversal_and_funding_on_existing_position(self):
        times = pd.date_range("2026-10-01 07:57", periods=3, freq="3min", tz="UTC")
        bars = pd.DataFrame({"open": [95, 100, 102], "close": [99, 101, 100]}, index=times)
        targets = pd.Series([1, -1, 0], index=times)
        rates = pd.Series([0.001], index=times[1:2])
        stats, trades = backtest(bars, targets, rates, fee=0, slip=0)
        self.assertEqual([t["entry"] for t in trades], [100, 102])
        self.assertEqual(trades[0]["entry_utc"], times[0])
        self.assertAlmostEqual(trades[0]["funding"], -1.01)
        self.assertEqual(trades[1]["funding"], 0)
        self.assertAlmostEqual(stats["end_usdt"], 1000 + 20 - 1.01 + 9.99 * 2)

    def test_quarter_exposure_and_four_hour_fill(self):
        step = pd.Timedelta(hours=4)
        times = pd.date_range("2026-10-01", periods=2, freq=step, tz="UTC")
        bars = pd.DataFrame({"open": [95, 100], "close": [99, 110]}, index=times)
        targets = pd.Series([1, 0], index=times)
        rates = pd.Series(0.0, index=times)
        stats, trades = backtest(bars, targets, rates, fee=0, slip=0, interval=step, exposure=0.25)
        self.assertEqual(trades[0]["entry_utc"], times[0])
        self.assertEqual(trades[0]["qty_sol"], 2.5)
        self.assertEqual(stats["end_usdt"], 1025)
