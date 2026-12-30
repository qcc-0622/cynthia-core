"""Exercise the private adapter with synthetic updates and an in-memory transport only."""
import asyncio
import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from cynthia.api import create_app
from cynthia.outreach import Adapters, Endpoint
from cynthia.telegram import Telegram, cursor


def message(**changes):
    msg = {"chat":{"type":"private","id":101}, "from":{"id":101,"is_bot":False},
           "text":"今天去散步了", "date":int(time.time())}
    return {"message":msg | changes}


class TelegramTests(unittest.IsolatedAsyncioTestCase):
    async def test_private_inbound_outbox_replay_and_restart(self):
        calls, replies, offsets = [], [], []
        sent, advanced = asyncio.Event(), asyncio.Event()

        async def model(messages):
            calls.append(messages)
            yield "路上看到花了吗？"

        async def handle(request):
            data = json.loads(request.content)
            if request.url.path.endswith("/getUpdates"):
                offsets.append(data["offset"])
                if data["offset"]:
                    advanced.set()
                    await asyncio.Event().wait()
                batch = [message(chat={"id":101,"type":"group"}),
                         message(**{"from":{"id":999,"is_bot":False}}),
                         message(date=int(time.time())-4000), message(text="/start"),
                         message(**{"from":{"id":101,"is_bot":True}}), message()]
                updates = [msg | {"update_id":i+1} for i,msg in enumerate(batch)]
                return httpx.Response(200,json={"ok":True,"result":updates + [updates[-1]]})
            replies.append(data)
            sent.set()
            return httpx.Response(200,json={"ok":True,"result":{
                "chat":{"type":"private","id":101},"message_id":91}})

        path = Path(self.enterContext(TemporaryDirectory())) / "isolated.db"
        for run in range(2):
            bot = Telegram("99:fake_credentials",101,transport=httpx.MockTransport(handle))
            adapters = Adapters({"telegram":Endpoint("tg",lambda:True),
                                 "cynthia":Endpoint("owner",lambda:True)})
            app = create_app(path,{"phone":"owner","adapter":"tg"},model=model,telegram=bot,
                             life_binding="owner",outreach=adapters,enable_ccr_delivery=True)
            advanced.clear()
            async with app.router.lifespan_context(app):
                await asyncio.wait_for(advanced.wait(),15)
                await asyncio.wait_for(sent.wait(),15)
                store = app.state.runtime.store
                self.assertEqual(cursor(store,bot.route),7)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app),base_url="http://app",
                                             headers={"Authorization":"Bearer phone"}) as client:
                    result = (await client.get("/v1/messages")).json()["messages"]
                    self.assertEqual([m["content"] for m in result],["今天去散步了","路上看到花了吗？"])
                    self.assertEqual(result[0]["source"],"tg")
                    info = (await client.get("/v1/life/channels")).json()
                    self.assertTrue(info["dry_run"])
                    self.assertEqual(set(info["delivery"]),{"cynthia","telegram"})
                    blocked = await client.post("/v1/messages",json={"client_message_id":"telegram:99:101:9",
                                                "content":"假冒来源"})
                    self.assertEqual(blocked.status_code,422)
        self.assertEqual(offsets,[0,7,7])
        self.assertEqual(len(calls),1)
        self.assertEqual(replies,[{"chat_id":101,"text":"路上看到花了吗？"}])

    async def test_no_redirect_or_ambiguous_receipt_as_success(self):
        responses = [
            httpx.Response(302,headers={"Location":"https://invalid.test"},json={}),
            httpx.Response(200,json={"ok":True,"result":{"message_id":1,"chat":{"id":102,"type":"private"}}}),
            httpx.Response(400,json={"ok":False}),
        ]
        bot = Telegram("99:fake_credentials",101,
                       transport=httpx.MockTransport(lambda req: responses.pop(0)))
        for expected in ("unknown","unknown","failed"):
            self.assertEqual(await bot.send("测试"),(expected,0))
        self.assertFalse(responses)
