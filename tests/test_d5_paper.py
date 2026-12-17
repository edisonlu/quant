import unittest
from types import SimpleNamespace

import pandas as pd

from scripts.d5_paper import advance, signal
from scripts.momentum_final import choose


class PaperTests(unittest.TestCase):
    def test_selection_checks_stress_in_both_groups(self):
        a = pd.DataFrame(dict(plan=["D4","D4","D5","D5"],cost=[1,2,1,2],
                              annual=[13,12,15,14],hourly_dd=[-14.0,-15,-16,-17]))
        b = a.copy()
        b.loc[3,"hourly_dd"] = -20.01
        self.assertEqual(choose(a,b),"D4")

    def test_staged_entry_funding_and_stop(self):
        s = dict(qty=0.,cash=400.,funding=0.,fills=[],unit=0.,previous=0.)
        t = pd.Timestamp("2026-01-01",tz="UTC")
        bar = SimpleNamespace(close=100,atr=1,four=.5)
        advance(s,"SOL",t,100,bar)
        self.assertEqual(s["qty"],2)
        advance(s,"SOL",t,100,rate=.001)
        self.assertAlmostEqual(s["funding"],-.2)
        bar.four = 1
        advance(s,"SOL",t,100,bar)
        self.assertEqual(s["qty"],4)
        bar.close = 98
        advance(s,"SOL",t,97,bar)
        self.assertEqual(s["qty"],0)
        self.assertEqual(len(s["fills"]),3)

    def test_no_future_signal(self):
        t = pd.date_range("2025-01-01", periods=122, tz="UTC")
        px = pd.Series(range(1,123),index=t)
        data = pd.DataFrame(dict(close=px,high=px+1,low=px-1))
        data.iloc[-1] = 0
        self.assertEqual(signal(data,t[-2]).four,1)
        self.assertEqual(signal(data,t[-2]).atr,2)
        with self.assertRaises(ValueError):
            signal(data,t[-3])

