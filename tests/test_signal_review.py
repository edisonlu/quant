import sqlite3
import tempfile
from datetime import datetime,timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts import signal_review as r, active_paper as ai
from web.routers import desk


class Funding(TestCase):
    def test_margin_funding_and_repeated_sync(self):
        bills=[dict(billId=str(i),ts=1700000000000,instId="SOL-USDT-SWAP",pnl=p,balChg=b)
               for i,(p,b) in enumerate([("-0.00849807","0.000000"),("0.004","0"),
                                          ("-0.1","-3"),("","0.01"),("0","-4")])]
        with tempfile.TemporaryDirectory() as td,patch.object(desk,"fetch_okx_funding_bills",return_value=bills):
            path=Path(td)/"test.db"
            db=desk.FillsDB(path)
            db.init_db()
            self.assertEqual(desk.sync_okx_funding_bills(1,path)["inserted"],4)
            self.assertEqual(desk.sync_okx_funding_bills(1,path)["inserted"],0)
            conn=sqlite3.connect(path)
            try:
                count,total=conn.execute("select count(*), sum(net_pnl_usdt) from pod_fills").fetchone()
                self.assertEqual(count,4)
                self.assertAlmostEqual(total,-0.09449807)
            finally:
                conn.close()


class Review(TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory=sqlite3.Row
        self.db.executescript(r.SCHEMA)
        self.t=172800
        self.setup=dict(kind="breakout",side=-1,level=101)

    def frames(self,at,price=100):
        f=dict(asof=datetime.fromtimestamp(at,timezone.utc).isoformat(),open=101,high=102,low=99,
               close=price,trend="偏空",support=101,resistance=110,structure="交错",
               volume_ratio=1.7,sweep_high=False,sweep_low=False,oi={"pct1h":1})
        return {"15m":f,"1H":dict(trend="偏空",atr_pct=1),"4H":dict(trend="偏多"),"1Dutc":dict(trend="偏多")}

    def test_closed_time_direction_and_dedup(self):
        for action in ("SHORT","WAIT"):
            r.insert(self.db,"ETH",self.t,self.frames(self.t),action,self.setup,"r","m")
        for h,price in ((1,99),(4,102),(12,97)):
            at=self.t+h*3600
            frames=self.frames(at,price)
            frames["15m"]["volume_ratio"]=0
            r.insert(self.db,"ETH",at,frames,"观察")
        r.settle(self.db,"ETH",self.t+3600)
        report=r.report(self.db,self.t+3600)
        self.assertEqual(len(report["recent"]),1)
        group=report["groups"]["conflict"]["pass"]
        self.assertEqual(group["1"]["mean"],1)
        self.assertEqual(group["4"]["n"],0)
        self.assertEqual(group["sustained"]["n"],0)
        r.settle(self.db,"ETH",self.t+43200)
        report=r.report(self.db,self.t+43200)
        group=report["groups"]["all"]["pass"]
        self.assertEqual(group["4"]["mean"],-2)
        self.assertEqual(group["12"]["mean"],3)
        self.assertEqual(group["sustained"],dict(n=1,positive=0))

    def test_filter_and_decisions_are_separate(self):
        for idx,state in enumerate(["WAIT","SKIP","模型冷却中","普通策略持仓或委托待确认"]):
            t=self.t+idx*900
            r.insert(self.db,"BTC",t,self.frames(t),state,self.setup if idx<3 else None)
        groups=r.report(self.db,self.t+3600)["groups"]["conflict"]
        self.assertEqual([groups[x]["n"] for x in ("wait","skip","filter","pass")],[1,1,2,0])
        with patch.object(r,"price_at",return_value=None):
            r.settle(self.db,"BTC",self.t+3600)
        self.assertIsNone(self.db.execute("select r1 from scans where at=?",(self.t,)).fetchone()[0])

    def test_conflict_reaches_model_and_can_create_plan(self):
        book=ai.initial()
        cfg=("deepseek","ready",("","m",""),"test")
        switch=dict(paused=False,version=1)
        with patch.object(ai,"write"),patch.object(ai,"control",return_value=switch), \
             patch.object(ai.time,"time",return_value=self.t+15), \
             patch.object(ai.market_review,"market",return_value=self.frames(self.t)), \
             patch.object(ai.review_models,"structured",return_value=dict(decision="SHORT",entry="CLOSE",risk="r",reason="x")) as ask:
            ai.tick(book,"BTC",self.t,cfg,switch)
            self.assertTrue(ask.call_args.args[0]["conflict_4h"])
            self.assertEqual(book["coins"]["BTC"]["plan"]["side"],-1)
            self.assertEqual(book["coins"]["BTC"]["plan"]["valid"],self.t+900)

    def test_shape_only_does_not_enter(self):
        f=self.frames(self.t)
        f["1H"]["trend"]="偏多"
        self.assertIsNone(r.signals.candidate(f))
        r.insert(self.db,"ETH",self.t,f,"观察 · 未出现入场形态")
        self.assertEqual(r.report(self.db,self.t)["recent"][0]["decision"],"FILTER")



class Timing(TestCase):
    def test_same_horizon(self):
        db=sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory=sqlite3.Row
        db.executescript(r.SCHEMA)
        db.execute("INSERT INTO scans(coin,at,kind,side,price,decision,r4) VALUES('ETH',900,'breakout',-1,100,'SHORT',10)")
        db.execute("INSERT INTO scans(coin,at,price) VALUES('ETH',1800,95)")
        self.assertAlmostEqual(r.report(db,15300)["recent"][0]["delayed4"],100*(1-90/95),places=5)
