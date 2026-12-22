import unittest

import pandas as pd

from scripts.trade_paths import cycles, describe, environment, carry_series
from scripts.research_audit import match_orders
from scripts.research_runs import normalize


class PathTests(unittest.TestCase):
    def setUp(self):
        self.times = pd.date_range("2025-01-01",periods=40,freq="h",tz="UTC")
        self.bars = pd.DataFrame(dict(close=100.,high=102.,low=98.),index=self.times)

    def test_reverse_and_fees(self):
        frame = pd.DataFrame(dict(time=self.times[:4],delta=[2,-1,-3,2],
                                  price=[100,101,104,102],fee=[2,1,3,2]))
        a,b = list(cycles(frame))
        self.assertTrue(a[1] and b[1])
        self.assertEqual(a[0][-1][3],1.)
        self.assertEqual(b[0][0][3],2.)
        for trip,expected in [(a,1.),(b,0.)]:
            r = describe(*trip,self.bars,None,None,self.times[-1])
            self.assertEqual(r["net"],expected)

    def test_funding_boundary_and_no_future_leakage(self):
        t = self.times
        self.bars.loc[t[2],"low"] = 1.
        self.bars.loc[t[5],"high"] = 1000.
        rates = pd.DataFrame(dict(funding_rate=[.01,.02,.03]),index=t[2:5])
        x = describe([(t[2],1,100,0,None),(t[4],-1,101,0,None)],True,
                     self.bars,None,carry_series(self.bars,rates),t[-1])
        self.assertAlmostEqual(x["mae"],-2)
        self.assertAlmostEqual(x["mfe"],2)
        self.assertEqual(x["funding"],-3)
        self.assertEqual(x["net"],-2)

    def test_short_partial_and_open(self):
        t = self.times
        x = describe([(t[2],-2,100,0,None),(t[3],1,99,0,None)],False,
                     self.bars,None,None,t[4])
        self.assertAlmostEqual(x["peak"],4.)
        self.assertAlmostEqual(x["gross"],1.)
        self.assertIsNone(x["exit"])

    def test_invalid_inventory(self):
        frame = pd.DataFrame(dict(time=self.times[:1],delta=[1],price=[100],fee=[0],pos_before=[2],pos_after=[3]))
        with self.assertRaises(ValueError):
            list(cycles(frame))

    def test_future_does_not_change_regime(self):
        bars = pd.DataFrame(dict(close=range(1,1001)),index=pd.date_range("2025-01-01",periods=1000,freq="h",tz="UTC"))
        before = environment(bars)
        bars.iloc[-50:] = 10
        pd.testing.assert_frame_equal(before.iloc[:-14],environment(bars).iloc[:-14])

    def test_extra_and_opposite(self):
        frame = pd.DataFrame(dict(time=self.times[:2],delta=[1,2],price=[12,13],fee=[.1,.1]))
        result = match_orders(frame,frame.assign(delta=[1,-2]))
        self.assertEqual(result.matched.sum(),1)
        self.assertEqual(len(result),3)

    def test_simultaneous_fills_follow_numeric_trade_id(self):
        fills = pd.DataFrame(dict(ts_event=[self.times[0]]*2,trade_id=["T-ff-10","T-ff-9"],
                                  last_qty=[1,1],last_px=[103,101],commission=[0,0],
                                  order_side=["SELL","BUY"]))
        result = normalize(fills)
        self.assertEqual(result.delta.tolist(),[1,-1])
        pd.testing.assert_frame_equal(result,normalize(fills.iloc[::-1]))
