"""Phone protocol against a local stub of the existing gateway."""
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx

from cynthia.store import Store
from gateway_lab.relay import RelaySettings, build
from .test_providers import events, MODEL, RATES

PHONE = "synthetic-phone-credential-only"
CARD = {"question":"周末想去哪？", "options":["海边", "山里"]}


def config(**updates):
    params = dict(gateway_port=18900, gateway_key="gateway-fixture", phone_token=PHONE,
                  route="local::chosen::"+MODEL, unit="CNY", price=RATES)
    return RelaySettings(**(params | updates))


def seed(path, count):
    store = Store(path/"core.db")
    store.initialize(mode="integration")
    with store._transaction(write=True) as db:
        for i in range(count):
            db.execute("INSERT INTO turns(id,state) VALUES (?,'completed')", (str(i),))
            for j, role in enumerate(("user", "assistant"), 1):
                db.execute("""INSERT INTO messages(id,turn_id,role,content,source,event_id)
                               VALUES (?,?,?,?,?,?)""",
                           (role+str(i), str(i), role, role+"-fixture-"+str(i), "test", -2*i-j))


async def send(client, key, content, **params):
    response = await client.post("messages", json=dict(client_message_id=key, content=content, **params))
    tid = response.raise_for_status().json()["turn_id"]
    async with asyncio.timeout(12):
        while True:
            turn = (await client.get("turns/"+tid)).raise_for_status().json()
            if turn["state"] not in ("running","queued"):
                return turn
            await asyncio.sleep(.025)


def response(**kwargs):
    return httpx.Response(200, headers={"content-type":"text/event-stream"},
                          text="".join(events("anthropic", **kwargs)))


class RelayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory()))
        seed(self.path, 40)
        self.calls = []
        self.outputs = []
        def handler(req):
            self.calls.append(req)
            return self.outputs.pop(0)
        self.app = app = build(config(channel="daily"), self.path, "人设", transport=httpx.MockTransport(handler))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.c = await self.enterAsyncContext(httpx.AsyncClient(base_url="http://lune/api/companion/v1/",
            headers={"Authorization":"Bearer "+PHONE}, transport=httpx.ASGITransport(app)))

    async def test_relay_card_history_and_owner_stats(self):
        self.outputs = [response(name="core.ask_user", args=json.dumps(CARD)), response(text="好的"),
                        httpx.Response(200,json={"daily":[],"today":{"messages":2}})]
        self.assertTrue((await self.c.get("bootstrap")).json()["features"]["gateway_pipeline"])
        self.assertEqual((await send(self.c,"a","周末有空"))["state"], "completed")
        card = (await self.c.get("messages")).json()["messages"][-1]["ask"]
        answer = dict(ask_id=card["ask_id"],choice=1)
        for _ in range(2):
            self.assertEqual((await send(self.c,"b","B. 山里",ask_answer=answer))["state"], "completed")
        self.assertEqual(len(self.calls),2)
        first, second = self.calls
        self.assertEqual(str(first.url), "http://127.0.0.1:18900/v1/messages")
        self.assertEqual(first.headers["x-api-key"], "gateway-fixture")
        self.assertNotIn("authorization",first.headers)
        self.assertEqual(first.headers["x-channel"], "daily")
        body = json.loads(first.content)
        self.assertEqual(body["model"],config().route)
        self.assertEqual(len(body["messages"]),81)
        self.assertEqual(body["messages"][0]["content"][0]["text"],"user-fixture-0")
        self.assertEqual(body["tools"][0]["name"],"core__ask_user")
        self.assertIn("主人选了 B（山里）",str(json.loads(second.content)))
        self.assertEqual((await self.c.get("usage/latest")).json()["latest"]["cache_read"],12)
        self.assertEqual((await self.c.get("usage/daily")).json()["today"]["messages"],2)
        self.assertEqual(self.calls[-1].url.path,"/api/usage/daily")
        self.assertFalse(Store(self.path/"core.db").exports())

    async def test_no_retry_or_redirect(self):
        self.outputs = [httpx.Response(307,headers={"location":"https://elsewhere.invalid/"})]
        self.assertEqual((await send(self.c,"a","hello"))["state"], "failed")
        self.assertEqual(len(self.calls),1)

    async def test_private_input_and_history(self):
        for content in ["密码是123456","ordinary"]:
            if content == "ordinary":
                (await self.c.put("memory",json={"paused":True})).raise_for_status()
            resp = await self.c.post("messages",json={"client_message_id":"a","content":content})
            self.assertEqual(resp.json()["code"],"gateway_archive_required")
        self.assertFalse(self.calls)
        (await self.c.put("memory",json={"paused":False})).raise_for_status()
        store = Store(self.path/"core.db")
        with store._transaction(write=True) as db:
            db.execute("UPDATE turns SET memory_disabled=1 WHERE id='0'")
            db.execute("UPDATE messages SET deleted=1 WHERE turn_id='1'")
        self.outputs = [response(text="ok")]
        await send(self.c,"a","好")
        self.assertEqual(json.loads(self.calls[0].content)["messages"][0]["content"][0]["text"],"user-fixture-2")

    def test_invalid_routes_and_credentials(self):
        for bad in [dict(route="unknown"),dict(gateway_key=PHONE),dict(gateway_port=0),
                    dict(route="site::::model"),dict(channel="bad\nheader"),dict(price={})]:
            with self.assertRaises(ValueError):
                config(**bad)

    async def test_hidden_blocks_ignored_and_incomplete_stream_fails(self):
        frames = list(events("anthropic", text="只保留回答"))
        hidden = [
            {"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}},
            {"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"不可见"}},
            {"type":"content_block_stop","index":0}]
        wire = frames[0] + "".join("data: "+json.dumps(e)+"\n\n" for e in hidden)
        wire += "".join(frames[1:]).replace('"index": 0','"index": 1')
        self.outputs = [httpx.Response(200, headers={"Content-Type":"text/event-stream"},text=wire),
                        httpx.Response(200, headers={"Content-Type":"text/event-stream"},text=frames[0])]
        self.assertEqual((await send(self.c,"a","晚上好"))["state"],"completed")
        self.assertEqual((await self.c.get("messages")).json()["messages"][-1]["content"],"只保留回答")
        self.assertEqual((await send(self.c,"b","下午好"))["state"],"failed")
        self.assertEqual(len(self.calls),2)

    async def test_private_quotes_and_attachments_not_dispatched(self):
        store = Store(self.path/"core.db")
        with store._transaction(write=True) as db:
            db.execute("UPDATE turns SET memory_disabled=1 WHERE id='0'")
        for extra in [dict(reply_to="user0"),dict(attachment={"name":"a.txt","mime":"text/plain","data":"YWJj"})]:
            response = await self.c.post("messages",json=dict(client_message_id="private",content="test",**extra))
            self.assertEqual(response.json()["code"],"gateway_archive_required")
        self.assertFalse(self.calls)


class SetupTests(unittest.TestCase):
    def test_named_group_and_source_isolation(self):
        from gateway_lab.relay_setup import prepare, verify
        profile = dict(chat="local::"+MODEL,phone_token=PHONE,brain_token="brain-fixture")
        prices = {"model_prices":[dict(RATES,model=MODEL,upstream="local")]}
        cfg = prepare(profile,prices,"gateway-fixture",18900,group="chosen")
        self.assertEqual(cfg.route,config().route)
        self.assertNotIn("brain_token",cfg.model_dump())
        def answer(req):
            self.assertEqual(req.url.host,"127.0.0.1")
            self.assertEqual(req.method,"GET")
            if "x-api-key" not in req.headers:
                return httpx.Response(401)
            self.assertEqual(req.headers["x-api-key"], "gateway-fixture")
            if req.url.path == "/v1/models":
                return httpx.Response(200,json={"data":[{"id":cfg.route}]})
            return httpx.Response(200,json={"today":{}})
        verify(cfg,httpx.MockTransport(answer))
        with self.assertRaises(ValueError):
            verify(config(route="local::missing"),httpx.MockTransport(answer))
        with self.assertRaises(ValueError):
            prepare(profile,prices,"brain-fixture",18900)
