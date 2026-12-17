import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from scripts.lowfreq import replay
from scripts.momentum_trial import PLANS, panel, simulate, target_qty


class MomentumTests(unittest.TestCase):
    def test_buffer_and_flat(self):
        bar = SimpleNamespace(entry=1, close=10, vol=.30)
        def size(q):
            return target_qty(PLANS["C25"], bar, 400, q, 0, 1, .01)[0]
        self.assertEqual(size(16), 16)
        self.assertEqual(size(15), 20)
        bar.entry = 0
        self.assertEqual(size(16), 0)
        bar.entry, bar.vol = -1, .01
        self.assertEqual(size(0), -40)

    def test_risk_and_votes(self):
        bar = SimpleNamespace(four=.5, entry=1, close=100, atr=2)
        def size(plan, q=0, unit=0):
            return target_qty(PLANS[plan], bar, 400, q, unit, .5, .01)
        self.assertEqual(size("B15")[0], 1.5)
        q, unit = size("D")
        self.assertEqual(q, .5)
        bar.four = 1
        self.assertEqual(size("D", q, unit)[0], 1)

    def test_prefix_and_baseline(self):
        t = pd.date_range("2021-01-01 01:00", periods=24*150, freq="h", tz="UTC")
        p = 100 + np.arange(len(t)) / 100
        px = pd.DataFrame(dict(open=p, close=p, high=p+1, low=p-1, volume=100), index=t)
        sig = panel(px)
        prefix = panel(px.iloc[:-99])
        pd.testing.assert_frame_equal(prefix, sig.loc[prefix.index])
        rates = pd.DataFrame(dict(funding_rate=.0001), index=t[7::8])
        args = ("SOL", px, rates, sig, t[-24*20-1], t[-1])
        _, original = replay(*args)
        curve, stats = simulate(*args, PLANS["A"], 1)
        self.assertEqual(stats["trades"], 1)
        np.testing.assert_allclose(curve.loc[original.index], original)

