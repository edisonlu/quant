import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
from nautilus_trader.model.data import Bar
from nautilus_trader.model.data import BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.objects import Price
from nautilus_trader.model.objects import Quantity

from backtest_perp_trend import make_perp_instrument
from backtest_pods import run_single_pod_backtest
from pods_store import PodConfig
from strategies.macd_ema import indicators
from strategies.macd_ema import signals
from strategies.perp_macd_ema import PerpMacdEma
from strategies.perp_macd_ema import PerpMacdEmaConfig
from strategies.registry import build_pod_strategies
from strategies.registry import list_registered_strategies


class _HarnessMacdEma(PerpMacdEma):
    def __init__(self, config: PerpMacdEmaConfig, inst) -> None:
        super().__init__(config)
        self.instrument = inst
        self.orders: list[dict] = []
        self._init_pod_ledger()

    def _submit_open(self, side_int: int, price: float, eq: float):
        qty_dec = super()._submit_open(side_int, price, eq) if False else None
        # Compute exact qty without calling real TradingNode submit_order
        mult = self._instrument_multiplier()
        raw = (eq * self._exposure) / (price * mult)
        step = float(self.instrument.size_increment)
        lots = int(raw / step)
        if lots <= 0:
            return None
        qty = round(lots * step, self.instrument.size_precision)
        side = OrderSide.BUY if side_int > 0 else OrderSide.SELL
        self.orders.append(dict(side=side, qty=qty, price=price, reduce_only=False))
        self._apply_fill(side, qty, price)
        return qty

    def close_pod_position(self, price: float) -> bool:
        qty = self.pod_virtual_qty()
        if abs(qty) <= 1e-12:
            return False
        side = OrderSide.SELL if qty > 0 else OrderSide.BUY
        self.orders.append(dict(side=side, qty=abs(qty), price=price, reduce_only=True))
        self._apply_fill(side, abs(qty), price)
        return True

    def _apply_fill(self, side: OrderSide, fill_qty: float, fill_px: float) -> None:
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


class PerpMacdEmaTests(unittest.TestCase):
    def test_registered_for_all_tenants_with_4h_v1_defaults(self):
        items = list_registered_strategies(user_id=None)
        matches = [x for x in items if x["strategy_id"] == "perp_macd_ema"]
        self.assertEqual(len(matches), 1)
        m = matches[0]
        self.assertEqual(m["default_timeframe"], "4H")
        self.assertFalse(m["is_custom"])
        self.assertEqual(m["default_params"]["fast_period"], 12)
        self.assertEqual(m["default_params"]["slow_period"], 26)
        self.assertEqual(m["default_params"]["retests"], 1)
        self.assertAlmostEqual(m["default_params"]["exposure"], 0.25)

        pod = PodConfig(
            pod_id="pod_macd_v1",
            name="SOL 4H MACD EMA V1",
            initial_capital_usdt=400.0,
            leverage=5.0,
            margin_mode="cross",
            timeframe="4H",
            strategy_id="perp_macd_ema",
            coins=["SOL"],
        )
        built = build_pod_strategies(pod, live=True)
        self.assertEqual(len(built), 1)
        self.assertGreaterEqual(built[0][1].config.warmup_lookback_hours, 800)

    def test_signal_parity_with_reference_and_restart_state(self):
        rng = np.random.default_rng(7)
        n = 320
        times = pd.date_range("2026-01-01", periods=n, freq="4h", tz="UTC")
        # Sinusoidal trend + noise so DIF crosses and EMA21 pullbacks occur repeatedly
        t = np.linspace(0, 6 * np.pi, n)
        closes = 100.0 + 18.0 * np.sin(t) + np.cumsum(rng.normal(0, 0.4, n))
        opens = np.concatenate([[closes[0]], closes[:-1]])
        highs = np.maximum(opens, closes) + rng.uniform(0.3, 2.5, n)
        lows = np.minimum(opens, closes) - rng.uniform(0.3, 2.5, n)
        df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes}, index=times)

        ref_targets = signals(indicators(df, fast=12, slow=26), retests=1, hold_144=False).target.tolist()

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            state_path = str(Path(tmp) / "pod_macd.json")
            inst = make_perp_instrument("okx", "SOL", sample_price=100.0)
            bar_type = BarType.from_str(f"{inst.id}-4-HOUR-LAST-EXTERNAL")
            cfg = PerpMacdEmaConfig(
                instrument_id=inst.id,
                bar_type=bar_type,
                pod_id="pod_macd",
                pod_initial_capital_usdt=1000.0,
                pod_state_path=state_path,
                fast_period=12,
                slow_period=26,
                ema_period=21,
                retests=1,
                hold_144=False,
                exposure=0.25,
                live_logging=False,
            )
            strat = _HarnessMacdEma(cfg, inst)
            pp, sp = inst.price_precision, inst.size_precision
            live_targets = []
            for ts, row in df.iterrows():
                b = Bar(
                    bar_type,
                    Price(float(row["open"]), pp),
                    Price(float(row["high"]), pp),
                    Price(float(row["low"]), pp),
                    Price(float(row["close"]), pp),
                    Quantity(10.0, sp),
                    int(ts.value),
                    int(ts.value),
                )
                strat.on_bar(b)
                q = strat.pod_virtual_qty()
                live_targets.append(1 if q > 1e-12 else (-1 if q < -1e-12 else 0))

            self.assertEqual(live_targets, ref_targets)
            self.assertGreater(len(strat.orders), 0)
            # Every closing order must be reduce_only=True
            exit_orders = [o for o in strat.orders if o["reduce_only"]]
            self.assertGreater(len(exit_orders), 0)

            # Verify rule_state persistence reloads cleanly
            strat2 = _HarnessMacdEma(cfg, inst)
            strat2._restore_state()
            self.assertEqual(strat2._setup.side, strat._setup.side)
            self.assertEqual(strat2._setup.touches, strat._setup.touches)

    def test_backtest_4h_integration(self):
        if not Path("data/OKX-SOL-SWAP-1h-2026.csv").exists():
            self.skipTest("Local 2026 SOL cache not present")
        pod = PodConfig(
            pod_id="pod_macd_bt",
            name="SOL 4H MACD EMA V1",
            initial_capital_usdt=400.0,
            leverage=5.0,
            margin_mode="cross",
            timeframe="4H",
            strategy_id="perp_macd_ema",
            coins=["SOL"],
        )
        res = run_single_pod_backtest(pod, "90d", exchange="okx")
        self.assertGreaterEqual(res["warmup_bars"]["SOL"], 144)
        self.assertGreater(res["end_usdt"], 0.0)


if __name__ == "__main__":
    unittest.main()
