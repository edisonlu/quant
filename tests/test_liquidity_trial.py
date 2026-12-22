import unittest
import pandas as pd
from scripts.liquidity_trial import replay


class MatchedTrial(unittest.TestCase):
    def test_unfilled_and_ambiguous(self):
        t = pd.date_range("2024-01-01",periods=25,freq="h",tz="UTC")
        f = pd.DataFrame(dict(open=100.,close=100.,low=100.,high=100.,side=1,atr=2.,rate=0.),index=t)
        f.loc[t[4],"low"] = 90.
        eq,r = replay("SOL",f,"L2",1)
        self.assertEqual(r.iloc[0].reason,"unfilled")
        self.assertTrue(eq.eq(400).all())
        f.loc[t[1],["high","low"]] = [109.,95.]
        eq,r = replay("SOL",f,"L3",1)
        self.assertEqual(r.iloc[0].reason,"stop")
        self.assertEqual(r.iloc[0].layers,2)
        self.assertLess(eq.iloc[-1],400)
