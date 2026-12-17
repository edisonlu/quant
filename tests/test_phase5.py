import unittest
import pandas as pd

from scripts.phase5 import COINS, TRAIN, TEST, rank, variants


class ScreeningTests(unittest.TestCase):
    def test_screen_cannot_accept_holdout(self):
        with self.assertRaises(ValueError):
            rank(pd.DataFrame([{"stage": "holdout"}]))

    def test_no_overlap(self):
        for first, second in zip(TRAIN, TRAIN[1:] + [TEST]):
            self.assertLessEqual(first[1], second[0])

    def test_variants_are_distinct_and_change_only_one_field(self):
        for key in COINS:
            candidates = variants(key)
            base = candidates.pop("base")
            self.assertEqual(len(candidates), 4)
            for name, config in candidates.items():
                with self.subTest(key=key, variant=name):
                    self.assertEqual(sum(base[k] != config[k] for k in base), 1)

    def test_too_few_trades_cannot_win_on_return_alone(self):
        frame = pd.DataFrame([
            dict(strategy="s", variant=v, stage=f"train{i}", trades=n, ret_pct=r, bar_dd_pct=-5)
            for i in range(1, 4) for v, n, r in (("sparse", 1, 90), ("other", 6, 10))
        ])
        self.assertEqual(rank(frame).iloc[0].variant, "other")
