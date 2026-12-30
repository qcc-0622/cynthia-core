"""Round trips through the temporary Core and private provider adapter."""
import base64
import io
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path

from PIL import Image

from gateway_lab.app import create_gateway
from gateway_lab.providers import request_body
from tests.lab import Lab


class MobileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lab = Lab(self.root / "core.db")

    async def test_files_and_public_note_follow_selected_version(self):
        calls = []

        async def infer(payload):
            calls.append(payload)
            return dict(receipt=dict(attempt_id=payload["attempt_id"], stop="end_turn", model="demo",
                        input=123, cache_read=20, cache_write=0, output=10, unit="CNY",
                        amount_micros=400, billing="settled"), text="看到了", thinking_summary=f"公开摘要 {len(calls)}")

        internal = create_gateway(self.root / "ledger.db", token="demo", infer=infer, models={"chat": ("demo",)})
        async with self.lab.run(internal=internal, token="demo") as c:
            buf = io.BytesIO()
            Image.new("RGB", (3, 4)).save(buf, "JPEG")
            file = dict(name="图片.jpg", mime="image/jpeg", data=base64.b64encode(buf.getvalue()).decode())
            msg = dict(client_message_id="msg", content="看图片", attachment=file)
            result = await c.post("/v1/messages", json=msg)
            self.assertEqual(result.status_code, 202)
            tid = result.json()["turn_id"]
            path = "/v1/turns/" + tid
            await self.lab.wait(tid)
            self.assertEqual((await c.post("/v1/messages", json=msg)).status_code, 200)
            self.assertEqual((await c.post("/v1/messages", json=msg | {"attachment": None})).status_code, 409)
            self.assertFalse(self.lab.queries or self.lab.exports)
            self.assertEqual((await c.get(path+"/attachment")).json()["data"], file["data"])
            body = request_body(calls[-1], "openai", "mock")
            self.assertEqual(body["messages"][-1]["content"][0]["image_url"]["url"],
                             "data:image/jpeg;base64," + file["data"])
            self.assertEqual(request_body(calls[-1], "anthropic", "mock")["messages"][-1]["content"][0]["type"], "image")
            await c.post(path+"/regenerate", json=dict(request_id="new", version=1))
            await self.lab.wait(tid)
            self.assertEqual((await c.get("/v1/messages")).json()["messages"][-1]["thinking_summary"], "公开摘要 2")
            await c.post(path+"/select", json=dict(target_version=1, version=2))
            page = (await c.get("/v1/messages")).json()
            self.assertEqual(page["messages"][-1]["thinking_summary"], "公开摘要 1")
            self.assertNotIn("data", page["messages"][0]["attachment"])
            self.assertEqual((await c.delete(path+"?version=3")).status_code, 200)
            self.assertEqual((await c.get(path+"/attachment")).status_code, 404)
            self.assertEqual((await c.post("/v1/messages/search", json={"q":"图片"})).json()["messages"], [])

    async def test_document_and_invalid_media(self):
        async with self.lab.run() as c:
            doc = dict(name="清单.txt", mime="text/plain", data=base64.b64encode("咖啡".encode()).decode())
            msg = dict(client_message_id="msg", content="读一下", attachment=doc)
            for invalid in (dict(data="!"), dict(name="../x"), dict(mime="image/jpeg"),
                            dict(data="YWFh"*8193), dict(mime="video/xyz")):
                self.assertEqual((await c.post("/v1/messages", json=msg | {"attachment":doc | invalid})).status_code, 422)
            self.assertEqual((await c.post("/v1/messages", content=b" "*393217)).status_code, 413)
            tid = (await c.post("/v1/messages", json=msg)).json()["turn_id"]
            await self.lab.wait(tid)
            self.assertIn("咖啡", str(self.lab.calls[-1]))
            await self.lab.wait(await self.lab.send("下一轮"))
            self.assertNotIn("咖啡", str(self.lab.calls[-1]))

    async def test_quote_search_and_atomic_edit(self):
        async with self.lab.run(delay=600) as c:
            tid = await self.lab.send("搜索关键词")
            await self.lab.wait(tid)
            hit = (await c.post("/v1/messages/search", json={"q":"关键词"})).json()["messages"][0]
            message = dict(client_message_id="quote", content="再问一次", reply_to=hit["id"])
            second = (await c.post("/v1/messages", json=message)).json()["turn_id"]
            await self.lab.wait(second)
            self.assertIn("【引用", str(self.lab.calls[-1]))
            change = dict(client_message_id="change",content="改过的话", replace=dict(turn_id=tid,version=1))
            self.assertEqual((await c.post("/v1/messages", json=change)).status_code, 409)
            change["replace"]["turn_id"] = second
            self.assertEqual((await c.post("/v1/messages", json=change | {"reply_to":"bad"})).status_code,404)
            self.assertEqual(len((await c.get("/v1/messages")).json()["messages"]),4)
            third = (await c.post("/v1/messages", json=change)).json()["turn_id"]
            await self.lab.wait(third)
            self.assertEqual((await c.post("/v1/messages", json=change)).json()["turn_id"],third)
            page = (await c.get("/v1/messages")).json()
            self.assertEqual(len(page["messages"]),4)
            self.assertEqual(page["messages"][-2]["content"],"改过的话")
