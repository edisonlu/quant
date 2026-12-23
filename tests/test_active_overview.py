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
