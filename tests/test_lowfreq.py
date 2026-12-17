import unittest
import numpy as np
import pandas as pd
from scripts.lowfreq import signals, replay, walk_forward, RULES


class PilotTests(unittest.TestCase):
    def test_future_candles_cannot_change_earlier_signals(self):
        t = pd.date_range("2021-01-01 01:00",periods=24*150,freq="h",tz="UTC")
        p = 100+np.sin(np.arange(len(t))/15)
        data = pd.DataFrame(dict(open=p,close=p,high=p+1,low=p-1,volume=100),index=t)
        for rule,variants in RULES.items():
            prefix = signals(data.iloc[:-99],rule,variants[1])
            full = signals(data,rule,variants[1])
            pd.testing.assert_frame_equal(prefix,full.loc[prefix.index])

    def test_delayed_entry_funding_and_flatten(self):
        t = pd.date_range("2021-01-01",periods=6,freq="h",tz="UTC")
        hourly = pd.DataFrame(dict(close=[100,110,120,130,140,150]),index=t)
        funding = pd.DataFrame(dict(funding_rate=[.01]),index=t[2:3])
        sig = pd.DataFrame(dict(close=[100],atr=[2],entry=[1],long_exit=[False],short_exit=[False]),index=t[:1])
        m,eq = replay("SOL",hourly,funding,sig,t[0],t[-1])
        self.assertEqual(m["trades"],1)
        self.assertAlmostEqual(m["funding"],-1.2)
        self.assertAlmostEqual(eq.iloc[-1],400+149.99-110.01-1.2-.0005*260)

    def test_future_outcomes_cannot_choose_current_parameters(self):
        rows = [dict(year=y,rule=k,coin=c,n=n,cost=cost,ret=n if y<2023 else -n,
                     dd=-5,trades=3,gains=5,losses=2)
                for k,params in RULES.items() for n in params for y in range(2021,2027)
                for c in "abc" for cost in (1,2)]
        wf = walk_forward(pd.DataFrame(rows))
        for k,params in RULES.items():
            self.assertTrue((wf[(wf.rule==k)&(wf.year==2023)].n==max(params)).all())
