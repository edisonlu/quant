import unittest
from unittest.mock import patch
import pandas as pd
from scripts import d5_review as review


class ReviewTests(unittest.TestCase):
    def test_snapshot_ignores_future(self):
        t = pd.date_range("2026-01-01", periods=122, tz="UTC")
        c = pd.Series(range(1,123),index=t)
        df = pd.DataFrame(dict(high=c+1,low=c-1,close=c))
        a = review.packet("SOL",df,t[-2])
        df.iloc[-1] = 1
        self.assertEqual(review.packet("SOL",df,t[-2]),a)
        self.assertEqual(a["vote"],1)

    def test_round_trip_and_missing_model(self):
        active = dict(base=410,execution="t",offset=1,packet=dict(vote=-1),
                      rule=dict(decision="SKIP"))
        state = dict(active=dict(BTC=active),closed=[])
        s = dict(qty=-1,equity=408,fills=[{},dict(time="t",delta=-1)])
        ledger = dict(coins=dict(BTC=s))
        review.settle(state,ledger)
        self.assertFalse(state["closed"])
        s.update(qty=0,equity=403)
        s["fills"].extend([dict(time="u",delta=-1),dict(time="v",delta=2)])
        review.settle(state,ledger)
        review.settle(state,ledger)
        totals = review.totals(state["closed"])
        self.assertEqual(totals["n"],1)
        self.assertEqual(totals["pnl"],-7)
        self.assertEqual(totals["rule"]["pnl"],0)
        self.assertEqual(totals["ai"]["n"],0)

    @patch("scripts.d5_review.requests.post")
    def test_model_contract(self,post):
        part = dict(type="output_text",text='{"decision":"ACCEPT","risk":"R","reason":"A"}')
        post.return_value.json.return_value = dict(status="completed",model="stub",output=[dict(content=[part])])
        self.assertEqual(review.judge({"symbol":"BTC"},"test")["decision"],"ACCEPT")
        part["text"] = part["text"].replace("ACCEPT","BUY")
        with self.assertRaises(ValueError):
            review.judge({"symbol":"BTC"},"test")

    def test_paired_baseline(self):
        rows = [dict(pnl=3,ai=dict(decision="ACCEPT")),dict(pnl=-5,ai=dict(decision="SKIP")),dict(pnl=9)]
        self.assertEqual(review.totals(rows)["ai"],dict(n=2,accepted=1,pnl=3,baseline=-2))
