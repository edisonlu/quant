import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from fastapi import HTTPException
from scripts.build_ai_replay import snapshot
from web import ai_replay as ar
from web.routers import platform


def cases():
    idx = pd.date_range("2022-01-01", periods=82, freq="4h", tz="UTC")
    bars = pd.DataFrame(dict(open=100,high=102,low=98,close=range(20,102)),index=idx)
    for i in range(2):
        data = snapshot(bars, idx[79+i], "BTC", "LONG", 98+i)
        data["exit_price"] = 10000
        data["bars_4h"][-1]["secret"] = "future"
        yield dict(strategy="fractal4h",entry=str(idx[79+i]),exit=str(idx[80+i]),net=(-5,8)[i],data=data)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root/"research").mkdir()
        (self.root/"research/ai_replay.json").write_text(json.dumps(list(cases())),encoding="utf8")
        cfg = patch.object(ar.review_store,"read",return_value={"profiles":{"deepseek":{"model":"test"}}})
        cfg.start()
        self.addCleanup(cfg.stop)
        auth = patch.object(ar.shadow,"credentials",return_value=(("key","test","url"),"mock"))
        auth.start()
        self.addCleanup(auth.stop)

    def replay(self,uid=1,size=100):
        return ar.Replay(self.root,self.root/"replay.db",uid,size)

    def test_closed_bars_only_and_no_labels(self):
        row=next(cases())
        data=ar.model_input(row["data"])
        self.assertEqual(data["bars_4h"][-1]["c"],99)
        self.assertEqual(set(data),{"coin","side","timeframe","price","regime","bars_4h"})
        for token in ("secret","exit","2022","net","asof","future"):
            self.assertNotIn(token,json.dumps(data))

    def test_fixed_sample(self):
        rows=list(cases())
        a=ar.ordered(rows)
        rows[0]["net"]=100000
        b=ar.ordered(rows[::-1])
        self.assertEqual([r["key"] for r in a],[r["key"] for r in b])

    def test_resume_and_paired_only(self):
        r=self.replay()
        with patch.object(ar.review_models,"structured",return_value=dict(model="test",decision="SKIP",
                     reason="why",risk="risk",usage={"total_tokens":120})) as call:
            self.assertEqual(r.report()["completed"],0)
            self.assertEqual(r.report()["baseline"]["raw"]["net"],3)
            call.assert_not_called()
            with self.assertRaises(ValueError):
                r.step("old")
            self.assertTrue(r.step(r.version))
            self.assertEqual(self.replay(size=0).report()["paired"]["raw"]["n"],1)
            self.assertEqual(self.replay(2).report()["completed"],0)
            self.assertTrue(self.replay().step(r.version))
            self.assertFalse(r.step(r.version))
            self.assertEqual(call.call_count,2)
            self.assertEqual(r.report()["tokens"],240)
            score=r.report()["paired"]["ai"]
            self.assertEqual((score["avoided"],score["missed"],score["delta"]),(5,8,-3))

    def test_error_and_parallel_reservation(self):
        r=self.replay()
        def fail(*args):
            with self.assertRaises(ValueError):
                r.step(r.version)
            raise TimeoutError()
        with patch.object(ar.review_models,"structured",side_effect=fail) as call:
            with self.assertRaises(RuntimeError):
                r.step(r.version)
            self.assertEqual(call.call_count,1)
        self.assertEqual(r.report()["completed"],0)

    def test_non_owner_rejected(self):
        with self.assertRaises(HTTPException) as err:
            platform.replay_report("all",SimpleNamespace(is_legacy_owner=False))
        self.assertEqual(err.exception.status_code,403)

    def test_worker_skips_and_resumes(self):
        r=self.replay()
        ok=dict(model="test",decision="SKIP",reason="why",risk="risk",usage={})
        with patch.object(ar.time,"sleep"), patch.object(ar.threading.Thread,"start",lambda t:t.run()), patch.object(
                ar.review_models,"structured",side_effect=[ValueError("invalid decision")]*4+[ok,ok]) as model:
            r.start(r.version,10)
            self.assertEqual(model.call_count,5)
            self.assertEqual(r.job()["retries"],3)
            self.assertEqual(r.job()["failed"],1)
            self.assertEqual(r.report()["completed"],1)
            self.assertIn("字段",r.report()["records"][0]["error"])
            r.start(r.version,1)
            self.assertEqual(r.report()["completed"],2)
            self.assertNotIn("error",r.report()["records"][0])

    def test_worker_pause_and_dedup(self):
        r=self.replay()
        with patch.object(ar.threading.Thread,"start") as launch:
            r.start(r.version,10)
            with self.assertRaises(ValueError):
                r.start(r.version,10)
            self.assertEqual(launch.call_count,1)
            r.pause()
            self.assertTrue(r.job()["stop"])

    def test_worker_credentials_failure(self):
        r=self.replay()
        response=ar.requests.Response()
        response.status_code=401
        with patch.object(ar.threading.Thread,"start",lambda t:t.run()), patch.object(
                ar.review_models,"structured",side_effect=ar.requests.HTTPError(response=response)) as model:
            r.start(r.version,10)
            self.assertEqual(model.call_count,1)
            self.assertIn("401",r.job()["message"])
