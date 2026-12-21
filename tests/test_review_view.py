from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from scripts import review_view as v


class ViewTest(unittest.TestCase):
    def test_scanned_without_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"review.db"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(v.live.SCHEMA)
                db.execute("INSERT INTO scans(coin,at,price) VALUES('BTC',900,100)")
                db.commit()
            with patch.object(v.live,"DB",path),patch.object(v,"ARCHIVE",Path(tmp)/"missing"):
                data=v.snapshot()
                self.assertEqual((data["first"],data["total"],data["recent"]),(900,1,[]))
                self.assertEqual(data["groups"]["all"]["filter"]["n"],0)

    def test_prior_no_inference_or_overlap(self):
        event=dict(coin="BTC",at=920,action="WAIT",reason="test")
        earlier=dict(event,setup={"side":-1},snapshot=dict(asof="1970-01-01T00:15:00+00:00"))
        prices={"BTC":{900:100,4500:101,15300:97,44100:98}}
        rows=v.prior([event,earlier,dict(earlier,at=1800)],1800,prices)
        self.assertEqual(len(rows),2)
        self.assertNotIn("r1",rows[0])
        self.assertEqual((rows[1]["r1"],rows[1]["r4"],rows[1]["r12"]),(-1,3,2))

