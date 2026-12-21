import json
import tempfile
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch

from scripts import market_review as m


class ManualReview(unittest.TestCase):
    def setUp(self):
        self.t = datetime(2026,1,1,tzinfo=timezone.utc)
        self.rows = [[(int(self.t.timestamp())-900*(60-i))*1000,i+1,i+2,i+.5,i+1,0,0,0,"1"]
                     for i in range(60)]

    def test_only_closed(self):
        rows = self.rows+[[int(self.t.timestamp())*1000,100,200,50,150,0,0,0,"0"]]
        summary = m.summarize(rows,900,self.t)
        self.assertEqual(summary["close"],60)
        self.assertEqual(summary["trend"],"偏多")
        with self.assertRaises(ValueError):
            m.summarize(rows[1:],900,self.t)

    def test_distance(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"ledger.json"
            for q,stop in [(1,95),(-1,105)]:
                path.write_text(json.dumps(dict(asof=self.t.isoformat(),coins=dict(BTC=dict(qty=q,stop=stop)))))
                pos = m.position(path,"BTC",self.t,100)
                self.assertEqual(pos["state"],"持有多头" if q>0 else "持有空头")
                self.assertEqual(pos["stop_distance_pct"],5)
                self.assertNotIn("qty",pos)
                self.assertNotIn("stop",m.position(path,"BTC",self.t+timedelta(hours=2),100))
            path.write_text(json.dumps(dict(asof=self.t.isoformat(),coins=dict(BTC=dict(qty=0)))))
            self.assertEqual(m.position(path,"BTC",self.t,100)["state"],"无持仓")

    @patch("scripts.review_models.requests.post")
    @patch("scripts.market_review.market")
    def test_one_shot(self,market,post):
        market.return_value = {"15m":{"close":100}}
        message = dict(content=json.dumps({k:"示例" for k in m.FIELDS}))
        post.return_value.json.return_value = dict(choices=[dict(finish_reason="stop",message=message)])
        result = m.analyze("BTC",Path("no-ledger"),"deepseek",("","deepseek-flash","https://api.deepseek.com"),"test-key")
        post.assert_called_once()
        self.assertEqual(result["answer"]["position"],"示例")
        self.assertNotIn("test-key",json.dumps(result))
        self.assertEqual(result["d5"]["state"],"账本不可用")
