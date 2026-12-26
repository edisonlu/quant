import unittest

from web.exit_compare import replay, report, votes


class ExitTest(unittest.TestCase):
    def setUp(self):
        self.x = dict(entry=100, side=1, qty=1, stop=99, fee=.0005, coin="ETH", signal=0,
                      closed=1800000, actual=-1.1)
        self.bills = [(1,"开多",-.05,1),(1800,"平仓成交",-1.05,1)]
        self.bars = {i*60:[101,101.5,100.8,101] for i in range(1,30)}
        self.flow = {k:{"15m":{"net":-10}} for k in ("spot","swap")}

    def test_no_same_minute_and_gap(self):
        self.bars[60] = [100,101,99.5,100.5]
        self.bars[120] = [99.5,100,99.4,99.5]
        r = replay(self.x,self.bars,{},self.bills)
        self.assertEqual(r["actions"]["B"][0][:3], (120,1,99.5))
        self.assertLess(r["B"],-.5)
        self.assertEqual(r["A"],r["C"])

    def test_v3_reference(self):
        from web.exit_compare import baseline,pair
        x=dict(self.x,opened=0,t1=101,target=103,portion=.3,actual_ex=-1)
        self.assertEqual(pair(None,x,0)["sim"],-1)
        self.assertIn("excluded",baseline(x,{60:[100,102,98,100]}))
        sim=baseline(x,{60:[100,102,100,101],120:[101,101,99,100]})
        self.assertEqual(sim["exit"],120)
        self.assertGreater(sim["sim"],0)

    def test_short_and_costs(self):
        self.x.update(side=-1,stop=101)
        self.bars[60] = [100,100,98,99]
        self.bars[120] = [99,100,98,99]
        r = replay(self.x,self.bars,{},self.bills)
        self.assertAlmostEqual(r["B"],0)
        self.assertEqual(report([r])["B"]["saved"],1)

    def test_wait_for_seen_and_reduce_only_once(self):
        feed = {1500:(1560,self.flow,[-.01,-.01])}
        r = replay(self.x,self.bars,feed,self.bills)
        self.assertEqual(r["actions"]["C"][0][:2], (1620,.5))
        self.assertEqual(len(r["actions"]["C"]),1)
        self.assertAlmostEqual(r["C"],-.05+.5*(101*.9997*.9995-100)-.525,5)
        self.bars[1440] = [101,101,100.2,100.3]
        r = replay(self.x,self.bars,feed,self.bills)
        self.assertEqual(r["actions"]["C"][0][:2], (1620,1))

    def test_partial_funding_and_exit(self):
        self.bills = [(1,"开多",-.05,1),(700,"平仓成交",.5,.25),
                      (1000,"资金费",-.01,0),(1800,"平仓成交",-.8,.75)]
        self.x["actual"] = -.36
        self.bars[1200] = [101,101,100,100]
        r = replay(self.x,self.bars,{},self.bills)
        self.assertAlmostEqual(r["B"],.44+.75*.05)
        self.assertAlmostEqual(r["C"],-.36)

    def test_missing_flow_no_vote_or_fake_profit(self):
        flags,full = votes(1,list(self.bars.values()),{},[])
        self.assertFalse(full)
        self.assertFalse(flags)
        with self.assertRaises(ValueError):
            replay(self.x,self.bars,{},self.bills[:1])
        del self.bars[240]
        with self.assertRaises(ValueError):
            replay(self.x,self.bars,{},self.bills)
