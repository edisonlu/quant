import unittest

import pandas as pd

from scripts.phase5b import ETH, cases, paired_trades, screen


class FollowupTests(unittest.TestCase):
    def test_reserved_year_rejected(self):
        with self.assertRaises(ValueError):
            screen(pd.DataFrame({"period": ["2023"]}))

    def test_sparse_and_incomplete_runs_cannot_win(self):
        rows = [dict(strategy=ETH, variant=name, period=year, trades=trades, ret_pct=perf, bar_dd_pct=-20)
                for name, trades, perf in [("sparse", 4, 120), ("valid", 20, 15), ("short", 30, 70)]
                for year in [2024, 2025, 2026] if not (year == 2026 and name == "short")]
        ranked = screen(pd.DataFrame(rows))
        self.assertEqual(ranked.iloc[0].variant, "valid")
        self.assertEqual(ranked.eligible.sum(), 1)

    def test_holding_time_and_short_return(self):
        fills = pd.DataFrame(dict(ts_event=pd.date_range("2024-01-01", periods=3, freq="4h"),
                                  order_side=["SELL", "BUY", "BUY"], last_qty=[2, 2, 1],
                                  last_px=[100, 104, 110]))
        rows = paired_trades(fills, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows.hours.iloc[0], 4)
        self.assertAlmostEqual(rows.price_return_pct.iloc[0], -4)
        fills.loc[1, "last_qty"] = 1
        with self.assertRaises(ValueError):
            paired_trades(fills, 1)

    def test_same_exposure_control(self):
        variants = cases(ETH)
        self.assertEqual(variants["1x"], dict(variants["base"], margin_fraction=.2))
        for bars in (6, 12, 18, 24, 36):
            self.assertEqual(variants[f"time{bars}_1x"], dict(variants["1x"], max_hold_bars=bars))
