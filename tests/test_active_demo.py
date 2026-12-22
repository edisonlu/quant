import json
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch, Mock

from fastapi import HTTPException
from scripts import active_demo as d, demo_gate as g


class DemoTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)/"okx.json"
        for module in (g,d):
            p = patch.object(module,"DEMO",self.path)
            p.start()
            self.addCleanup(p.stop)
        self.book = d.ai.initial()
        self.row = self.book["coins"]["BTC"]
        self.plan = dict(low=99,high=101,side=1,distance=2,expiry=time.time()+600,version=1,
                         model="m",provider="deepseek")
        self.row.update(fees=0,funding=0,plan=self.plan)
        self.ins = dict(instId="BTC-USDT-SWAP",tickSz=".01",lotSz=".01",minSz=".01",ctVal=".01")
        self.tx = d.build(self.ins,self.plan,400,dict(askPx="100"))
        self.tx["quoted"]=time.time()
        self.raw = dict(api_key="fake",role="admin",is_active=1,allowed_coins="")
        self.api = d.Demo(self.raw,"BTC")

    def test_split(self):
        for side in (1,-1):
            self.plan["side"]=side
            tx=d.build(self.ins,self.plan,400,dict(askPx="100",bidPx="100"))
            b=tx["body"]
            self.assertEqual(b["ordType"],"fok")
            self.assertEqual(sum(d.D(x.get("sz","0")) for x in b["attachAlgoOrds"]),d.D(b["sz"]))
            self.assertLessEqual(float(b["sz"])*.01*101,400)
            self.assertEqual(tx["stop"],100-2*side)
            self.assertEqual(tx["t2"],100+6*side)
        self.assertIsNone(d.build(self.ins,self.plan,400,dict(bidPx="95")))

    def test_busy_blocks_model_and_order(self):
        with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"occupancy",return_value={"BTC"}), \
                patch.object(d.st,"signed_demo") as send:
            with self.assertRaises(d.Blocked):
                d.process(self.book,"BTC",900,None,None)
            self.assertIsNone(self.row["plan"])
            send.assert_not_called()

    def test_timeout_durable_lock(self):
        with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"occupancy",return_value=set()), \
                patch.object(d.ai,"control",return_value=dict(paused=False,version=1)), \
                patch.object(d.review_store,"runtime",return_value=("deepseek","ready",["env","m"],"x")), \
                patch.object(d.st,"signed_demo",side_effect=TimeoutError) as post:
            with self.assertRaises(TimeoutError):
                d.send(self.book,"BTC",self.api,self.tx)
            saved=json.loads(self.path.read_text())
            with self.assertRaises(HTTPException):
                g.ensure_free(True,["BTC"])
            g.ensure_free(True,["ETH"])
            g.ensure_free(False,["BTC"])
            with self.assertRaises(TimeoutError):
                d.reconcile(saved,"BTC",self.api)
            self.assertEqual([a.args[1] for a in post.call_args_list],["POST","GET"])
            self.assertIn(self.tx["body"]["clOrdId"],post.call_args.args[2])

    def test_recheck_race(self):
        with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"occupancy",return_value={"BTC"}), \
                patch.object(d.st,"signed_demo") as post:
            with self.assertRaises(d.Blocked):
                d.send(self.book,"BTC",self.api,self.tx)
            post.assert_not_called()

    def test_reconcile(self):
        api=Mock(inst=self.api.inst,fingerprint="key")
        self.row.update(tx=self.tx,plan=None)
        self.tx.update(key="key",balance=400,seen={})
        now=int(time.time()*1000)
        b=self.tx["body"]
        api.get.return_value=[dict(clOrdId=b["clOrdId"],instId=api.inst,ordId="open",state="filled",
                                   accFillSz=b["sz"],cTime=now,avgPx="100")]
        api.pending.return_value=False
        api.positions.return_value=[]
        bills=[]
        for i,(typ,sub,pnl,fee) in enumerate([("2","1","0","-.01"),("8","173","-.1","0"),
                                            ("8","174",".04","0"),("2","2","3","-.01")]):
            bills.append(dict(instId=api.inst,ccy="USDT",mgnMode="isolated",billId=str(i),ts=now,
                              type=typ,subType=sub,sz=b["sz"],ordId="close" if i else "open",
                              pnl=pnl,fee=fee,balChg="999"))
        api.bills.return_value=bills+bills
        d.reconcile(self.book,"BTC",api)
        self.assertIsNotNone(self.row["tx"])
        self.tx["flat"]-=61000
        d.reconcile(self.book,"BTC",api)
        self.assertIsNone(self.row["tx"])
        self.assertAlmostEqual(self.row["cash"],402.92)
        self.assertAlmostEqual(self.row["fees"],-.02)
        self.assertAlmostEqual(self.row["funding"],-.06)

    def test_demo_only(self):
        with patch.object(d.st._OKX_HTTP_SESSION,"request") as send:
            d.st.signed_demo(dict(self.raw,api_secret="dummy",api_passphrase="dummy",proxy_url=""),
                             "POST","/api/v5/trade/order",self.tx["body"])
            self.assertEqual(send.call_args.kwargs["headers"]["x-simulated-trading"],"1")
            self.assertFalse(send.call_args.kwargs["allow_redirects"])

    def test_flat_running_pod_does_not_reserve_coin(self):
        from types import SimpleNamespace
        root=Path(self.tmp.name)
        (root/"state").mkdir()
        (root/"state/runtime_procs.json").write_text(json.dumps({"test":{"pid":1,"ai_guard":True}}))
        pods=SimpleNamespace(pods=[SimpleNamespace(pod_id="test",coins=["BTC"])])
        with patch.object(d.st,"ROOT_DIR",root),patch.object(d.ai,"ROOT",root),patch.object(g,"ROOT",root), \
                patch.object(d.st,"is_pid_alive",return_value=True),patch.object(d.st,"load_pods_config",return_value=pods):
            self.assertEqual(d.occupancy(),set())
            marker=g.reserve_regular("BTC")
            self.assertEqual(d.occupancy(),{"BTC"})
            marker.unlink()
            self.assertEqual(d.occupancy(),set())
            self.row["tx"]=self.tx
            d.ai.write(self.path,self.book)
            with self.assertRaises(HTTPException):
                g.reserve_regular("BTC")
            g.reserve_regular("ETH").unlink()


    def test_trial_limits(self):
        quote=dict(askPx="100")
        for distance in (2,0.1):
            standard=d.build(self.ins,dict(self.plan,distance=distance),400,quote)
            trial=d.build(self.ins,dict(self.plan,distance=distance,tier="trial"),400,quote)
            self.assertLessEqual(float(trial["body"]["sz"])*2,float(standard["body"]["sz"])+1e-8)
            self.assertEqual(trial["stop"],standard["stop"])
            self.assertEqual(len(trial["body"]["attachAlgoOrds"]),3)

    def test_immediate_demo_quote(self):
        for price in ("100","105"):
            end=int(time.time())-10
            self.row.update(last=end-900,plan=None)
            def approve(*args,**kwargs):
                self.assertTrue(kwargs["demo_v2"])
                self.row.update(last=end,status="LONG",setup={},reason="approved",plan=dict(self.plan,signal_ts=end,tier="trial"))
            trace={}
            with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"allowed"),patch.object(
                    d,"Demo") as cls,patch.object(d.ai,"tick",side_effect=approve),patch.object(d,"send") as send:
                api=cls.return_value
                api.positions.return_value=[]
                api.pending.return_value=[]
                api.check.return_value=self.ins
                api.get.return_value=[dict(askPx=price,ts=time.time()*1000)]
                d.process(self.book,"BTC",end,("deepseek","ready"),dict(paused=False),trace)
                self.assertEqual(trace["approval"][0],"LONG")
                self.assertEqual(send.call_count,int(price=="100"))
                if send.called:
                    self.assertTrue(send.call_args.args[-1]["immediate"])
                else:
                    self.assertIsNotNone(self.row["plan"])
