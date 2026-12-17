import tempfile
import unittest
from pathlib import Path

from fills_db import FillsDB


class DeskUpgradesTests(unittest.TestCase):
    def _seed_sample_db(self, db: FillsDB) -> None:
        # Pod A: open long at 10:00, partial TP win at 14:30 (4.5h), final close loss at 22:00 (12h)
        rows = [
            dict(
                ts_utc="2026-12-16T10:00:00+00:00",
                pod_id="pod_a",
                coin="BTC",
                instrument_id="BTC-USDT-SWAP.OKX",
                side="BUY",
                action="OPEN_LONG",
                qty=1.0,
                price=50000.0,
                notional_usdt=500.0,
                fee_usdt=0.25,
                realized_pnl_usdt=None,
                net_pnl_usdt=None,
                pos_before=0.0,
                pos_after=1.0,
                trade_id="t1",
            ),
            dict(
                ts_utc="2026-12-16T14:30:00+00:00",
                pod_id="pod_a",
                coin="BTC",
                instrument_id="BTC-USDT-SWAP.OKX",
                side="SELL",
                action="REDUCE_LONG",
                qty=0.5,
                price=51000.0,
                notional_usdt=255.0,
                fee_usdt=0.12,
                realized_pnl_usdt=5.0,
                net_pnl_usdt=4.88,
                pos_before=1.0,
                pos_after=0.5,
                trade_id="t2",
            ),
            dict(
                ts_utc="2026-12-16T16:00:00+00:00",
                pod_id="pod_a",
                coin="BTC",
                instrument_id="BTC-USDT-SWAP.OKX",
                side="FUNDING",
                action="FUNDING",
                qty=0.0,
                price=0.0,
                notional_usdt=0.0,
                fee_usdt=0.0,
                realized_pnl_usdt=-0.10,
                net_pnl_usdt=-0.10,
                pos_before=0.5,
                pos_after=0.5,
                trade_id="f1",
            ),
            dict(
                ts_utc="2026-12-16T22:00:00+00:00",
                pod_id="pod_a",
                coin="BTC",
                instrument_id="BTC-USDT-SWAP.OKX",
                side="SELL",
                action="CLOSE_LONG",
                qty=0.5,
                price=49000.0,
                notional_usdt=245.0,
                fee_usdt=0.12,
                realized_pnl_usdt=-5.0,
                net_pnl_usdt=-5.12,
                pos_before=0.5,
                pos_after=0.0,
                trade_id="t3",
            ),
        ]
        for r in rows:
            db.record_fill(r)

    def test_hold_duration_and_outcome_filters(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = FillsDB(Path(tmp) / "fills.db")
            self._seed_sample_db(db)

            all_res = db.query_fills(group_orders=True)
            by_tid = {f["trade_id"]: f for f in all_res["fills"]}
            self.assertIsNone(by_tid["t1"]["hold_hours"])
            self.assertIsNone(by_tid["f1"]["hold_hours"])
            self.assertAlmostEqual(by_tid["t2"]["hold_hours"], 4.5)
            self.assertAlmostEqual(by_tid["t3"]["hold_hours"], 12.0)

            win_res = db.query_fills(outcome="win", group_orders=True)
            self.assertEqual([f["trade_id"] for f in win_res["fills"]], ["t2"])
            self.assertEqual(win_res["total"], 1)

            loss_res = db.query_fills(outcome="loss", group_orders=True)
            self.assertEqual(
                {f["trade_id"] for f in loss_res["fills"]},
                {"t3", "f1"},
            )
            self.assertEqual(loss_res["total"], 2)

            # Raw ungrouped path supports outcome filter too
            raw_win = db.query_fills(outcome="win", group_orders=False)
            self.assertEqual([f["trade_id"] for f in raw_win["fills"]], ["t2"])

    def test_portfolio_curve_and_downsampling(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            db = FillsDB(Path(tmp) / "fills.db")
            self._seed_sample_db(db)

            curve = db.portfolio_curve(
                pod_ids=["pod_a"],
                initial_capital_usdt=1000.0,
                live_equity_usdt=1002.5,
            )
            pts = curve["points"]
            self.assertEqual(pts[0], {"ts": "起始", "pnl": 0.0, "eq": 1000.0})
            self.assertEqual(pts[-1], {"ts": "当前", "pnl": 2.5, "eq": 1002.5})
            # Cumulative sequence: 0 -> -0.25 (open fee) -> +4.63 (partial win) -> +4.53 (funding) -> -0.59 (close loss)
            self.assertAlmostEqual(pts[1]["pnl"], -0.25)
            self.assertAlmostEqual(pts[2]["pnl"], 4.63)
            self.assertAlmostEqual(pts[3]["pnl"], 4.53)
            self.assertAlmostEqual(pts[4]["pnl"], -0.59)
            self.assertAlmostEqual(curve["peak_pnl_usdt"], 4.63)

            # Verify peak & trough preservation under aggressive downsampling
            for idx in range(25):
                pnl_val = 20.0 if idx == 10 else (-15.0 if idx == 18 else 0.5)
                db.record_fill(
                    dict(
                        ts_utc=f"2026-12-17T{idx:02d}:00:00+00:00",
                        pod_id="pod_b",
                        coin="ETH",
                        instrument_id="ETH-USDT-SWAP.OKX",
                        side="SELL",
                        action="CLOSE_LONG",
                        qty=1.0,
                        price=3000.0,
                        notional_usdt=300.0,
                        fee_usdt=0.0,
                        realized_pnl_usdt=pnl_val,
                        net_pnl_usdt=pnl_val,
                        pos_before=1.0,
                        pos_after=0.0,
                        trade_id=f"b_{idx}",
                    )
                )
            ds = db.portfolio_curve(
                pod_ids=["pod_b"],
                initial_capital_usdt=400.0,
                live_equity_usdt=416.5,
                max_points=8,
            )
            self.assertLessEqual(len(ds["points"]), 10)
            pnls = [p["pnl"] for p in ds["points"]]
            self.assertIn(ds["peak_pnl_usdt"], pnls)


if __name__ == "__main__":
    unittest.main()
