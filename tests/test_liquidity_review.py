import unittest
from scripts.liquidity_study import split_records


class SnapshotTests(unittest.TestCase):
    def test_renumbered_redacted_records(self):
        old = dict(symbol="BTC",dir="SHORT",closeMs=1,tradeKey="trade",qty=2,
                   entryPrice=5,exitPrice=4,openTime="2026-01-01",netPnl=2)
        new = dict(symbol="BTC",dir="SHORT",closeMs=1,tradeKey="seq",netPnl=2)
        other = dict(new,closeMs=2)
        def snap(*rows):
            return {"account":{"closedTrades":rows}}
        self.assertEqual(split_records([snap(old),snap(new,other)]),([old],[other]))
        with self.assertRaises(ValueError):
            split_records([snap(old,new)])
