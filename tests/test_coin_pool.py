import unittest
from unittest.mock import patch
from scripts import active_demo as demo, active_paper as paper, coin_pool as pool


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.book = paper.initial()
        self.rows = self.book["coins"]
        self.btc = self.rows["BTC"]
        self.btc.update(cash=350., day=1, calls=12)
        demo.expand(self.book)

    def test_expansion(self):
        demo.expand(self.book)
        self.assertEqual(len(self.rows), 10)
        self.assertIs(self.btc, self.rows["BTC"])
        self.assertEqual(pool.used(self.book,1),12)
        self.assertEqual(pool.used(self.book,2),0)
        self.assertEqual(len(paper.initial()["coins"]),3)

    def test_limits(self):
        self.btc.update(tx={"pending": True})
        self.rows["ADA"].update(pos={"qty":1})
        self.assertEqual(pool.capacity(self.book),350)
        self.rows["XRP"].update(tx={"pending":True})
        self.assertEqual(pool.capacity(self.book),0)
        self.assertEqual(set(demo.scan_order(self.book,900)[:3]),{"BTC","ADA","XRP"})

    def test_disabled_reconcile(self):
        self.btc.update(tx={"pending":True})
        with patch.object(pool,"enabled",return_value=["ETH"]), patch.object(demo,"owner_credentials"), patch.object(demo,"Demo"), patch.object(demo,"reconcile") as rec:
            demo.process(self.book,"BTC",900,None,None)
            rec.assert_called_once()
            demo.process(self.book,"ADA",900,None,None)
            self.assertEqual(self.rows["ADA"]["last"],900)

    def test_validation(self):
        for coins in ([], ["XYZ"], "BTC"):
            with self.assertRaises(ValueError):
                pool.validate(coins)
        self.assertEqual(pool.validate(["ETH","ETH"]),["ETH"])
        q=dict(bidPx="1",askPx="1.0009",last="1",volCcy24h="10000000")
        self.assertTrue(pool.ready(q))
        for override in (dict(askPx="1.002"),dict(volCcy24h="9999999"),dict(last="nan")):
            self.assertFalse(pool.ready(dict(q,**override)))
