import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price
from nautilus_trader.model.objects import Quantity

from backtest_perp_trend import make_perp_instrument
from backtest_pods import run_single_pod_backtest
from pods_store import PodConfig
from strategies.perp_tsmom import PerpTSMOM
from strategies.perp_tsmom import PerpTSMOMConfig
from strategies.registry import build_pod_strategies
from strategies.registry import list_registered_strategies


def _make_bar(bar_type: BarType, inst, ts_ns: int, close: float, span: float = 2.0) -> Bar:
    pp = inst.price_precision
    sp = inst.size_precision
    return Bar(
        bar_type,
        Price(close, pp),
        Price(close + span * 0.5, pp),
        Price(max(0.01, close - span * 0.5), pp),
        Price(close, pp),
        Quantity(100.0, sp),
        ts_ns,
        ts_ns,
    )


class _HarnessTSMOM(PerpTSMOM):
    """Lightweight harness capturing submitted orders and applying instant fills to pod ledger."""

    def __init__(self, config: PerpTSMOMConfig, inst) -> None:
        super().__init__(config)
        self.instrument = inst
        self.orders: list[dict] = []
        self._init_pod_ledger()

    def _submit_market_delta(self, signed_delta: float, price: float, reduce_only: bool = False):
        qty_dec = super()._floor_signed_contracts(signed_delta, price)
        if abs(qty_dec) <= 1e-12:
            return None
        side = OrderSide.BUY if signed_delta > 0 else OrderSide.SELL
        self.orders.append(
            dict(side=side, qty=abs(qty_dec), price=price, reduce_only=reduce_only)
        )
        self._apply_fake_fill(side, abs(qty_dec), price)
        return qty_dec

    def close_pod_position(self, price: float) -> bool:
        qty = self.pod_virtual_qty()
        if abs(qty) <= 1e-12:
            return False
        side = OrderSide.SELL if qty > 0 else OrderSide.BUY
        self.orders.append(dict(side=side, qty=abs(qty), price=price, reduce_only=True))
        self._apply_fake_fill(side, abs(qty), price)
        return True

    def reduce_pod_position(self, qty_to_close: float, price: float) -> bool:
        qty = self.pod_virtual_qty()
        if abs(qty) <= 1e-12 or qty_to_close <= 0:
            return False
        step_qty = abs(self._floor_signed_contracts(qty_to_close, price))
        if step_qty <= 0:
            return False
        if step_qty >= abs(qty) - 1e-12:
            return self.close_pod_position(price)
        side = OrderSide.SELL if qty > 0 else OrderSide.BUY
        self.orders.append(dict(side=side, qty=step_qty, price=price, reduce_only=True))
        self._apply_fake_fill(side, step_qty, price)
        return True

    def _apply_fake_fill(self, side: OrderSide, fill_qty: float, fill_px: float) -> None:
        event = SimpleNamespace(
            instrument_id=self.config.instrument_id,
            order_side=side,
            last_qty=fill_qty,
            last_px=fill_px,
            commission=None,
            liquidity_side=None,
            ts_event=self._last_processed_bar_ts_ns,
            trade_id="T-FAKE",
            venue_order_id="V-FAKE",
            client_order_id="C-FAKE",
        )
        self.on_order_filled(event)


