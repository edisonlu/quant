"""Unit tests for Quant Lab V2 platform hub services."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from pathlib import Path
import tempfile
import unittest
import time
from types import SimpleNamespace
from unittest.mock import patch
from web import shadow_review as shadow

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

    def test_auto_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = FillsDB(Path(tmp) / "shadow.db")
            pods = {"p": SimpleNamespace(coins=["BTC"], timeframe="4H", strategy_id="cust_a")}
            now = time.time() - 5
            def fill(i, action, delta, offset, pid="p"):
                ts = now + offset
                db.record_fill(dict(pod_id=pid, strategy_id="PerpRuleTPSL", action=action,
                    coin="BTC", ts_ns=int(ts*1e9), ts_utc=datetime.fromtimestamp(ts,timezone.utc).isoformat(),
                    price=100, trade_id=str(i), qty=1, fee_usdt=0 if action=="FUNDING" else 1,
                    realized_pnl_usdt=delta))
            fill(1,"OPEN_LONG",0,0)
            bars = [dict(ts_ms=int(now*1000)-14400000*i, o=i,h=i+1,l=i-1,c=i)
                    for i in range(80,-1,-1)]
            with patch.object(shadow.time,"time",return_value=now-1):
                shadow.toggle(db,1,True)
            with patch.object(shadow,"credentials",return_value=(("","",""),"test")), \
                 patch.object(hub,"_fetch_closed_4h_candles",return_value=bars), \
                 patch.object(shadow.review_models,"structured",
                    return_value=dict(decision="ACCEPT",model="test",reason="ok",risk="x")) as model:
                shadow.scan(db,1,pods)
                shadow.scan(db,1,pods)
                self.assertEqual(model.call_count,1)
                self.assertEqual(model.call_args.args[0]["bars_4h"][-1]["c"],1)
            fill(2,"ADD_LONG",0,1)
            fill(3,"REDUCE_LONG",6,6)
            self.assertEqual(shadow.scorecard(db,1)["summary"]["settled_records"],0)
            fill(4,"CLOSE_LONG",8,7)
            self.assertEqual(shadow.scorecard(db,1)["summary"]["raw"]["net_pnl_usdt"],10)
            fill(5,"FUNDING",-3,2,"__okx_funding__")
            summary=shadow.scorecard(db,1)["summary"]
            self.assertEqual(summary["raw"]["net_pnl_usdt"],7)
            self.assertEqual(summary["filtered"]["net_pnl_usdt"],7)
            self.assertEqual(summary["rule"]["trades"],0)
            self.assertEqual(summary["segments"][0]["ai"],7)
            self.assertFalse(shadow.scorecard(db,2)["records"])
            diag=hub.build_diagnostics(db,{"p":{"strategy_id":"cust_a"}},Path(tmp),{"p"})["live"]
            self.assertEqual(diag["closing_trades"],1)
            self.assertEqual(diag["by_strategy"][0]["key"],"cust_a")
            self.assertEqual(diag["by_strategy"][0]["net"],7)
            self.assertEqual(hub.build_diagnostics(db,{},Path(tmp),set())["live"]["net_pnl_usdt"],0)

    def test_no_credit_for_late_or_failed_reviews(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = FillsDB(Path(tmp)/"test.db")
            now = time.time()-20
            with patch.object(shadow.time,"time",return_value=now-1):
                shadow.toggle(db,1,True)
            pods = {}
            for i in range(2):
                pid = str(i)
                pods[pid] = SimpleNamespace(coins=["BTC"], timeframe="4H",strategy_id="a")
                for j, act in enumerate(["OPEN_LONG","CLOSE_LONG"]):
                    db.record_fill(dict(pod_id=pid,coin="BTC",ts_ns=int((now+2*i+j)*1e9),
                        trade_id=str(i*2+j),action=act,realized_pnl_usdt=5*j,qty=1,price=100))
            bars = [dict(ts_ms=int(now*1000)-14400000*i,o=i,h=i+1,l=i-1,c=i) for i in range(80,0,-1)]
            with patch.object(shadow,"credentials",return_value=(("","",""),"test")), \
                 patch.object(hub,"_fetch_closed_4h_candles",return_value=bars), \
                 patch.object(shadow.review_models,"structured",side_effect=[dict(decision="SKIP"),ValueError()]):
                shadow.scan(db,1,pods)
            result=shadow.scorecard(db,1)
            self.assertEqual(result["summary"]["settled_records"],0)
            self.assertEqual({r["status"] for r in result["records"]},{"late","model_error"})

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
            self.assertEqual(diag_all["live"]["closing_trades"], 0)
            self.assertEqual(diag_all["live"]["net_pnl_usdt"], -15.0)
            diag_act = hub.build_diagnostics(fills, pm, Path(tmp), active_pod_ids={"p1"})
            self.assertEqual(diag_act["live"]["closing_trades"], 0)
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
        for r in offline["summary"]+offline["regime"]:
            r["source"]="history"
        cfg=dict(strategy_id="cust_a", timeframe="4H",coins=["BTC"],params={},leverage=1,
                 initial_capital_usdt=500,margin_mode="cross",daily_loss_limit_pct=3)
        spec=dict(strategy_id="cust_a",engine_type="rule",definition={"p":1})
        frozen=([cfg],{"cust_a":dict(engine_type="rule",definition_json='{"p":1}')})
        def match(**kwargs):
            return hub.match_offline_for_strategy(spec,[SimpleNamespace(**{**cfg,**kwargs})],offline,frozen)
        self.assertEqual(match()["samples"],10)
        self.assertEqual(match()["net"],50)
        self.assertEqual(match()["mfe"],4)
        self.assertIsNone(match(timeframe="1H"))
        self.assertIsNone(match(params={"p":2}))
        spec["definition"]["p"]=3
        self.assertIsNone(match())

    def test_flip_and_ambiguous_funding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = FillsDB(root / "test.db")
            def add(i,pid,action,before,after,pnl=0,fee=0):
                db.record_fill(dict(pod_id=pid, action=action, ts_ns=i, coin="SOL", trade_id=str(i),
                    pos_before=before, pos_after=after, realized_pnl_usdt=pnl, fee_usdt=fee, price=10))
            add(1,"p","OPEN_LONG",0,1,fee=1)
            add(2,"p","FLIP_TO_SHORT",1,-2,10,3)
            add(3,"p","CLOSE_SHORT",-2,0,-1,1)
            live=hub.build_diagnostics(db,{},root)["live"]
            self.assertEqual(live["closed_net_usdt"],4)
            self.assertEqual(live["profit_factor"],2)
            add(4,"p","OPEN_LONG",0,1)
            add(5,"q","OPEN_LONG",0,1)
            add(6,"__okx_funding__","FUNDING",0,0,-5)
            add(7,"p","CLOSE_LONG",1,0)
            live=hub.build_diagnostics(db,{},root)["live"]
            self.assertEqual(live["unassigned_funding_usdt"],-5)
            self.assertEqual(live["closing_trades"],2)
            self.assertEqual(live["net_pnl_usdt"],-1)
            self.assertEqual(hub.build_diagnostics(db,{},root,{"p"})["live"]["funding_usdt"],0)

    def test_only_history_shared(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"research"
            root.mkdir()
            for name in ("summary","regime"):
                (root/(name+".csv")).write_text("source,strategy,n\nOKX,private,9\nhistory,x,10\n")
            (root/"factors.csv").write_text("key,n\nOKX-private,2\nhistory-BTC-x,3\n")
            result=hub._load_offline_research(Path(tmp))
            self.assertNotIn("private",str(result))
            for k in ("summary","regime","factors"):
                self.assertEqual(len(result[k]),1)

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
