import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
import asyncio

from scripts import review_models as m
from scripts.d5_review import totals
from web import state
from web.routers.desk import router


class Providers(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ,dict(D5_QWEN_WORKSPACE="work1",
                         D5_COMPATIBLE_BASE_URL="https://example.org/v1",
                         D5_COMPATIBLE_MODEL="custom"),clear=True)
        env.start()
        self.addCleanup(env.stop)

    @patch("scripts.review_models.requests.post")
    def test_chat_protocol(self,post):
        r = post.return_value
        content = json.dumps(dict(decision="SKIP",reason="高波动",risk="反转"))
        r.json.return_value = dict(model="test",usage=dict(total_tokens=40),
            choices=[dict(finish_reason="stop",message=dict(content=content))])
        for provider,host in {"gemini":"generativelanguage.googleapis.com",
                              "deepseek":"api.deepseek.com",
                              "qwen":"work1.ap-southeast-1.maas.aliyuncs.com",
                              "compatible":"example.org"}.items():
            with self.subTest(provider=provider):
                result = m.judge({"symbol":"ETH"},"private",provider)
                self.assertEqual(result["provider"],provider)
                self.assertEqual(result["decision"],"SKIP")
                self.assertEqual(result["usage"]["total_tokens"],40)
                url = post.call_args.args[0]
                self.assertEqual(m.urlsplit(url).hostname,host)
                self.assertTrue(url.endswith("/chat/completions"))
                kw = post.call_args.kwargs
                self.assertFalse(kw["allow_redirects"])
                self.assertEqual(kw["headers"]["Authorization"],"Bearer private")
                self.assertNotIn("private",json.dumps(kw["json"]))
                self.assertEqual(kw["json"]["response_format"]["type"],"json_object")
                if provider=="qwen":
                    self.assertFalse(kw["json"]["enable_thinking"])
        r.json.return_value["choices"][0]["finish_reason"] = "length"
        with self.assertRaises(ValueError):
            m.judge({},"private","gemini")

    def test_credentials_are_isolated(self):
        os.environ.update(D5_ENABLE_AI="1",DEEPSEEK_API_KEY="test")
        self.assertEqual(m.status("deepseek")[0],"ready")
        self.assertEqual(m.status("gemini")[0],"missing_key")
        os.environ["D5_COMPATIBLE_BASE_URL"]="http://example.org"
        self.assertEqual(m.status("compatible")[0],"configuration")
        os.environ["D5_QWEN_WORKSPACE"]="a.example.org/path"
        self.assertEqual(m.status("qwen")[0],"configuration")

    def test_admin_switch(self):
        app = FastAPI()
        app.include_router(router)
        user = SimpleNamespace(role="user")
        app.dependency_overrides[state.current_user] = lambda: user
        with tempfile.TemporaryDirectory() as d, patch.object(m,"CONFIG",Path(d)/"settings.json"):
            async def put(provider):
                messages = []
                async def receive():
                    return {"type":"http.request","body":json.dumps({"provider":provider}).encode()}
                async def send(message):
                    messages.append(message)
                await app(dict(type="http",method="PUT",path="/api/admin/d5-provider",
                               headers=[(b"content-type",b"application/json")],query_string=b""),
                          receive,send)
                return messages[0]["status"]
            self.assertEqual(asyncio.run(put("gemini")),403)
            user.role = "admin"
            self.assertEqual(asyncio.run(put("invalid")),422)
            self.assertEqual(asyncio.run(put("gemini")),200)
            self.assertEqual(m.selection(),"gemini")
            m.CONFIG.write_text("{")
            self.assertEqual(m.selection(),"off")

    def test_group_by_provider(self):
        rows = [dict(pnl=2,ai=dict(provider="qwen",model="x",decision="SKIP")),
                dict(pnl=-5,ai=dict(provider="compatible",model="x",decision="ACCEPT"))]
        models = totals(rows)["models"]
        self.assertEqual(models["qwen / x"]["baseline"],2)
        self.assertEqual(models["compatible / x"]["pnl"],-5)

