import unittest

from web import active_overview as ov


class OverviewTests(unittest.TestCase):
    def book(self):
        return dict(
            heartbeat=1_798_020_000,
            slots=3,
            events=[
                dict(coin="ETH", at=1_798_010_100, action="委托", reason="OKX 模拟 · abc", signal_ts=100),
                dict(coin="ETH", at=1_797_979_540, action="SHORT", reason="扫高回落", risk="防反抽"),
                dict(coin="BNB", at=1_798_015_000, action="已平仓", delta=-0.86, signal_ts=90),
                dict(coin="SOL", at=1_797_900_000, action="已平仓", delta=-0.97, signal_ts=80),
            ],
            coins=dict(
                ETH=dict(cash=399.64, price=1520.0, fees=-0.03, funding=0.004,
                         pos=dict(entry=1555.69, side=-1, qty=0.015, stop=1585.99, t1=1508.87, t2=1462.6, partial=True),
                         tx=dict(balance=400.0, tier="trial", side=-1, entry=1555.69, start=1_797_979_537_000,
                                 ct="0.1", body=dict(sz="0.3"), signal_ts=100, stop=1585.99, t1=1508.87, t2=1462.6,
                                 key="secret", seen={"1": "0.3"})),
                LINK=dict(cash=400.0, plan=dict(side=-1, low=8.01, high=8.08), quote=dict(bid=7.92, ask=7.93)),
                SOL=dict(cash=399.03),
            ),
        )

    def test_hides_tx_and_splits_pnl(self):
        book = ov.enrich_book(self.book(), now=1_798_020_000)
        eth = book["coins"]["ETH"]
        self.assertNotIn("tx", eth)
        self.assertTrue(eth["reserved"])
        self.assertEqual(eth["trade"]["tier"], "trial")
        self.assertEqual(eth["trade"]["initial_qty"], 0.03)
        self.assertEqual(eth["trade"]["entry_reason"], "扫高回落")
        self.assertNotIn("key", eth["trade"])
        self.assertAlmostEqual(eth["trade_pnl"]["floating"], 0.53535)
        self.assertAlmostEqual(eth["trade_pnl"]["realized"], -0.36)
        self.assertAlmostEqual(eth["coin_pnl"], 0.17535)
        self.assertEqual(book["overview"]["closed_today"], 1)
        self.assertAlmostEqual(book["overview"]["realized_today"], -0.86)
        self.assertAlmostEqual(book["overview"]["equity"], 1200 + eth["coin_pnl"] + book["coins"]["SOL"]["coin_pnl"])
        self.assertEqual(book["coins"]["LINK"]["price_kind"], "quote")
        self.assertFalse(book["overview"]["history_partial"])

    def test_beijing_day_boundary(self):
        # 2026-12-23 00:30 Beijing is still 2026-12-22 UTC.
        start = ov.beijing_day_start(1_798_041_000)
        self.assertEqual(start, 1_797_955_200)
        self.assertEqual(ov.beijing_day_start(1_798_041_000), 1_797_955_200)

    def test_trade_records_group_one_round_trip(self):
        book = dict(
            heartbeat=2000,
            events=[
                dict(coin="BNB", at=1600, action="已平仓", delta=-0.86, signal_ts=90, mfe_pct=0.2, path_complete=False),
                dict(coin="BNB", at=1500, action="平仓成交", fill="456.8", contracts="1", signal_ts=90),
                dict(coin="BNB", at=1100, action="开多", fill="463.5", contracts="1", signal_ts=90),
                dict(coin="BNB", at=1000, action="LONG", reason="放量突破", signal_ts=90, setup=dict(kind="breakout")),
                dict(coin="ETH", at=1200, action="开空", fill="1555.69", contracts="0.3", signal_ts=100),
                dict(coin="ETH", at=1190, action="SHORT", reason="扫高回落", signal_ts=100, setup=dict(kind="sweep")),
            ],
            coins=dict(
                ETH=dict(cash=399.64, price=1520.0,
                         pos=dict(entry=1555.69, side=-1, qty=0.015),
                         trade=dict(signal_ts=100, tier="trial", entry_reason="扫高回落"),
                         trade_pnl=dict(combined=1.17)),
            ),
        )
        trades = ov.trade_records(book, now=2000)
        self.assertEqual(len(trades), 2)
        eth = next(t for t in trades if t["coin"]=="ETH")
        bnb = next(t for t in trades if t["coin"]=="BNB")
        self.assertEqual(eth["status"], "持仓中")
        self.assertEqual(eth["exit_reason"], "持仓中")
        self.assertAlmostEqual(eth["pnl"], 1.17)
        self.assertEqual(bnb["status"], "已平仓")
        self.assertEqual(bnb["exit_reason"], "待核实")
        self.assertEqual(bnb["kind"], "breakout")
        self.assertAlmostEqual(bnb["exit"], 456.8)
        stats = ov.execution_stats(dict(book, trades=trades))
        self.assertEqual(stats["closed"], 1)
        self.assertEqual(stats["kinds"][0]["kind"], "breakout")


class TraderUiTests(unittest.TestCase):
    def test_cross_day_split_and_execution_rate(self):
        now=1798020000
        start=ov.beijing_day_start(now)
        def event(at, action, **fields):
            return dict(at=at,action=action,coin="ETH",signal_ts=start-1800,**fields)
        events=[event(start+180,"已平仓",delta=4.3),
                event(start+160,"平仓成交",delta=3.9,fee=-.1,fill="105",contracts="2"),
                event(start+120,"资金费",delta=.6),
                event(start-10,"开多",delta=-.1,fee=-.1,contracts="1",fill="100"),
                event(start-11,"开多",delta=-.1,fee=-.1,contracts="1",fill="102"),
                event(start-12,"委托")]
        b=ov.enrich_book(dict(events=events,coins={}),now)
        self.assertAlmostEqual(b["overview"]["realized_today"],4.5)
        self.assertEqual(b["today"]["fills"],0)
        self.assertEqual(b["execution"]["fill_rate"],100)
        self.assertEqual(b["trades"][0]["entry"],101)

    def test_delayed_plan_and_partial(self):
        now=1798020000
        stamp=now-4600
        events=[dict(action=a,coin="SOL",signal_ts=stamp,at=now-i,delta=d)
                for i,(a,d) in enumerate([("平仓成交",.4),("开空",-.02),("开空",-.01),("委托",0)])]
        events.append(dict(coin="SOL",action="SHORT",at=stamp+10,plan=dict(signal_ts=stamp),reason="反转"))
        b=ov.enrich_book(dict(events=events,coins={}),now)
        self.assertEqual(b["today"]["fills"],1)
        self.assertAlmostEqual(b["overview"]["realized_today"],.37)
        self.assertEqual(b["trades"][0]["entry_reason"],"反转")

    def test_alert_and_reservation(self):
        row=dict(cash=400,tx=dict(signal_ts=12),status="警告 · 未确认交易所止损，请立即核对")
        b=ov.enrich_book(dict(events=[],coins={"BTC":row}),1000)
        self.assertEqual(b["overview"]["occupied"],1)
        self.assertEqual(b["overview"]["positions"],0)
        self.assertEqual(b["activity"]["entries"][0]["kind"],"alert")
