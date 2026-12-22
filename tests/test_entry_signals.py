from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import patch
from scripts import entry_signals as s, market_review as m, active_paper as a


class Signals(TestCase):
    def setUp(self):
        self.t = 86400
        self.f = dict(asof="t",open=100,low=99,high=102,close=101,previous=100,ma20=99.5,
                      support=97,resistance=100.5,trend="偏多",volume_ratio=1.5,structure="交错",
                      oi={"pct1h":1},sweep_low=False,sweep_high=False)
        self.frames = {"15m":self.f,"1H":dict(trend="偏多",atr_pct=1,vwap24=99),
                       "4H":dict(trend="分歧"),"1Dutc":dict(trend="偏空")}

    def test_levels_exclude_signal_and_open_candles(self):
        rows = [[(self.t-900*i)*1000,99,100,98,99,0,10,0,"1"] for i in range(60,0,-1)]
        rows[-1][1:7] = [99,104,97,101,0,20]
        rows.append([self.t*1000,1,999,1,900,0,10000,0,"0"])
        f=m.summarize(rows,900,datetime.fromtimestamp(self.t,timezone.utc))
        self.assertEqual((f["support"],f["resistance"],f["volume_ratio"]),(98,100,2))
        self.assertTrue(f["sweep_low"])
        self.assertEqual(f["volume"],20)
        rows[-2][6]="NaN"
        with self.assertRaises(ValueError):
            m.summarize(rows,900,datetime.fromtimestamp(self.t,timezone.utc))

    def test_interest_asof(self):
        rows = [[(self.t-x)*1000,v] for x,v in [(-300,500),(0,110),(900,100),(3600,125),(14400,88)]]
        oi=m.oi_changes(rows,self.t)
        self.assertEqual((oi["pct15m"],oi["pct1h"],oi["pct4h"]),(10,-12,25))
        with self.assertRaises(ValueError):
            m.oi_changes(rows[1:],self.t+600)
        with self.assertRaises(KeyError):
            m.oi_changes(rows[:-1],self.t)

    def test_breakout_pullback_and_advisory_4h(self):
        self.assertEqual(s.candidate(self.frames)["kind"],"breakout")
        self.f.update(volume_ratio=1.49,low=99.7)
        self.assertIsNone(s.candidate(self.frames))
        self.f.update(low=99,resistance=103)
        self.assertEqual(s.candidate(self.frames)["kind"],"pullback")
        self.frames["4H"]["trend"]="偏空"
        self.assertEqual(s.candidate(self.frames)["kind"],"pullback")
        self.assertTrue(s.conflict_4h(self.frames,1))

    def test_sweep_and_conflict(self):
        self.f.update(low=96,sweep_low=True,trend="分歧")
        self.assertEqual(s.candidate(self.frames)["side"],1)
        self.f.update(sweep_high=True)
        self.assertIsNone(s.candidate(self.frames))
        self.f.update(sweep_low=False,low=99,open=101,close=100)
        self.frames["1H"]["trend"]="分歧"
        self.assertEqual(s.candidate(self.frames),dict(kind="sweep",side=-1,level=100.5))
        self.f.update(trend="偏空",close=96,low=95,sweep_high=False)
        self.frames["1H"]["trend"]="偏空"
        self.assertEqual(s.candidate(self.frames)["kind"],"breakout")

    def test_model_cannot_expand_range(self):
        bands=s.options(dict(level=94,side=1),100,2)
        self.assertEqual(list(bands),["CLOSE"])
        for decision,choice in [("LONG","LEVEL"),("SHORT","CLOSE"),("WAIT","LEVEL"),("LONG","NONE")]:
            with self.assertRaises(ValueError):
                s.check_answer(dict(decision=decision,entry=choice),"LONG",bands)

    def test_watch_and_cooldown(self):
        book=a.initial()
        row=book["coins"]["BTC"]
        cfg=("deepseek","ready",("","m",""),"dummy")
        switch=dict(paused=False,version=2)
        with patch.object(a,"write"),patch.object(a,"control",return_value=switch), \
             patch.object(m,"market",return_value=self.frames),patch.object(a.time,"time") as now, \
             patch.object(a.review_models,"structured") as ask:
            def scan(i):
                now.return_value=self.t+i*900+15
                a.tick(book,"BTC",self.t+i*900,cfg,switch)
            ask.return_value=dict(decision="WAIT",reason="r",risk="r",entry="NONE")
            scan(0)
            self.assertEqual(row["watch"]["level"],100.5)
            self.f.update(low=100.6,open=100.7)
            for i in range(1,5):
                scan(i)
            self.assertEqual(ask.call_count,1)
            self.f.update(low=100.4)
            ask.return_value=dict(decision="LONG",reason="r",risk="r",entry="LEVEL")
            scan(5)
            self.assertEqual(ask.call_count,2)
            self.assertEqual(row["setup"]["kind"],"retest")
            self.assertEqual(row["plan"]["ref"],100.5)
            self.assertIsNone(row["watch"])

    def test_missing_oi_or_expired_watch(self):
        book=a.initial()
        row=book["coins"]["BTC"]
        row.update(last=self.t-900,watch=dict(version=1,model="m",provider="deepseek",expiry=self.t))
        self.f["oi"]=None
        with patch.object(m,"market",return_value=self.frames),patch.object(a.review_models,"structured") as ask:
            a.tick(book,"BTC",self.t,("deepseek","ready",("","m",""),"dummy"),dict(paused=False,version=1))
            ask.assert_not_called()
            self.assertIsNone(row["watch"])
            self.assertIsNone(row["plan"])


    def test_demo_v2_retest(self):
        cfg=("deepseek","ready",("","m",""),"dummy")
        switch=dict(paused=False,version=2)
        for decision in ["WAIT","TRIAL","LONG","SKIP"]:
            book=a.initial()
            row=book["coins"]["BTC"]
            with patch.object(a,"write"),patch.object(a,"control",return_value=switch),patch.object(
                    m,"market",return_value=self.frames),patch.object(a.time,"time") as now,patch.object(
                    a.review_models,"structured") as ask:
                now.return_value=self.t+15
                ask.return_value=dict(decision="WAIT",entry="NONE",reason="w",risk="r")
                a.tick(book,"BTC",self.t,cfg,switch,demo_v2=True)
                self.assertEqual(row["watch"]["expiry"],self.t+7200)
                row["calls"]=11
                self.f.update(low=100.4)
                ask.return_value=dict(decision=decision,entry="CLOSE" if decision in ("TRIAL","LONG") else "NONE",
                                      reason="x",risk="r")
                now.return_value+=900
                a.tick(book,"BTC",self.t+900,cfg,switch,demo_v2=True)
                self.assertEqual(row["calls"],12)
                self.assertNotIn("WAIT",ask.call_args.args[4]["decision"]["enum"])
                self.assertIsNone(row["watch"])
                if decision in ("WAIT","SKIP"):
                    self.assertEqual(row["status"],"SKIP")
                    self.assertIsNone(row["plan"])
                    now.return_value+=900
                    a.tick(book,"BTC",self.t+1800,cfg,switch,demo_v2=True)
                    self.assertEqual(ask.call_count,2)
                else:
                    self.assertEqual(row["plan"]["valid"],self.t+900)
                    self.assertEqual(row["plan"]["tier"],"trial" if decision=="TRIAL" else "standard")
