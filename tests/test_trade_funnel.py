import sqlite3
import unittest
from types import SimpleNamespace
from fastapi import HTTPException
from scripts import trade_funnel as f, signal_review, coin_pool
from web.routers import desk


class FunnelTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.addCleanup(self.db.close)
        self.db.executescript(signal_review.SCHEMA + f.SCHEMA)
        self.t = 2000000
        self.trace = dict(origin=None,busy=False)
        self.approval = dict(self.trace,approval=("LONG",dict(tier="trial"),""))
        self.busy = dict(origin=self.t,busy=True)

    def add(self,trace,status,events=(),blocked=None,**kwargs):
        row = dict(status=status,**kwargs)
        bar = self.t + (900 if trace["busy"] else 0)
        scan,marks = f.sample(bar,trace,row,blocked,events)
        f.record(self.db,"BTC",scan,marks)

    def report(self):
        return f.report(self.db,self.t+15000,1)

    def test_fills_and_ledger(self):
        self.add(self.approval,"等待入场",plan=True)
        self.add(self.busy,"报价未到入场区间",plan=True)
        for i in range(2):
            events = [dict(action=a,reason=str(j),delta=d,fee=fee,signal_ts=self.t)
                      for j,(a,d,fee) in enumerate([("委托",0,0),("开多",-.1,-.1),("开多",-.1,-.1),
                                                    ("资金费",-.2,0),("平仓成交",4.9,-.1),("已平仓",4.5,0)])]
            self.add(self.busy,"已平仓",events)
        data = self.report()
        for k in ("scans","reviews","approved","orders","fills","closed"):
            self.assertEqual(data["counts"][k],1)
        self.assertEqual(data["decisions"],{"轻仓":1})
        self.assertEqual((data["fees"],data["funding"],data["net"]),(-.3,-.2,4.5))
        self.assertEqual(data["recent"],[])

    def test_follow_up_and_filters(self):
        self.db.execute("INSERT INTO scans(coin,at,price,kind,side,r1,r4) VALUES('BTC',?,10,'sweep',-1,1,-2)",(self.t,))
        self.add(self.approval,"等待入场",plan=True)
        for i in range(3):
            self.add(self.busy,"受阻",blocked="风险预算不足以分两批止盈",plan=True)
        self.assertEqual(self.report()["counts"]["pending"],1)
        self.assertFalse(self.report()["groups"])
        self.add(self.busy,"计划过期")
        self.add(self.trace,"无形态")
        f.record(self.db,"ETH",(self.t,"成交额不足",None),[])
        f.record(self.db,"BTC",(self.t-86400,"历史",None),[])
        data = f.report(self.db,self.t+15000,1,"BTC")
        self.assertEqual(data["counts"]["scans"],1)
        self.assertEqual(dict(data["blocks"])["最小张数不足以分批"],1)
        self.assertEqual(data["groups"]["计划过期"]["4"]["mean"],-2)
        self.assertEqual(data["groups"]["计划过期"]["12"]["n"],0)
        self.assertEqual(f.report(self.db,self.t+15000,7)["counts"]["scans"],3)

    def test_rejected_or_canceled(self):
        self.add(self.approval,"OKX 拒单",[dict(action=a,signal_ts=self.t) for a in ("委托","拒单")])
        self.assertEqual(dict(self.report()["blocks"]),{"拒单":1})
        self.assertFalse(self.report()["counts"]["fills"])

    def test_retry_wait(self):
        self.add(self.trace,"查询失败 · 禁止入场")
        self.add(self.trace,"WAIT",asked=self.t)
        self.assertEqual(self.report()["decisions"],{"等待":1})
        self.assertEqual(self.report()["counts"]["scans"],1)

    def test_access(self):
        for owner,days,coin,code in [(False,1,"",403),(True,2,"",400),(True,1,"any",400)]:
            with self.assertRaises(HTTPException) as err:
                desk.active_funnel(days,coin,SimpleNamespace(is_legacy_owner=owner))
            self.assertEqual(err.exception.status_code,code)

    def test_liquidity(self):
        q=dict(bidPx=10,askPx=10,last=10,volCcy24h=1)
        self.assertEqual(coin_pool.liquidity_issue(q),"成交额不足")
        self.assertEqual(coin_pool.liquidity_issue(dict(q,askPx=11)),"买卖价差过大")

    def test_resume_only_verified_flat_bars(self):
        from unittest.mock import Mock
        rec = f.Recorder()
        rec.worker = Mock()
        row = dict(last=self.t,status="观察 · 未出现入场形态")
        rec.resume(dict(coins=dict(BTC=row,ETH=dict(row,last=self.t-900),
                                   SOL=dict(row,tx={"hold":True}),ADA=dict(row,asked=self.t))),self.t)
        rec.worker.submit.assert_called_once_with(rec._save,"BTC",(self.t,row["status"],None),[])

    def test_no_direction_is_not_a_missed_signal(self):
        self.add(self.trace,"观察 · 未出现入场形态")
        self.assertEqual(dict(self.report()["blocks"]),{"形态记录待同步":1})
        self.db.execute("INSERT INTO scans(coin,at,price) VALUES('BTC',?,10)",(self.t,))
        self.assertEqual(dict(self.report()["blocks"]),{"无形态":1})
        self.assertFalse(self.report()["groups"])
