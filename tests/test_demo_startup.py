import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

import run_okx_demo as demo
from nautilus_trader.execution.reports import PositionStatusReport
from nautilus_trader.model.identifiers import AccountId, ClientId


class DemoStartupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.inst = demo.InstrumentId.from_str("BTC-USDT-SWAP.OKX")
        client = self.client = Mock()
        client.id = ClientId("OKX")
        client.venue = self.inst.venue
        client.account_id = AccountId("OKX-master")
        client._config.instrument_provider.load_ids = {str(self.inst)}
        client._clock.timestamp_ns.return_value = 123
        client._cache.orders.return_value = []
        client._cache.positions.return_value = []
        client._http_client.request_order_status_reports = AsyncMock(return_value=[])
        self.flat = PositionStatusReport.create_flat(
            account_id=client.account_id, instrument_id=self.inst, size_precision=2, ts_init=123,
        )
        client.generate_position_status_reports = AsyncMock(return_value=[self.flat])
        client.__class__ = demo.FlatPodExecutionClient

    @patch.dict(os.environ,{"QL_AI_INTERLOCK":"1","QL_DEMO_MARKET_DATA":"public"})
    def test_regions(self):
        for region in demo._REGION_MAP.values():
            cfg = demo.build_node_config([str(self.inst)], "test", "test", "test",
                                         None, region, demo.OKXMarginMode.ISOLATED)
            self.assertTrue(cfg.exec_engine.reconciliation)
            self.assertEqual(cfg.exec_engine.reconciliation_instrument_ids, [self.inst])
            for config, channel in [(cfg.data_clients[demo.OKX], "public"),
                                    (cfg.exec_clients[demo.OKX], "private")]:
                expected = demo.OKXEnvironment.LIVE if channel=="public" else demo.OKXEnvironment.DEMO
                self.assertEqual(config.environment, expected)
                if channel=="public":
                    self.assertFalse(any([config.api_key,config.api_secret,config.api_passphrase]))
                    self.assertEqual(config.base_url_ws,demo.nautilus_pyo3.get_okx_ws_url_public(
                        demo.OKXEnvironment.LIVE,region).replace(":8443/",":443/"))
                else:
                    self.assertEqual(config.api_key,"test")
                    self.assertEqual(config.base_url_ws,demo.nautilus_pyo3.get_okx_ws_url_private(
                        demo.OKXEnvironment.DEMO,region).replace(":8443/",":443/"))
                self.assertTrue(config.base_url_ws.endswith(":443/ws/v5/" + channel))
                self.assertIn(":443/", demo.nautilus_pyo3.derive_okx_ws_url(config.base_url_ws, "business"))

    def test_other_tenant_and_feed_rollback(self):
        for env in ({"QUANT_LAB_ISOLATED_ENV":"1","QL_AI_INTERLOCK":"0"},
                    {"QL_AI_INTERLOCK":"1","QL_DEMO_MARKET_DATA":"demo"}):
            with patch.dict(os.environ,env):
                cfg = demo.build_node_config([str(self.inst)],"test","test","test",None,
                                             demo.OKXRegion.GLOBAL,demo.OKXMarginMode.ISOLATED)
                self.assertEqual(cfg.data_clients[demo.OKX].environment,demo.OKXEnvironment.DEMO)
                self.assertEqual(cfg.exec_clients[demo.OKX].environment,demo.OKXEnvironment.DEMO)
                with self.assertRaises(ValueError):
                    demo.PublicBarsFactory.create(None,None,cfg.data_clients[demo.OKX],None,None,None)

    def test_gap_excludes_partial_and_refuses_missing(self):
        from scripts.flow_data import paired_metrics
        def bars(high):
            return [[i*14400000,100,high,99,100,0,0,0,"1"] for i in range(16)]
        demo_rows = bars(102)
        demo_rows[-1][4] = 120
        demo_rows[-1][8] = "0"
        gap = paired_metrics(bars(101),demo_rows,15*14400+70)
        self.assertEqual((gap["atrPct"],gap["closeBps"]),(50.,0.))
        with self.assertRaises(KeyError):
            paired_metrics(bars(101),demo_rows[1:],15*14400+70)

    def test_ledger(self):
        self.assertTrue(demo.ledger_is_flat({}))
        for row in [dict(virtual_qty=1), dict(virtual_qty=0, reconciliation="lock"),
                    dict(virtual_qty=0, rule_state={"pending": ["id"]})]:
            self.assertFalse(demo.ledger_is_flat({"pod": row}))

    async def test_flat(self):
        report = await demo.FlatPodExecutionClient.generate_mass_status(self.client)
        self.assertEqual(report.position_reports[self.inst], [self.flat])
        self.assertFalse(report.fill_reports)
        self.assertTrue(self.client._http_client.request_order_status_reports.call_args.kwargs["open_only"])
        self.assertFalse(self.client.reconciliation_active)

    async def test_missing_position_fails(self):
        self.client.generate_position_status_reports.return_value = []
        with self.assertRaises(RuntimeError):
            await demo.FlatPodExecutionClient.generate_mass_status(self.client)
        self.assertFalse(self.client.reconciliation_active)

    async def test_active_state_preserves_full_reconciliation(self):
        with patch.object(demo.OKXExecutionClient, "generate_mass_status", new_callable=AsyncMock) as full:
            for orders, positions in [([Mock()], [self.flat]), ([], [Mock(instrument_id=self.inst, signed_decimal_qty=1)])]:
                self.client._http_client.request_order_status_reports.return_value = orders
                self.client.generate_position_status_reports.return_value = positions
                await demo.FlatPodExecutionClient.generate_mass_status(self.client, 45)
                full.assert_awaited_once_with(45)
                full.reset_mock()
