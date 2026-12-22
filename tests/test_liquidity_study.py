import unittest
import pandas as pd
from scripts.liquidity_study import features


class ContextTests(unittest.TestCase):
    def test_only_closed_hours(self):
        idx = pd.date_range("2026-01-01", periods=122, freq="h", tz="UTC")
        c = pd.Series(range(100,222),index=idx)
        bars = pd.DataFrame(dict(high=c+1,low=c-1,close=c,volume=10))
        result = features(bars,idx[-2])
        self.assertEqual(result["price"],220)
        self.assertEqual(result["atr14"],2)
        self.assertAlmostEqual(result["ret4"],100*(220/216-1))
        self.assertEqual(result,features(bars.iloc[:-1],idx[-2]))
        with self.assertRaises(ValueError):
            features(bars.drop(idx[20]),idx[-2])
