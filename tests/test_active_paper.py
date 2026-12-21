import unittest
from unittest.mock import patch
from scripts import active_paper as d


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.book = d.initial()
        self.r = self.book["coins"]["BTC"]
        self.r.update(plan=dict(side=1,low=99,high=101,ref=100,distance=2,valid=900,expiry=14400))
        self.bar = (100,101,99,100)

    def step(self,end,bar=None,allow=True):
        d.settle(self.book,"BTC",end,bar or self.bar,allow)

    def test_delay_and_stop_first(self):
        self.step(900)
        self.assertIsNone(self.r["pos"])
        self.step(1800,(100,110,90,100))
        self.assertIsNone(self.r["pos"])
        self.assertLess(self.r["cash"],400)
        self.step(1800)
        self.assertEqual([e["action"] for e in self.book["events"]],["止损","开多"])

    def test_short_partial_and_final(self):
        self.r["plan"]["side"]=-1
        self.step(1800)
        qty=self.r["pos"]["qty"]
        self.step(2700,(100,101,96,98))
        self.assertEqual(self.r["pos"]["qty"],qty/2)
        self.step(3600,(98,99,93,94))
        self.assertIsNone(self.r["pos"])
        self.assertAlmostEqual(self.r["cash"],400+sum(e.get("pnl",0) for e in self.book["events"]))

    def test_pause(self):
        self.step(1800,allow=False)
        self.assertIsNone(self.r["pos"])
        self.assertIsNone(self.r["plan"])

    def test_gap_exit_while_paused(self):
        self.step(1800)
        self.step(2700,(90,92,85,91),False)
        self.assertLess(self.book["events"][0]["price"],90)

    def test_expired(self):
        self.step(15300)
        self.assertIsNone(self.r["pos"])
        self.assertIsNone(self.r["plan"])

    def test_invalidation_before_open(self):
        self.step(900,(100,101,97,99))
        self.assertIsNone(self.r["plan"])

    def test_calls(self):
        self.r["plan"]=None
        config=("deepseek","ready",("env","model","url"),"dummy")
        switch=dict(paused=False,version=0)
        frames={k:dict(close=100,trend="偏多",atr_pct=1,open=99.8,low=99.6,high=100,
                       support=97,resistance=99.9,volume_ratio=2,sweep_low=False,sweep_high=False,
                       asof="t",structure="交错",oi={"pct1h":1}) for k in d.market_review.BARS}
        with patch.object(d,"write"), patch.object(d,"control",return_value=switch), \
                patch.object(d.market_review,"market",return_value=frames), \
                patch.object(d.review_models,"structured") as ask, patch.object(d.time,"time") as now:
            ask.side_effect=[ValueError(),dict(decision="SHORT",entry="CLOSE"),dict(decision="WAIT",entry="NONE",risk="r",reason="w"),
                             dict(decision="SKIP",entry="NONE",risk="r",reason="s"),dict(decision="LONG",entry="LEVEL",risk="r",reason="l")]
            for t in (86400,87300,90000,93600,97200,100800):
                now.return_value=t+20
                d.tick(self.book,"BTC",t,config,switch)
                self.assertIsNone(self.r["plan"])
            self.assertEqual(ask.call_count,4)
            now.return_value=172820
            d.tick(self.book,"BTC",172800,config,switch)
            self.assertEqual(self.r["plan"]["valid"],173700)
            self.assertEqual(self.r["plan"]["ref"],99.9)
            d.tick(self.book,"BTC",172800,config,dict(paused=False,version=2))
            self.assertIsNone(self.r["plan"])

