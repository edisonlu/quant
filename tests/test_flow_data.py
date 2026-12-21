import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from scripts import flow_data as f, flow_view as view


class FlowTests(unittest.TestCase):
    def test_lagged_oi(self):
        points = {t:100 for t in range(0,15000,300)}
        early = dict(points)
        early.pop(14700)
        at,oi = f.align_oi(dict(OKX=points,Binance=early,Bybit=points),14700)
        self.assertEqual((at,len(oi)),(14400,3))
        at,oi = f.align_oi(dict(OKX=points,Binance={}),14700)
        self.assertEqual((at,len(oi)),(14700,1))

    def test_closed_only(self):
        rows = [[i*300000,1,3] for i in range(48)] + [[14400000,999,0]]
        self.assertEqual(f.volumes(rows,14400)["15m"],dict(net=50,cvd=6))
        with self.assertRaises(KeyError):
            f.volumes(rows[1:],14400)

    def test_rates(self):
        rows = [dict(fundingTime=i*14400000,realizedRate=.0001) for i in range(201)]
        result = f.funding(rows,200*14400)
        self.assertEqual(result,dict(rate8h=.02,at=2880000,p30=50))

    def test_observed_before_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(f,"ROOT",root), patch.object(f,"DB",root/"flow.db"),patch.object(view.time,"time",return_value=8100):
                db = sqlite3.connect(f.DB)
                db.executescript("""
                    create table flow(coin,end,seen,body);
                    create table prices(coin,end,price);
                    insert into prices values('BTC',4500,101);
                    create table pod_fills(coin,ts_ns,action,strategy_id,price,pos_before);
                    insert into pod_fills values('BTC',900000000000,'OPEN_LONG','sample',100,0);
                    insert into pod_fills values('BTC',910000000000,'ADD_LONG','sample',100,1);
                """)
                for end in (600,900):
                    body = dict(end=end,oi={},spot={"1h":{"net":750-end}})
                    db.execute("insert into flow values(?,?,?,?)",("BTC",end,end+5,json.dumps(body)))
                db.commit()
                db.close()
                self.assertEqual(f.latest("BTC",900)["end"],600)
                self.assertIsNone(f.latest("BTC",1600))
                result = view.snapshot(f.DB)["regular"]
                self.assertEqual(result["recent"][0]["tags"],["现货同向"])
                self.assertEqual(result["rows"][0]["stats"][0]["mean"],1)
                self.assertEqual(result["rows"][0]["count"],1)
