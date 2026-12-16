"""No network, no trading node. Compare bar conventions with identical candles."""
from decimal import Decimal
from types import SimpleNamespace as NS
import unittest

from pods_store import PodConfig
from strategies.base import floor_order_qty
from strategies.registry import build_pod_strategies, spec_from_custom_record
from strategies_store import CustomStrategyRecord


def rule(live):
    definition = dict(
        conditions=[dict(type="htf_ema_regime", htf_tf="4H", fast_period=3, slow_period=8),
                    dict(type="price_ema", period=12)],
        tp_tiers=[dict(target=1, close_pct=50), dict(target=2, close_pct=50)],
    )
    record = CustomStrategyRecord("sample", 1, "sample", "", "custom_tpsl", 1, "1H", definition, "", "")
    pod = PodConfig("p", "sample", timeframe="1H", strategy_id="sample")
    return build_pod_strategies(pod, live=live, spec_override=spec_from_custom_record(record))[0][1]


class StrategyRegressionTests(unittest.TestCase):
    def test_signal_parity_at_and_between_4h_boundaries(self):
        live, bt = rule(True), rule(False)
        hour = 3600 * 10**9
        prices = list(range(100, 160)) + list(range(160, 90, -1))
        opens = [(i*hour, p, p+1, p-1, p) for i, p in enumerate(prices)]
        closes = [(t+hour, *ohlc) for t, *ohlc in opens]
        signals = set()
        for n in range(35, len(prices)+1):
            signal = live._evaluate_signal(opens[:n])
            self.assertEqual(signal, bt._evaluate_signal(closes[:n]), n)
            self.assertEqual(len(live._get_closed_htf_bars(opens[:n], "4H")), n // 4)
            signals.add(signal)
        self.assertEqual(signals, {-1, 0, 1})

    def test_duplicate_and_out_of_order_bars(self):
        strategy = rule(True)
        accepted = [strategy._accept_bar_once(NS(ts_event=t)) for t in (100, 100, 99, 101)]
        self.assertEqual(accepted, [True, False, False, True])

    def test_rejection_releases_tier_without_arming_breakeven(self):
        strategy = rule(False)
        for callback in (strategy.on_order_rejected, strategy.on_order_denied, strategy.on_order_canceled):
            strategy._tp_pending = ["id", [0], 5]
            callback(NS(client_order_id="id"))
            self.assertIsNone(strategy._tp_pending)
            self.assertFalse(any(strategy._tp_hit_flags))
            self.assertFalse(strategy._breakeven_armed)

    def test_qty_step_minimum_and_contract_multiplier(self):
        inst = NS(size_increment=.05, size_precision=2, min_quantity=.10,
                  multiplier=NS(as_decimal=lambda: Decimal(".01")),
                  min_notional=NS(as_decimal=lambda: Decimal("1")))
        self.assertEqual(floor_order_qty(.199, 1000, inst), Decimal(".15"))
        self.assertEqual(floor_order_qty(.15, 1000, inst), Decimal(".15"))
        self.assertIsNone(floor_order_qty(.099, 2000, inst))
        self.assertIsNone(floor_order_qty(.1, 999, inst))
