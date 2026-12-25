"""Offline desk checks using isolated workspaces and simulated OKX responses."""
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from pods_store import PodConfig, PodPortfolioConfig, PodStateStore, pod_state_file, save_pods_config
from web.reconciliation import ai_snapshot, compare_positions
from web.routers import desk


INST = "BTC-USDT-SWAP"


def position(qty, inst=INST, mode="cross", side="net"):
    return dict(instId=inst, pos=str(qty), mgnMode=mode, posSide=side)


def ledger_row(qty, pid="p", **extras):
    return dict(pod_id=pid, instrument_id=INST + ".OKX", virtual_qty=qty, **extras)


class PositionTests(unittest.TestCase):
    def setUp(self):
        self.cfg = PodPortfolioConfig(pods=[PodConfig("p", "BTC", margin_mode="cross")])

    def compare(self, ledger, *positions):
        return compare_positions(self.cfg, ledger, dict(code="0", data=list(positions)))

    def test_signed_quantities_and_float_noise(self):
        for qty in [-.3, .3, 0]:
            row = self.compare({"a": ledger_row(qty)}, position(qty + (1e-15 if qty else 0)))[0]
            self.assertFalse(row["issues"])

    def test_direction_size_mode_and_one_sided_positions(self):
        for qty, remote, issue in [
            (1, position(-1), "方向相反"), (1, position(2), "张数不一致"),
            (1, position(1, mode="isolated"), "保证金模式不一致"),
            (0, position(3), "仅交易所有仓"), (1, position(0), "仅本地有仓"),
            (1, position(1, side="long"), "交易所非单向净仓或方向未知"),
        ]:
            with self.subTest(issue=issue):
                self.assertIn(issue, self.compare({"a": ledger_row(qty)}, remote)[0]["issues"])

    def test_unconfigured_instrument_shown_before_flat_configured(self):
        rows = self.compare({}, position(8, "SOL-USDT-SWAP"), position(10, "BTC-USD-SWAP"))
        self.assertEqual([row["instrument"] for row in rows], ["SOL-USDT-SWAP", INST])
        self.assertIn("仅交易所有仓", rows[0]["issues"])

    def test_offsetting_rows_cannot_hide_conflicts(self):
        rows = self.compare({"a": ledger_row(3), "b": ledger_row(-3, "other")},
                            position(3), position(-3, mode="isolated"))
        self.assertIn("多个本地仓位持有同一合约", rows[0]["issues"])
        self.assertIn("交易所有多条持仓", rows[0]["issues"])
        self.assertIn("other 缺少对应配置", rows[0]["issues"])

    def test_locks_survive_matching_and_flat_snapshots(self):
        for extras in [dict(reconciliation="manual-id"), dict(rule_state={"pending": ["pending"]})]:
            self.assertTrue(self.compare({"a": ledger_row(0, **extras)})[0]["issues"])

    def test_invalid_response_is_not_a_flat_snapshot(self):
        for response in [None, {}, dict(code="500", data=[]), dict(code="0", data=None),
                         dict(code="0", data=[{}]), dict(code="0", data=[position("NaN")]),
                         dict(code="0", data=[position("")])]:
            with self.assertRaises(ValueError):
                compare_positions(self.cfg, {}, response)


class AIPositionTests(unittest.TestCase):
    def setUp(self):
        self.tx=dict(key="match",side=-1,ct="0.1",seen={"open":"94","reduce":"-47"},
                     body=dict(instId=INST,tdMode="isolated",posSide="net",side="sell",sz="94"))
        self.row=dict(tx=self.tx,pos=dict(side=-1,qty=4.7,entry=100,partial=True),
                      status="OKX 持仓 · 已挂保护",cash=401,price=100)
        self.book=dict(heartbeat=1000,coins=dict(BTC=self.row),events=[])
        self.cfg=PodPortfolioConfig(pods=[PodConfig("p","BTC",margin_mode="isolated")])

    def check(self,qty=-47,local=None):
        ai,_=ai_snapshot(self.book,"match",1010)
        return compare_positions(self.cfg,local or {},dict(code="0",data=[position(qty,mode="isolated")]),ai)[0]

    def test_remaining_contracts_and_conflicts(self):
        self.assertEqual(self.check()["local"][0]["qty"],"-47")
        self.assertFalse(self.check()["issues"])
        self.assertIn("方向相反",self.check(47)["issues"])
        self.assertIn("张数不一致",self.check(-94)["issues"])
        self.assertIn("仅本地有仓",self.check(0)["issues"])
        self.assertIn("多个本地仓位持有同一合约",self.check(local={"p":ledger_row(1)})["issues"])

    def test_stale_wrong_key_and_bill_mismatch(self):
        for key,now in [("other",1010),("match",1500)]:
            with self.assertRaises(ValueError):ai_snapshot(self.book,key,now)
        self.tx["seen"].pop("reduce")
        self.assertTrue(self.check()["issues"])
        self.row["pos"]=None
        self.assertTrue(self.check(0)["issues"])


class TenantTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(desk.st, "ROOT_DIR", Path(tmp.name)))
        self.creds = self.enterContext(patch.object(desk.st.users_db, "get_masked_credentials",
                                                    return_value={"all_configured": True}))
        self.request = self.enterContext(patch.object(desk.st, "okx_demo_signed_request"))
        self.users = [NS(id=1, is_legacy_owner=True), NS(id=7, is_legacy_owner=False)]
        for user in self.users:
            ws = desk.st.tenant_ws(user)
            save_pods_config(PodPortfolioConfig(pods=[PodConfig("p", "test", margin_mode="cross")]), ws.pods_path)
            store = PodStateStore(pod_state_file("p", ws.state_dir))
            ledger = store.load_or_init("p", INST + ".OKX", 100)
            ledger.entry_price, ledger.virtual_qty = 100, user.id
            store.save(ledger)

    def test_read_only_check_uses_only_current_tenant(self):
        for user in self.users:
            ws = desk.st.tenant_ws(user)
            path = pod_state_file("p", ws.state_dir)
            before = path.read_bytes()
            self.request.return_value = dict(code="0", data=[position(user.id)])
            result = desk.api_check_positions(user)
            self.assertEqual(result["status"], "matched")
            self.assertEqual(result["rows"][0]["local"][0]["qty"], str(user.id))
            self.request.assert_called_once_with(user.id, "GET", "/api/v5/account/positions?instType=SWAP", timeout=6.0)
            self.request.reset_mock()
            self.assertEqual(before, path.read_bytes())

    def test_no_credentials_or_failed_query(self):
        self.creds.return_value = {"all_configured": False}
        self.assertEqual(desk.api_check_positions(self.users[0])["status"], "unconfigured")
        self.request.assert_not_called()
        self.creds.return_value = {"all_configured": True}
        self.request.side_effect = HTTPException(502, "internal proxy details")
        with self.assertRaises(HTTPException) as err:
            desk.api_check_positions(self.users[0])
        self.assertNotIn("proxy", err.exception.detail)

    def test_funding_idempotent_per_account(self):
        bill = dict(billId="42", instId=INST, balChg="-0.12", ts="1700000000000")
        with patch.object(desk, "fetch_okx_funding_bills", return_value=[bill]):
            for user in self.users:
                path = desk.st.tenant_ws(user).fills_db_path
                first = desk.sync_okx_funding_bills(user.id, path)
                second = desk.sync_okx_funding_bills(user.id, path)
                self.assertEqual(first["inserted"], 1)
                self.assertEqual((second["inserted"], second["skipped"]), (0, 1))
                self.assertEqual(second["inserted_pnl_usdt"], 0)
