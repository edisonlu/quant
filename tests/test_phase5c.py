import unittest

import numpy as np
import pandas as pd

from scripts.phase5c import interval, monthly, cycles, matched_control


class PairedChecks(unittest.TestCase):
    def test_month_end_and_partial_month(self):
        index = pd.to_datetime(["2026-03-01","2026-03-31","2026-04-01","2026-04-07"], utc=True)
        returns = monthly(pd.Series([400,395,440,396], index=index))
        self.assertEqual(list(returns.index), ["2026-03","2026-04"])
        np.testing.assert_allclose(returns.values,[10,-10])

    def test_bootstrap_preserves_years(self):
        np.testing.assert_allclose(interval([[1]*10,[-3]*10]), [-1,-1])
        np.testing.assert_allclose(interval([[0]*10,[0]*10]), [0,0])

    def test_partial_close_and_unfinished_trade(self):
        fills = pd.DataFrame(dict(ts_event=[1,2,3,4], order_side=["BUY","SELL","SELL","SELL"],
                                  last_qty=[2,1,1,2], last_px=[100,115,90,200], commission=["1 USDT"]*4))
        trades = cycles(fills)
        self.assertEqual(len(trades),1)
        self.assertAlmostEqual(trades.ret.iloc[0],2/400)

    def test_matching_without_replacement(self):
        rng = np.random.default_rng(12)
        result,_ = matched_control([.1,-.1],[.1,.1],rng,100)
        self.assertAlmostEqual(result["median"],-1)
        self.assertAlmostEqual(result["observed"],21)
        self.assertEqual(result["beaten_pct"],100)
        with self.assertRaises(ValueError):
            matched_control([.1],[.1,.1],rng)
