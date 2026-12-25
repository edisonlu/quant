from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from web.desk_history import archive


class DeskHistoryTest(TestCase):
    def test_rotation_duplicates_and_missing_bills(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "archive.db"
            def bill(i, action, amount):
                return dict(coin="ETH", reason=f"OKX 账单 {i}", action=action, delta=amount, at=10)
            book = dict(coins={"ETH": {"cash": 402}}, events=[
                bill(1, "开多", -1), bill(2, "平仓成交", 3), bill(3, "已平仓", 2)])
            self.assertEqual(archive(path, book), [dict(at=10, pnl=2)])
            book["events"] = [bill(2, "平仓成交", 3), bill(4, "资金费", -1)]
            self.assertIsNone(archive(path, book))
            book["coins"]["ETH"]["cash"] = 401
            self.assertEqual(archive(path, book), [dict(at=10, pnl=1)])
