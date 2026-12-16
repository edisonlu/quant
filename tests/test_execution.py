"""Offline execution checks. Never use a real account or workspace ledger."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from pods_store import PodConfig, PodStateStore, pod_state_file
from strategies.perp_rule_tpsl import PerpRuleTPSL
from web.routers import desk, pods


class CloseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.ws = NS(state_dir=root, pods_path=root / "pods.json", user_id=7,
                     fills_db_path=root / "db", is_legacy_owner=False)
        self.pod = PodConfig("p", "test")
        self.store = PodStateStore(pod_state_file("p", root))
        self.inst = "BTC-USDT-SWAP"
        self.key = "p::" + self.inst + ".OKX"
        ledger = self.store.load_or_init("p", self.inst + ".OKX", 100)
        ledger.virtual_qty, ledger.entry_price = 10, 100
        self.store.save(ledger)
        self.filled, self.state, self.pos = "10", "filled", "10"
        self.sent = 0
        mgr = Mock()
        mgr.lifecycle_lock = threading.RLock()
        mgr.pod_status.return_value = {"running": False}
        mgr.status.return_value = {}
        self.enterContext(patch.object(pods, "load_pods_config", return_value=NS(pods=[self.pod])))
        self.enterContext(patch.object(pods.st, "get_proc_mgr", return_value=mgr))
        self.enterContext(patch.object(pods.st, "pods_snapshot", return_value={}))
        self.enterContext(patch.object(pods.st, "okx_demo_signed_request", side_effect=self.request))
        self.enterContext(patch.object(pods.time, "sleep"))

    def request(self, uid, method, path, body=None):
        if "positions?" in path:
            if self.pos == "error":
                return {"code": "500", "data": []}
            row = dict(instId=self.inst, pos=self.pos)
        elif "instruments?" in path:
            row = dict(instId=self.inst, lotSz="1", minSz="1", ctVal="0.01")
        elif method == "POST":
            self.assertTrue(body["reduceOnly"])
            self.sent += 1
            row = dict(ordId="123", sCode="0")
        elif "order?" in path:
            self.pos = str(10 - float(self.filled))
            row = dict(ordId="123", avgPx="110", state=self.state, accFillSz=self.filled, fee="-0.1")
        else:
            self.fail(path)
        return {"code": "0", "data": [row]}

    def close(self):
        return pods._close_pod_sync(self.ws, "p")

    def row(self):
        return self.store.read_all()[self.key]

    def test_full(self):
        self.assertTrue(self.close()["ok"])
        self.assertEqual(self.row()["virtual_qty"], 0)
        self.assertEqual(self.row()["realized_pnl_usdt"], 1)
        self.assertFalse(self.row()["reconciliation"])

    def test_partial_cancel(self):
        self.filled, self.state = "4", "canceled"
        with self.assertRaises(HTTPException):
            self.close()
        self.assertEqual(self.row()["virtual_qty"], 6)
        self.assertEqual(self.row()["entry_price"], 100)
        self.assertAlmostEqual(self.row()["realized_pnl_usdt"], .4)
        self.assertFalse(self.row()["reconciliation"])

    def test_position_error_and_mismatch(self):
        for self.pos in ["error", "0", "-10", "8"]:
            with self.assertRaises(HTTPException):
                self.close()
            self.assertEqual(self.row()["virtual_qty"], 10)
        self.assertEqual(self.sent, 0)

    def test_local_flat_venue_open(self):
        ledger = self.store.load_or_init("p", self.inst + ".OKX", 100)
        ledger.virtual_qty = 0
        ledger.entry_price = None
        self.store.save(ledger)
        with self.assertRaises(HTTPException):
            self.close()
        self.assertEqual(self.sent, 0)

    def test_unknown_order_blocks_retry(self):
        self.state = "partially_filled"
        for _ in range(2):
            with self.assertRaises(HTTPException):
                self.close()
        self.assertEqual(self.sent, 1)
        self.assertTrue(self.row()["reconciliation"])
        self.assertEqual(self.row()["virtual_qty"], 10)

    def test_missing_fill_record_is_visible(self):
        with patch.object(pods.FillsDB, "record_fill", side_effect=OSError), self.assertRaises(HTTPException):
            self.close()
        self.assertTrue(self.row()["reconciliation"])

    def test_corruption_does_not_reset_position(self):
        self.store.save(self.store.load_or_init("p", self.inst + ".OKX", 100))
        for bad in ["{", "[]", "{}", '{"wrong":{}}']:
            self.store.path.write_text(bad)
            with self.assertRaises(ValueError):
                self.store.load_or_init("p", self.inst + ".OKX", 100)
            self.assertEqual(self.store.path.read_text(), bad)
            backup = json.loads(self.store.path.with_suffix(".json.bak").read_text())
            self.assertEqual(backup[self.key]["virtual_qty"], 10)


class TakeProfitTests(unittest.TestCase):
    def test_restart_keeps_risk_state_and_blocks_pending(self):
        s = NS(_risk_fields=PerpRuleTPSL._risk_fields, _tp_tiers=[dict(close_pct=50)],
               _tp_pending=None, _initial_qty=10, _init_risk_dist=5, _stop_price=103,
               _extreme_price=111, _tp_hit_flags=[True], _tp_done_qty=[5],
               _breakeven_armed=True, _bars_held=7, _ledger=NS(), _state_store=True,
               pod_is_flat=lambda: False, _persist_ledger=Mock())
        PerpRuleTPSL._save_rule_state(s)
        state = json.loads(json.dumps(s._ledger.rule_state))
        s._stop_price = None
        PerpRuleTPSL._restore_rule_state(s, state)
        self.assertEqual(s._stop_price, 103)
        state["pending"] = ["ord", [0], 2]
        with self.assertRaises(ValueError):
            PerpRuleTPSL._restore_rule_state(s, state)

    def test_partial_cancel_retry_and_breakeven(self):
        s = NS(_tp_pending=["a", [0], 5], _tp_done_qty=[0], _tp_hit_flags=[False],
               _initial_qty=10, _tp_tiers=[dict(close_pct=50)], _breakeven_after_tp1=True,
               _entry_price=100, _stop_price=90, _pos_dir=1, _save_rule_state=Mock())
        event = NS(client_order_id="a", last_qty=2)
        PerpRuleTPSL._apply_tp_fill(s, event)
        PerpRuleTPSL._release_tp(s, event)
        self.assertEqual(s._tp_done_qty, [2])
        self.assertEqual(s._tp_hit_flags, [False])
        self.assertEqual(s._stop_price, 90)
        s._tp_pending = ["b", [0], 3]
        PerpRuleTPSL._apply_tp_fill(s, event)
        self.assertEqual(s._tp_done_qty, [2])
        PerpRuleTPSL._apply_tp_fill(s, NS(client_order_id="b", last_qty=3))
        self.assertTrue(s._tp_hit_flags[0])
        self.assertEqual(s._stop_price, 100)
        self.assertIsNone(s._tp_pending)


class TimelineTests(unittest.TestCase):
    def test_tp_labels_and_levels(self):
        for action, label, level in [
            ("TP_SUBMITTED(T1+T2)", "止盈单已提交(T1+T2)", "SIGNAL"),
            ("TP_SKIPPED(T1)", "已跳过止盈下单(T1)", "WARN"),
            ("TP_FULL(T2)", "全平止盈(T2)", "SIGNAL"),
            ("TP_PARTIAL(T1,50%)", "分批止盈(T1,50%)", "SIGNAL"),
        ]:
            line = ("2026-12-16T01:00:00Z [INFO] Rule: [p|BTC-USDT-SWAP.OKX] "
                    f"BarClose close=100 | ATR=1 | SL=90 | pos=LONG | eq=100 | {action} | detail=目标")
            with self.subTest(action=action), patch.object(desk, "_collect_console_lines", return_value=[("p", line)]):
                _, events, bars = desk._parse_console_telemetry(Path("."))
                self.assertEqual((events[0]["action_cn"], events[0]["level"]), (label, level))
                self.assertEqual(bars["BTC-USDT-SWAP.OKX"]["action_cn"], label)
