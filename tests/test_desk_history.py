from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from web.desk_history import archive


class DeskHistoryTest(TestCase):
    def test_rotation_duplicates_and_missing_bills(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.db"
            def bill(i, action, amount):
                return dict(coin="ETH", reason=f"OKX 账单 {i}", action=action, delta=amount, at=10)
            book = dict(coins={"ETH": {"cash": 402}}, events=[
                bill(1, "开多", -1), bill(2, "平仓成交", 3), bill(3, "已平仓", 2)])
            self.assertEqual(archive(path, book), [dict(at=10, pnl=2)])
            book["events"] = [bill(2, "平仓成交", 3), bill(4, "资金费", -1)]
            self.assertIsNone(archive(path, book))
            book["coins"]["ETH"]["cash"] = 401
            self.assertEqual(archive(path, book), [dict(at=10, pnl=1)])

    def test_performance_keeps_partial_fees_and_closes_once(self):
        from web.desk_history import performance
        import sqlite3
        from contextlib import closing
        with TemporaryDirectory() as tmp:
            fills = Path(tmp) / "regular.db"
            ai = Path(tmp) / "ai.db"
            with closing(sqlite3.connect(fills)) as db, db:
                db.execute("""CREATE TABLE pod_fills(id INTEGER PRIMARY KEY, ts_utc, pod_id, coin,
                    action,pos_before,pos_after,realized_pnl_usdt,fee_usdt,net_pnl_usdt)""")
                for pod,name,qty,end,gross in [("p","OPEN_LONG",0,3,0),("p","REDUCE_LONG",3,1,2),
                        ("p","CLOSE_LONG",1,0,5),("__okx_funding__","FUNDING",0,0,-7)]:
                    db.execute("INSERT INTO pod_fills VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                               ("2026-12-25T14:00:00Z",pod,"BTC",name,qty,end,gross,.1,gross-.1))
            events = [dict(coin="ETH", action=action,reason="OKX 账单 "+str(i),at=100+i,
                           contracts=str(qty),delta=delta,signal_ts=20)
                      for i,(action,qty,delta) in enumerate([("开空",.3,-.1),("平仓成交",.2,1),
                                                          ("资金费",0,-.5),("平仓成交",.1,3)])]
            archive(ai,dict(events=events),False)
            rows=performance(fills,["p"],ai)
            self.assertEqual([r["closed"] for r in rows if "closed" in r],[3.4,6.7])
            self.assertAlmostEqual(sum(r["delta"] for r in rows),10.1)
            self.assertEqual(performance(fills,[]),[])
