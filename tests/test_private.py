"""Only synthetic accounts, a fake QQ socket and httpx transports."""
import asyncio
import json
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from cynthia.api import create_app
from cynthia.delivery import publish
from cynthia.health import HuaweiHealth, extract
from cynthia.outreach import Adapters, Endpoint
from cynthia.private import QQ, WeChat


class Socket:
    def __init__(self):
        self.events = asyncio.Queue()
        self.sent = []
        for packet in [{"op":10,"d":{"heartbeat_interval":30000}}, {"op":0,"t":"READY"}]:
            self.events.put_nowait(packet)

    async def __aenter__(self):
        return self

    async def __aexit__(self,*args):
        pass

    async def recv(self):
        return json.dumps(await self.events.get())

    async def send(self,data):
        self.sent.append(json.loads(data))


class Devices(unittest.IsolatedAsyncioTestCase):
    async def launch(self,*bots,health=None):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "private.db"
        self.turns = []
        async def model(history):
            self.turns.append(history)
            yield "回复"+history[-1]["content"]
        app = create_app(self.path,{"phone":"owner","key1":"QQ","key2":"WX"},life_binding="owner",
            private_bots=bots,health=health,model=model,enable_ccr_delivery=True,
            outreach=Adapters({name:Endpoint(binding,lambda:True) for name,binding in
                               [("qq","QQ"),("wechat","WX"),("cynthia","owner")]}))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.rt = app.state.runtime
        self.client = await self.enterAsyncContext(httpx.AsyncClient(base_url="http://local",
            transport=httpx.ASGITransport(app),headers={"Authorization":"Bearer phone"}))

    async def test_private_bots_route_responses_once(self):
        socket = Socket()
        replies = []
        received = [asyncio.Event(),asyncio.Event()]
        batch = asyncio.Queue()

        async def handler(req):
            path = req.url.path
            values = json.loads(req.content) if req.content else {}
            if path.endswith("/getAppAccessToken"):
                return httpx.Response(200,json={"access_token":"fixture","expires_in":3600})
            if path.endswith("/gateway"):
                return httpx.Response(200,json={"url":"wss://api.sgroup.qq.com/websocket"})
            if path.endswith("/getupdates"):
                return httpx.Response(200,json={"ret":0,"msgs":await batch.get(),"get_updates_buf":"next"})
            replies.append((path,values))
            if path.endswith("/sendmessage"):
                received[1].set()
                return httpx.Response(200,json={"ret":0})
            received[0].set()
            return httpx.Response(200,json={"id":"qq-reply"})

        qq=QQ("app","primary","secret",transport=httpx.MockTransport(handler),websocket=lambda *a,**kw:socket)
        wx=WeChat("bot","owner@im.wechat","secret",transport=httpx.MockTransport(handler))
        await self.launch(qq,wx)
        msg = {"id":"qa","author":{"user_openid":"primary"},"content":"刚到家",
               "timestamp":datetime.now(timezone.utc).isoformat()}
        for data in [msg|{"group_openid":"room"},msg|{"author":{"id":"other"}},msg,msg]:
            await socket.events.put({"op":0,"t":"C2C_MESSAGE_CREATE","d":data})
        await asyncio.wait_for(received[0].wait(),15)
        wechat = {"message_type":1,"message_id":3,"from_user_id":"owner@im.wechat",
                  "create_time_ms":int(time.time()*1000),"context_token":"test-context-never-saved",
                  "item_list":[{"type":1,"text_item":{"text":"接着说"}}]}
        await batch.put([wechat|{"from_user_id":"other"},wechat|{"message_type":2},
                         wechat|{"room_id":"room"},wechat,wechat])
        await asyncio.wait_for(received[1].wait(),15)
        self.assertEqual(socket.sent[0]["op"],2)
        self.assertEqual(len(replies),2)
        self.assertEqual(replies[0][0],"/v2/users/primary/messages")
        self.assertEqual(replies[0][1]["msg_id"],"qa")
        self.assertEqual(replies[1][1]["msg"]["to_user_id"],"owner@im.wechat")
        self.assertEqual(replies[1][1]["msg"]["context_token"],wechat["context_token"])
        self.assertIn("刚到家",str(self.turns[1]))
        rows=(await self.client.get("/v1/messages")).json()["messages"]
        self.assertEqual([x["content"] for x in rows],["刚到家","回复刚到家","接着说","回复接着说"])
        self.assertEqual(await qq.send("没有主动权限"),("skipped",0))
        wx._contexts.clear()
        self.assertEqual(await wx.send("上下文已失效"),("skipped",0))
        with self.rt.store._transaction() as db:
            self.assertNotIn("test-context-never-saved","".join(db.iterdump()))
        for prefix in ("qq:","wechat:"):
            res=await self.client.post("/v1/messages",json={"client_message_id":prefix+"123","content":"伪造"})
            self.assertEqual(res.status_code,422)

    async def test_wait_wakes_only_for_owner_ccr(self):
        await self.launch()
        path="/v1/life/alerts?after=0&wait=3"
        denied=await self.client.get(path,headers={"Authorization":"Bearer key1"})
        self.assertEqual(denied.status_code,403)
        waiter=asyncio.create_task(self.client.get(path))
        await asyncio.sleep(.05)
        def send(channel):
            with self.rt.store._transaction(write=True) as db:
                publish(self.rt.store,db,channel,"不要在通知里返回正文")
        await self.rt.write(send,"qq")
        self.rt.notify()
        await asyncio.sleep(.05)
        self.assertFalse(waiter.done())
        await self.rt.write(send,"cynthia")
        self.rt.notify()
        response=await asyncio.wait_for(waiter,2)
        self.assertEqual(response.headers["Cache-Control"],"no-store")
        self.assertTrue(response.json()["wait_supported"])
        self.assertEqual(set(response.json()["latest"]),{"id","seq"})
        self.assertEqual(response.json()["latest"]["seq"],2)
        next_alert=await self.client.get("/v1/life/alerts?after=2&wait=1")
        self.assertIsNone(next_alert.json()["latest"])

    async def test_cloud_private_read_and_no_storage(self):
        calls=[]
        async def token():
            return "fixture"
        def handler(req):
            calls.append(req)
            timestamp=(int(time.time())-100)*10**9
            return httpx.Response(200,json={"samplePoints":[
                {"startTime":timestamp,"value":[{"fieldName":"bpm","floatValue":71.0}]}]})
        health=HuaweiHealth(token,{"heart":"source:mock"},transport=httpx.MockTransport(handler))
        await self.launch(health=health)
        path="/v1/life/health/huawei"
        self.assertEqual((await self.client.get(path,headers={"Authorization":"Bearer key1"})).status_code,403)
        self.assertFalse(calls)
        result=await self.client.get(path)
        self.assertEqual(result.json()["bpm"],71)
        self.assertEqual(result.headers["Cache-Control"],"no-store")
        self.assertEqual(len(calls),1)
        self.assertNotIn("fixture",str(calls[0].url))
        self.assertFalse(self.rt.store.snapshot()["messages"])

    def test_health_samples_and_gaps(self):
        def point(start,end,value,field):
            return dict(startTime=start,endTime=end,value=[{"fieldName":field,"integerValue":value}])
        values=[point(0,600,1,"sleep_type"),point(300,900,2,"sleep_type"),point(900,1000,5,"sleep_type")]
        with self.assertRaises(ValueError):
            HuaweiHealth(lambda: None, {"sleep":"example"})
        self.assertIsNone(extract("sleep",values,0,1000))
        self.assertEqual(extract("sleep",values,0,1000,asleep_codes=(1,2)),15)
        steps=[point(100,200,300,"steps"),point(100,200,300,"steps")]
        self.assertEqual(extract("steps",steps,0,1000),300)
        self.assertIsNone(extract("steps",steps+[point(101,202,30,"steps")],0,1000))
        self.assertIsNone(extract("heart",[],0,1000))
        self.assertEqual(extract("oxygen",[point(1,1,97,"saturation"),point(2,2,98,"saturation")],0,1000),98)
