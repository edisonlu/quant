import asyncio
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from scripts import review_store as vault
from web import state
from web.routers.desk import router


class WebSettings(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for p in (patch.object(vault,"MASTER",self.root/"secret"/"master"),
                  patch.object(vault.models,"CONFIG",self.root/"state"/"config"),
                  patch.dict(os.environ,{},clear=True)):
            p.start()
            self.addCleanup(p.stop)
        self.app = FastAPI()
        self.app.include_router(router)
        self.user = SimpleNamespace(role="admin")
        self.app.dependency_overrides[state.current_user] = lambda:self.user
        self.form = dict(provider="deepseek",enabled=True,model="deepseek-flash",key="demo-only-123456")

    def call(self,method="GET",code=200):
        async def send(message):
            messages.append(message)
        async def receive():
            return dict(type="http.request",body=json.dumps(self.form).encode())
        messages = []
        path = "/api/admin/d5-models"+{"POST":"/test","LIST":"/list"}.get(method,"")
        if method=="LIST":
            method="POST"
        asyncio.run(self.app(dict(type="http",method=method,path=path,
                    headers=[(b"content-type",b"application/json")],query_string=b""),receive,send))
        self.assertEqual(messages[0]["status"],code)
        body = messages[1]["body"].decode()
        self.assertNotIn("demo-only",body)
        return json.loads(body)

    def test_permissions(self):
        self.user.role="user"
        for method in ("GET","PUT","POST"):
            self.call(method,403)
        self.assertFalse(vault.models.CONFIG.exists())

    @patch("scripts.review_models.judge")
    def test_test_is_not_save(self,judge):
        self.call("POST")
        judge.assert_called_once()
        self.assertFalse(vault.models.CONFIG.exists())
        self.assertFalse(vault.MASTER.exists())
        self.form["model"]="invalid model"
        self.call("PUT",400)

    def test_update_delete_and_tampering(self):
        self.call("PUT")
        self.assertNotIn("demo-only",vault.models.CONFIG.read_text())
        self.assertEqual(vault.runtime()[-1],self.form["key"])
        self.call("PUT",409)
        info = self.call()
        self.assertTrue(info["profiles"]["deepseek"]["mask"].endswith("3456"))
        self.form.update(key="",revision=info["revision"],model="alternate")
        info = self.call("PUT")
        self.assertEqual(vault.runtime()[2][1],"alternate")
        vault.MASTER.write_bytes(b"invalid")
        self.assertEqual(vault.runtime()[1],"configuration")
        self.form.update(clear=True,enabled=False,revision=info["revision"])
        self.call("PUT")
        self.assertFalse(self.call()["profiles"]["deepseek"]["mask"])

    def test_service_isolation(self):
        info=self.call("PUT")
        self.form.update(provider="gemini",model="test",revision=info["revision"],key="")
        self.call("PUT",400)
        self.assertEqual(vault.runtime()[0],"deepseek")

    @patch("scripts.review_store.deepseek_versions",return_value={})
    @patch("scripts.review_store.requests.get")
    def test_catalog(self,get,versions):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"data":[{"id":"deepseek-flash","name":"Flash"},
                                                     {"id":"deepseek-flash"},{"id":"<invalid>"}]}
        self.form["model"] = ""
        result = self.call("LIST")
        self.assertEqual(result["models"],[{"id":"deepseek-flash","label":"Flash"}])
        self.assertEqual(get.call_args.args[0],"https://api.deepseek.com/models")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])
        self.assertEqual(self.call()["revision"],"")
        self.user.role = "user"
        self.call("LIST",403)
        self.assertEqual(get.call_count,1)

    @patch("scripts.review_store.requests.get")
    def test_deepseek_labels(self,get):
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"data":[{"id":"deepseek-flash"}]}
        get.return_value.text = """<table>
        <tr><td>MODEL</td><td>deepseek-v4-pro</td><td>deepseek-flash<sup>(1)</sup></td></tr>
        <tr><td>MODEL VERSION</td><td>DeepSeek-Pro</td><td>DeepSeek-Flash-1231</td></tr></table>"""
        result = self.call("LIST")
        self.assertEqual(result["models"],[{"id":"deepseek-flash","label":"DeepSeek-Flash-1231"}])
        self.assertNotIn("headers",get.call_args.kwargs)
        self.assertEqual(vault.version_table(get.return_value.text.replace("<td>DeepSeek-Pro</td>","")),{})

    @patch("scripts.review_store.requests.get")
    def test_saved_key(self,get):
        self.form.update(revision=self.call("PUT")["revision"],key="")
        get.return_value.status_code = 200
        get.return_value.json.return_value = {"data":[]}
        self.assertEqual(self.call("LIST")["models"],[])
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"],"Bearer demo-only-123456")
        self.assertEqual(self.call()["revision"],self.form["revision"])

    @patch("scripts.review_store.requests.get")
    def test_pagination(self,get):
        get.return_value.status_code = 200
        get.return_value.json.side_effect = [
            {"models":[{"name":"models/embed","supportedGenerationMethods":["embedContent"]}],"nextPageToken":"b"},
            {"models":[{"name":"models/flash","supportedGenerationMethods":["generateContent"]}]},
            {"output":{"models":[{"model":"first"}],"total":2,"page_size":1}},
            {"output":{"models":[{"model":"second"}],"total":2,"page_size":1}}]
        self.form.update(provider="gemini")
        self.assertEqual(self.call("LIST")["models"][0]["id"],"flash")
        self.assertEqual(get.call_args.kwargs["params"]["pageToken"],"b")
        self.form.update(provider="qwen",workspace="w1")
        self.assertEqual(len(self.call("LIST")["models"]),2)
        self.assertEqual(get.call_args.kwargs["params"]["page_no"],2)
        self.assertIn("w1.ap-southeast-1.maas.aliyuncs.com/api/v1/models",get.call_args.args[0])
