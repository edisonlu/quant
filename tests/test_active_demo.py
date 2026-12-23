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
            saved=json.loads(self.path.read_text(encoding="utf8"))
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
                              pnl=pnl,fee=fee,balChg="999",
                              px="100" if i==0 else "101" if i==3 else ""))
        api.bills.return_value=bills+bills
        d.reconcile(self.book,"BTC",api)
        self.assertIsNotNone(self.row["tx"])
        self.tx["flat"]-=61000
        d.reconcile(self.book,"BTC",api)
        self.assertIsNone(self.row["tx"])
        self.assertAlmostEqual(self.book["events"][0]["mfe_pct"], 1.0)
        self.assertFalse(self.book["events"][0]["path_complete"])
        self.assertTrue(self.book["events"][0]["path_pending"])
        self.assertEqual(self.book["events"][0]["open_fill_ms"], now)
        self.assertEqual(self.book["events"][0]["close_fill_ms"], now)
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
                api.get.return_value=[dict(askPx=price,bidPx=price,last=price,ts=time.time()*1000)]
                d.process(self.book,"BTC",end,("deepseek","ready"),dict(paused=False),trace)
                self.assertEqual(trace["approval"][0],"LONG")
                self.assertEqual(send.call_count,int(price=="100"))
                if send.called:
                    self.assertTrue(send.call_args.args[-1]["immediate"])
                    self.assertTrue(send.call_args.args[-1]["quote"]["in_range"])
                else:
                    self.assertIsNotNone(self.row["plan"])
                    self.assertIn("等待复查", self.row["status"])

    def test_pending_plan_rechecks_quote_before_next_bar(self):
        end=int(time.time())-10
        self.plan.update(signal_ts=end-900,valid=end-900,ref=100)
        self.row.update(last=end,plan=self.plan,quote_at=0)
        with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"allowed"), \
                patch.object(d,"Demo") as cls,patch.object(d,"send") as send:
            api=cls.return_value
            api.get.return_value=[dict(askPx="100",bidPx="99.9",last="100",ts=time.time()*1000)]
            api.check.return_value=self.ins
            api.positions.return_value=[]
            api.pending.return_value=[]
            d.process(self.book,"BTC",end,("deepseek","ready",["env","m"]),
                      dict(paused=False,version=1))
            send.assert_called_once()
            self.assertFalse(send.call_args.args[-1]["immediate"])
            api.get.assert_called()

    def test_quote_interval_skips_repeat_check(self):
        end=int(time.time())-10
        self.plan.update(signal_ts=end-900,valid=end-900,ref=100)
        self.row.update(last=end,plan=self.plan,quote_at=time.time())
        with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"allowed"), \
                patch.object(d,"Demo") as cls,patch.object(d,"send") as send:
            api=cls.return_value
            d.process(self.book,"BTC",end,("deepseek","ready",["env","m"]),
                      dict(paused=False,version=1))
            api.get.assert_not_called()
            send.assert_not_called()

    def test_cancel_records_source(self):
        api=Mock(inst=self.api.inst,fingerprint="key")
        self.row.update(tx=self.tx,plan=None)
        self.tx.update(key="key",balance=400,seen={})
        b=self.tx["body"]
        self.tx.update(submitted=1_000, quote=dict(bid=99.9, ask=100.1), body=dict(b, px="100"))
        api.get.return_value=[dict(clOrdId=b["clOrdId"],instId=api.inst,ordId="",state="canceled",
                                   accFillSz="0",cancelSource="13",
                                   cancelSourceReason="Order canceled: FOK order was canceled due to incompletely filled.",
                                   cTime="1000",uTime="1120")]
        api.pending.return_value=False
        api.positions.return_value=[]
        d.reconcile(self.book,"BTC",api)
        self.assertIsNone(self.row["tx"])
        event=self.book["events"][0]
        self.assertEqual(event["action"],"撤单")
        self.assertIn("13", event["reason"])
        self.assertEqual(event["cancel_source"],"13")
        self.assertIn("FOK", event["cancel_reason"])
        self.assertEqual(event["cancel_ms"], 120)
        self.assertEqual(event["bid"], 99.9)
        self.assertEqual(event["ask"], 100.1)

    def test_path_stats_short(self):
        stats=d.path_stats(-1, 100, 97, 101, 96)
        self.assertAlmostEqual(stats["mfe_pct"], 4)
        self.assertAlmostEqual(stats["mae_pct"], 1)
        self.assertAlmostEqual(stats["realized_pct"], 3)
        self.assertAlmostEqual(stats["giveback_pct"], 1)
        self.assertAlmostEqual(stats["capture_pct"], 75)
        self.assertTrue(stats["path_complete"])

    def test_second_quote_can_abort_stale_entry(self):
        end=int(time.time())-10
        self.plan.update(signal_ts=end-900,valid=end-900,ref=100)
        self.row.update(last=end,plan=self.plan,quote_at=0)
        quotes=[
            [dict(askPx="100",bidPx="99.9",last="100",ts=time.time()*1000)],
            [dict(askPx="105",bidPx="104.9",last="105",ts=time.time()*1000)],
        ]
        with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"allowed"), \
                patch.object(d,"Demo") as cls,patch.object(d,"send") as send:
            api=cls.return_value
            api.get.side_effect=quotes
            api.check.return_value=self.ins
            api.positions.return_value=[]
            api.pending.return_value=[]
            d.process(self.book,"BTC",end,("deepseek","ready",["env","m"]),
                      dict(paused=False,version=1))
            send.assert_not_called()
            self.assertIsNotNone(self.row["plan"])
            self.assertIn("等待复查", self.row["status"])
            self.assertEqual(api.get.call_count, 2)

    def test_hold_extremes_excludes_post_close_bar(self):
        start, end = 960_000, 1_080_000
        bars=[(960_000, 102.0, 99.5), (1_020_000, 101.5, 100.0), (1_080_000, 135.0, 101.0)]
        with patch.object(d,"demo_bars",return_value=(bars, False)), patch.object(d,"demo_trades",return_value=([], True)):
            high, low, complete = d.hold_extremes("BTC-USDT-SWAP", start, end, 100.0, fills=[100.0,101.0])
        self.assertAlmostEqual(high, 102.0)
        self.assertAlmostEqual(low, 99.5)
        self.assertTrue(complete)
        stats=d.path_stats(1, 100.0, 101.0, high, low)
        self.assertAlmostEqual(stats["mfe_pct"], 2.0)
        self.assertAlmostEqual(stats["giveback_pct"], 1.0)

    def test_fill_prices_prevent_capture_over_100(self):
        high, low = d.seed_extremes(100.0, [100.0, 103.0], mark_high=101.0, mark_low=100.0)
        stats=d.path_stats(1, 100.0, 103.0, high, low, complete=True, net_pct=2.7)
        self.assertAlmostEqual(stats["mfe_pct"], 3.0)
        self.assertAlmostEqual(stats["realized_pct"], 3.0)
        self.assertAlmostEqual(stats["capture_pct"], 100.0)
        self.assertAlmostEqual(stats["giveback_pct"], 0.0)
        self.assertAlmostEqual(stats["net_pct"], 2.7)
        broken=d.path_stats(1, 100.0, 103.0, 101.0, 100.0, complete=True)
        self.assertFalse(broken["path_complete"])
        self.assertIsNone(broken["capture_pct"])
        self.assertIsNone(broken["giveback_pct"])
        summary=d.path_summary([
            dict(action="已平仓", path_complete=True, mfe_pct=3.0, mae_pct=0.2, capture_pct=100.0, realized_pct=3.0, net_pct=2.7),
            dict(action="已平仓", path_complete=False, mfe_pct=1.0, mae_pct=0.1, capture_pct=300.0, realized_pct=3.0, net_pct=2.7),
        ])
        self.assertEqual(summary["n"], 1)
        self.assertAlmostEqual(summary["capture_pct"], 100.0)

    def test_rounded_mfe_does_not_drop_full_capture(self):
        stats=d.path_stats(1, 300.0, 301.0, 301.0, 300.0, complete=True)
        self.assertTrue(stats["path_complete"])
        self.assertAlmostEqual(stats["mfe_pct"], 0.3333)
        self.assertAlmostEqual(stats["realized_pct"], 0.3333)
        self.assertAlmostEqual(stats["capture_pct"], 100.0)
        self.assertAlmostEqual(stats["giveback_pct"], 0.0)

    def test_missing_bars_mark_path_incomplete(self):
        start, end = 0, 180_000
        bars=[(0, 102.0, 99.0)]
        with patch.object(d,"demo_bars",return_value=(bars, False)), patch.object(d,"demo_trades",return_value=([], True)):
            high, low, complete = d.hold_extremes("BTC-USDT-SWAP", start, end, 100.0, fills=[100.0,101.0])
        self.assertFalse(complete)
        self.assertAlmostEqual(high, 102.0)

    def test_truncated_bar_pages_mark_path_incomplete(self):
        start, end = 960_000, 1_080_000
        bars=[(960_000, 102.0, 99.5), (1_020_000, 101.5, 100.0)]
        with patch.object(d,"demo_bars",return_value=(bars, True)), patch.object(d,"demo_trades",return_value=([], True)):
            _, _, complete = d.hold_extremes("BTC-USDT-SWAP", start, end, 100.0, fills=[100.0,101.0])
        self.assertFalse(complete)

    def test_second_quote_follows_final_occupancy_check(self):
        end=int(time.time())-10
        self.plan.update(signal_ts=end-900,valid=end-900,ref=100)
        self.row.update(last=end,plan=self.plan,quote_at=0)
        order=[]
        quotes=[
            [dict(askPx="100",bidPx="99.9",last="100",ts=time.time()*1000)],
            [dict(askPx="100",bidPx="99.9",last="100",ts=time.time()*1000)],
        ]
        with patch.object(d,"owner_credentials",return_value=self.raw),patch.object(d,"allowed"), \
                patch.object(d,"Demo") as cls,patch.object(d,"send") as send:
            api=cls.return_value
            def take_quote(*args, **kwargs):
                order.append("quote")
                return quotes.pop(0)
            def take_check():
                order.append("check")
                return self.ins
            def take_positions():
                order.append("positions")
                return []
            def take_pending():
                order.append("pending")
                return []
            api.get.side_effect=take_quote
            api.check.side_effect=take_check
            api.positions.side_effect=take_positions
            api.pending.side_effect=take_pending
            d.process(self.book,"BTC",end,("deepseek","ready",["env","m"]),
                      dict(paused=False,version=1))
            send.assert_called_once()
            self.assertEqual(order[:1], ["quote"])
            self.assertEqual(order[-1], "quote")
            self.assertLess(order.index("check"), len(order)-1)
            self.assertLess(max(i for i,x in enumerate(order) if x in ("positions","pending")), len(order)-1)
