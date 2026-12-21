"""Unit tests for Quant Lab V2 platform hub services."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from pathlib import Path
import tempfile
import unittest

from app import app
from fills_db import FillsDB
from web import platform_hub as hub


class PlatformHubTests(unittest.TestCase):
    def test_classify_regime_trend_up_and_down(self) -> None:
        up_candles = [
            {"o": 100 + i * 2.0, "h": 101 + i * 2.0, "l": 99.5 + i * 2.0, "c": 100.8 + i * 2.0, "ts_iso": f"2026-12-{i%28+1:02d}T00:00:00+00:00"}
            for i in range(45)
        ]
        res_up = hub.classify_regime_from_candles("BTC", up_candles)
        self.assertEqual(res_up["code"], "trend_up")
        self.assertEqual(res_up["label"], "强趋势多")

        dn_candles = [
            {"o": 200 - i * 2.0, "h": 200.5 - i * 2.0, "l": 199 - i * 2.0, "c": 199.2 - i * 2.0, "ts_iso": f"2026-12-{i%28+1:02d}T00:00:00+00:00"}
            for i in range(45)
        ]
        res_dn = hub.classify_regime_from_candles("ETH", dn_candles)
        self.assertEqual(res_dn["code"], "trend_down")
        self.assertEqual(res_dn["label"], "强趋势空")

    def test_classify_regime_range_and_insufficient(self) -> None:
        few = [{"o": 100, "h": 101, "l": 99, "c": 100}] * 10
        self.assertEqual(hub.classify_regime_from_candles("SOL", few)["code"], "unknown")

        chop = [
            {"o": 100 + (i % 2) * 0.5, "h": 101.0, "l": 99.0, "c": 100 + ((i % 2) * 0.8 - 0.4)}
            for i in range(45)
        ]
        res_chop = hub.classify_regime_from_candles("SOL", chop)
        self.assertIn(res_chop["code"], ("range_up", "range_down", "weak_trend"))

    def test_extract_pod_trigger_plan_fractal_and_open(self) -> None:
        flat_pod = {
            "side": "FLAT",
            "mark_price": 46400.0,
            "latest_eval": {"detail": "✗ 待破碎形 上47660.0/下43741.5 · ✗量0/40"},
        }
        plan = hub.extract_pod_trigger_plan(flat_pod)
        self.assertEqual(plan["setup_kind"], "碎形突破")
        self.assertEqual(plan["upper_trigger"], 47660.0)
        self.assertEqual(plan["lower_trigger"], 43741.5)
        self.assertIn("距上沿", plan["nearest_label"])

        dc_pod = {
            "side": "FLAT",
            "mark_price": 59.0,
            "latest_eval": {"detail": "DC=[52.9500,61.5400] | EMA=59.9"},
        }
        dc_plan = hub.extract_pod_trigger_plan(dc_pod)
        self.assertEqual(dc_plan["setup_kind"], "唐奇安突破")

        long_pod = {
            "side": "LONG",
            "mark_price": 60.0,
            "entry_price": 58.0,
            "sl_price": 57.0,
            "tp1_price": 63.0,
        }
        l_plan = hub.extract_pod_trigger_plan(long_pod)
        self.assertEqual(l_plan["setup_kind"], "持多中")
        self.assertIn("距止损", l_plan["nearest_label"])
        self.assertIn("距T1", l_plan["nearest_label"])

    def test_lifecycle_store_5_states_and_retired_note_required(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = hub.LifecycleStore(Path(tmp) / "test.db")
            with self.assertRaises(ValueError):
                store.upsert(1, "s1", "retired", "")
            saved = store.upsert(1, "s1", "retired", "震荡磨损")
            self.assertEqual(saved["status"], "retired")
            self.assertEqual(saved["label"], "已淘汰")
            m = store.list_map(1)
            self.assertEqual(m["s1"]["note"], "震荡磨损")
            self.assertEqual(store.derive_status(None, 1, 1), "sim")
            self.assertEqual(store.derive_status(None, 0, 0), "draft")
            self.assertEqual(store.derive_status("candidate", 0, 0), "candidate")

    def test_ai_audit_settlement_and_comparison(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            fills = FillsDB(db_path)
            fills.init_db()
            audit = hub.AIAuditStore(db_path)
            audit.record(
                {
                    "user_id": 1,
                    "pod_id": "p1",
                    "strategy_id": "st1",
                    "coin": "BTC",
                    "timeframe": "4H",
                    "signal_ts": "2026-12-10T00:00:00+00:00",
                    "signal_side": "LONG",
                    "signal_price": 45000.0,
                    "ai_decision": "APPROVE",
                    "ai_reason": "ok",
                    "ai_risk": "sl",
                }
            )
            audit.record(
                {
                    "user_id": 1,
                    "pod_id": "p2",
                    "strategy_id": "st1",
                    "coin": "ETH",
                    "timeframe": "4H",
                    "signal_ts": "2026-12-10T00:00:00+00:00",
                    "signal_side": "LONG",
                    "signal_price": 1500.0,
                    "ai_decision": "REJECT",
                    "ai_reason": "counter",
                    "ai_risk": "drop",
                }
            )
            fills.record_fill(
                {
                    "ts_utc": "2026-12-11T00:00:00+00:00",
                    "pod_id": "p1",
                    "coin": "BTC",
                    "action": "CLOSE_LONG",
                    "qty": 1.0,
                    "price": 46000.0,
                    "fee_usdt": 1.0,
                    "realized_pnl_usdt": 21.0,
                    "trade_id": "t1",
                }
            )
            fills.record_fill(
                {
                    "ts_utc": "2026-12-11T01:00:00+00:00",
                    "pod_id": "p2",
                    "coin": "ETH",
                    "action": "CLOSE_LONG",
                    "qty": 1.0,
                    "price": 1450.0,
                    "fee_usdt": 1.0,
                    "realized_pnl_usdt": -9.0,
                    "trade_id": "t2",
                }
            )
            settled_n = audit.settle_from_fills(1, fills)
            self.assertEqual(settled_n, 2)
            cmp = audit.comparison_summary(1)
            self.assertEqual(cmp["raw"]["trades"], 2)
            self.assertEqual(cmp["filtered"]["trades"], 1)
            self.assertEqual(cmp["raw"]["net_pnl_usdt"], 10.0)
            self.assertEqual(cmp["filtered"]["net_pnl_usdt"], 20.0)
            self.assertEqual(cmp["delta"]["net_pnl_usdt"], 10.0)

    def test_diagnostics_and_today_pnl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "test.db"
            fills = FillsDB(db_path)
            now_iso = datetime.now(timezone.utc).isoformat()
            fills.record_fill(
                {
                    "ts_utc": now_iso,
                    "pod_id": "p1",
                    "strategy_id": "s1",
                    "coin": "SOL",
                    "action": "CLOSE_LONG",
                    "qty": 1.0,
                    "price": 60.0,
                    "fee_usdt": 0.5,
                    "realized_pnl_usdt": 5.5,
                    "trade_id": "today_1",
                }
            )
            fills.record_fill(
                {
                    "ts_utc": now_iso,
                    "pod_id": "p_old",
                    "strategy_id": "s_old",
                    "coin": "ETH",
                    "action": "CLOSE_LONG",
                    "qty": 1.0,
                    "price": 1500.0,
                    "fee_usdt": 1.0,
                    "realized_pnl_usdt": -19.0,
                    "trade_id": "old_1",
                }
            )
            self.assertEqual(hub.compute_today_realized_pnl(fills, ["p1"]), 5.0)
            pm = {"p1": {"name": "SOL 趋势", "strategy_id": "s1", "coin": "SOL"}}
            diag_all = hub.build_diagnostics(fills, pm, Path(tmp))
            self.assertEqual(diag_all["live"]["closing_trades"], 2)
            self.assertEqual(diag_all["live"]["net_pnl_usdt"], -15.0)
            diag_act = hub.build_diagnostics(fills, pm, Path(tmp), active_pod_ids={"p1"})
            self.assertEqual(diag_act["live"]["closing_trades"], 1)
            self.assertEqual(diag_act["live"]["net_pnl_usdt"], 5.0)

    def test_match_offline_for_strategy(self) -> None:
        offline = {
            "has_offline": True,
            "summary": [
                {"strategy": "fractal4h", "coin": "BTC", "n": 10, "net": 50.0, "fees": 2.0, "mfe": 4.0, "mae": -1.0, "capture": 65.0},
                {"strategy": "fractal4h", "coin": "ETH", "n": 10, "net": 30.0, "fees": 1.5, "mfe": 3.0, "mae": -1.2, "capture": 55.0},
            ],
            "regime": [
                {"strategy": "fractal4h", "coin": "BTC", "trend": "trend", "volatility": "high", "n": 5, "net": 40.0},
            ],
        }
        m = hub.match_offline_for_strategy("cust_u1_abc", "BTC · 4H · 鳄鱼碎形 P2", offline)
        self.assertIsNotNone(m)
        self.assertEqual(m["samples"], 20)
        self.assertEqual(m["net"], 80.0)
        self.assertEqual(m["mfe"], 3.5)
        self.assertEqual(m["capture"], 60.0)
        self.assertIsNone(hub.match_offline_for_strategy("unknown_id", "未知策略", offline))

    def test_platform_routes_registered(self) -> None:
        from web.routers import platform as pr
        paths = {getattr(r, "path", "") for r in pr.router.routes}
        paths.update(app.openapi().get("paths", {}).keys())
        for path in (
            "/api/platform/regimes",
            "/api/strategies/lifecycle",
            "/api/strategies/lifecycle/{strategy_id}",
            "/api/research/diagnostics",
            "/api/ai/audit",
            "/api/ai/audit/evaluate",
            "/api/ai/diagnose",
        ):
            self.assertIn(path, paths, path)


if __name__ == "__main__":
    unittest.main()