class PerpTSMOMTests(unittest.TestCase):
    def test_registered_for_all_tenants_with_1d_default(self):
        items = list_registered_strategies(user_id=None)
        matches = [x for x in items if x["strategy_id"] == "perp_tsmom"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["default_timeframe"], "1D")
        self.assertFalse(matches[0]["is_custom"])
        self.assertAlmostEqual(matches[0]["default_params"]["risk_per_trade"], 0.03)

        pod = PodConfig(
            pod_id="pod_d5",
            name="D5 Test",
            initial_capital_usdt=400.0,
            leverage=5.0,
            margin_mode="cross",
            timeframe="1D",
            strategy_id="perp_tsmom",
            coins=["BTC"],
        )
        built = build_pod_strategies(pod, live=True)
        self.assertEqual(len(built), 1)
        self.assertGreaterEqual(built[0][1].config.warmup_lookback_hours, 3600)

    def test_staged_entry_reduce_stop_and_restart_persistence(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            state_path = str(Path(tmp) / "pod_d5.json")
            inst = make_perp_instrument("okx", "SOL", sample_price=100.0)
            bar_type = BarType.from_str(f"{inst.id}-1-DAY-LAST-EXTERNAL")
            cfg = PerpTSMOMConfig(
                instrument_id=inst.id,
                bar_type=bar_type,
                pod_id="pod_d5",
                pod_initial_capital_usdt=400.0,
                pod_state_path=state_path,
                lookback_1=2,
                lookback_2=4,
                lookback_3=6,
                lookback_4=8,
                atr_period=4,
                risk_per_trade=0.03,
                stop_atr_mult=2.0,
                max_leverage=1.0,
                live_logging=False,
            )
            strat = _HarnessTSMOM(cfg, inst)
            t0 = pd.Timestamp("2026-01-01", tz="UTC")
            day_ns = int(pd.Timedelta(days=1).value)

            # Warmup 8 bars with flat price 100.0 (not yet warmed up until 9th bar)
            for i in range(8):
                strat.on_bar(_make_bar(bar_type, inst, t0.value + i * day_ns, 100.0, span=2.0))
            self.assertEqual(len(strat.orders), 0)

            # Bar 8: price rises to 105 -> all 4 lookbacks > ref -> vote = +1.0 -> full long
            strat.on_bar(_make_bar(bar_type, inst, t0.value + 8 * day_ns, 105.0, span=2.0))
            self.assertEqual(len(strat.orders), 1)
            self.assertEqual(strat.orders[0]["side"], OrderSide.BUY)
            self.assertFalse(strat.orders[0]["reduce_only"])
            full_qty = strat.pod_virtual_qty()
            self.assertGreater(full_qty, 0.0)
            saved_stop = strat._stop_price
            saved_unit = strat._base_unit
            self.assertIsNotNone(saved_stop)
            self.assertLess(saved_stop, 105.0)

            # Simulate restart: new strategy instance loads persisted rule_state
            strat2 = _HarnessTSMOM(cfg, inst)
            strat2._restore_tsmom_state()
            self.assertAlmostEqual(strat2._stop_price, saved_stop)
            self.assertAlmostEqual(strat2._base_unit, saved_unit)
            self.assertAlmostEqual(strat2._prev_vote, 1.0)
            for b_idx, px in enumerate([100.0] * 8 + [105.0]):
                strat2._push_bar_stats(_make_bar(bar_type, inst, t0.value + b_idx * day_ns, px, span=2.0))
            strat2._last_processed_bar_ts_ns = t0.value + 8 * day_ns

            # Bar 9: price pulls back to 104 (still above 100 for lb=4,6,8, below 105 for lb=2 if bar7=100 -> wait:
            # let's push bar 9 = 106, bar 10 = 105.5 so lb2(106) is down, lb4/6/8(100) are up -> vote = +0.5 -> reduce half!)
            strat2.on_bar(_make_bar(bar_type, inst, t0.value + 9 * day_ns, 106.0, span=2.0))
            self.assertEqual(len(strat2.orders), 0)  # still +1.0, no trade

            strat2.on_bar(_make_bar(bar_type, inst, t0.value + 10 * day_ns, 107.0, span=2.0))
            self.assertEqual(len(strat2.orders), 0)  # still +1.0

            # Now bar 11 = 106.5: closes[-1-2] is bar 9 (106.0) -> still up; try 105.5 < bar 9 (106.0) -> lb2=-1, lb4/6/8=+1 -> vote=+0.5
            strat2.on_bar(_make_bar(bar_type, inst, t0.value + 11 * day_ns, 105.5, span=2.0))
            self.assertEqual(len(strat2.orders), 1)
            self.assertEqual(strat2.orders[0]["side"], OrderSide.SELL)
            self.assertTrue(strat2.orders[0]["reduce_only"])
            half_qty = strat2.pod_virtual_qty()
            self.assertGreater(half_qty, 0.0)
            self.assertLess(half_qty, full_qty * 0.6)

            # Bar 12: price plunges below saved_stop -> daily close stop triggers full reduce_only close
            strat2.on_bar(_make_bar(bar_type, inst, t0.value + 12 * day_ns, saved_stop - 2.0, span=2.0))
            self.assertEqual(len(strat2.orders), 2)
            self.assertEqual(strat2.orders[1]["side"], OrderSide.SELL)
            self.assertTrue(strat2.orders[1]["reduce_only"])
            self.assertAlmostEqual(strat2.pod_virtual_qty(), 0.0)
            self.assertIsNone(strat2._stop_price)

    def test_backtest_1d_integration(self):
        if not Path("data/OKX-BTC-SWAP-1h-2026.csv").exists():
            self.skipTest("Local 2026 BTC cache not present")
        pod = PodConfig(
            pod_id="pod_d5_bt",
            name="D5 BTC",
            initial_capital_usdt=400.0,
            leverage=5.0,
            margin_mode="cross",
            timeframe="1D",
            strategy_id="perp_tsmom",
            coins=["BTC"],
        )
        res = run_single_pod_backtest(pod, "90d", exchange="okx")
        self.assertGreaterEqual(res["warmup_bars"]["BTC"], 120)
        self.assertIn("ret_pct", res)
        self.assertGreater(res["end_usdt"], 0.0)
        self.assertGreater(res["trades"], 0)


if __name__ == "__main__":
    unittest.main()
