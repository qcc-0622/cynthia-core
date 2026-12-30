"""Single-owner text adapters. Inject transports for isolated tests, never follow redirects."""
import asyncio
import base64
import json
import logging
import re
import secrets
import time
from datetime import datetime
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .store import Conflict

log = logging.getLogger(__name__)


def _fresh(timestamp, ttl=3600):
    return type(timestamp) in (int, float) and -60 <= time.time() - timestamp < ttl


def _account(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9@_.-]{1,128}",value):
        raise ValueError("Expected a bound bot or private user id")
    return value


class PrivateBot:
    def __init__(self, app, user, secret, transport):
        if not isinstance(secret,str) or not secret.isascii() or not secret.isprintable() or not secret.strip():
            raise ValueError("Missing bot credential")
        self.app = _account(app)
        self.user = _account(user)
        self.route = f"{self.channel}:{self.app}:{self.user}"
        self._secret = secret
        self.transport = transport or httpx.AsyncHTTPTransport(retries=0,trust_env=False)
        self.connected = False

    async def request(self, method, url, headers, body=None, timeout=15):
        request = httpx.Request(method, url, headers=headers, json=body)
        async with asyncio.timeout(timeout):
            response = await self.transport.handle_async_request(request)
            try:
                await response.aread()
                data = response.json()
                if not isinstance(data,dict):
                    raise ValueError("Unexpected bot response")
                return response.status_code, data
            finally:
                await response.aclose()

    async def accept(self, runtime, binding, mid, text):
        if (not isinstance(text,str) or not text.strip() or len(text)>4096
                or not isinstance(mid,str) or not mid or len(mid)>256 or not mid.isprintable()):
            return False
        try:
            await runtime.submit(binding, self.route+":"+mid, text,
                                 channel_input=(self.channel,self.route,mid))
        except Conflict:
            return False
        return True

    async def poll(self, runtime, binding):
        while True:
            try:
                await self.receive(runtime,binding)
                await asyncio.sleep(.25)
            except Exception as exc:
                self.connected = False
                log.warning("%s private channel unavailable (%s)",self.channel,type(exc).__name__)
                await asyncio.sleep(10)


class QQ(PrivateBot):
    """QQ Open Platform C2C events. Requires a bot with WebSocket and messaging grants."""
    channel = "qq"
    api = "https://api.sgroup.qq.com"

    def __init__(self, app_id, user_openid, secret, *, transport=None, websocket=None,
                 allow_initiative=False):
        super().__init__(app_id,user_openid,secret,transport)
        self.socket = websocket
        self.allow_initiative = allow_initiative
        self._token = None
        self.valid_until = 0
        self._lock = asyncio.Lock()
        self._recent = {}

    def available(self):
        return self.connected and self.allow_initiative

    async def auth(self):
        async with self._lock:
            if self.valid_until <= time.monotonic():
                code, data = await self.request("POST","https://bots.qq.com/app/getAppAccessToken",{},
                                                {"appId":self.app,"clientSecret":self._secret})
                if code != 200 or not data.get("access_token"):
                    raise ValueError("Bot login unavailable")
                self._token = data["access_token"]
                self.valid_until = time.monotonic()+max(1,int(data["expires_in"])-60)
            return {"Authorization":"QQBot "+self._token, "X-Union-Appid":self.app}

    async def event(self,runtime,binding,packet):
        if packet.get("op") != 0 or packet.get("t") != "C2C_MESSAGE_CREATE":
            return
        msg = packet.get("d") or {}
        author = msg.get("author") or {}
        user = author.get("user_openid") or author.get("id")
        if user != self.user or author.get("bot") or msg.get("group_openid") or msg.get("guild_id"):
            return
        try:
            stamp = datetime.fromisoformat(msg["timestamp"])
            if stamp.tzinfo is None or not _fresh(stamp.timestamp(),300):
                return
        except (ValueError,TypeError,KeyError):
            return
        mid = msg.get("id")
        if not isinstance(mid,str) or not mid or len(mid)>256:
            return
        self._recent = {k:v for k,v in self._recent.items() if _fresh(v,300)}
        self._recent[mid] = stamp.timestamp()
        await self.accept(runtime,binding,mid,msg.get("content"))

    async def receive(self, runtime, binding):
        headers = await self.auth()
        code, data = await self.request("GET",self.api+"/gateway",headers)
        url = data.get("url","")
        parts = urlsplit(url)
        if code != 200 or parts.scheme!="wss" or parts.netloc!="api.sgroup.qq.com":
            raise ValueError("Invalid QQ event origin")
        if self.socket is None:
            from websockets.asyncio.client import connect
            factory = connect
        else:
            factory = self.socket
        async with factory(url,proxy=None,max_size=262144,open_timeout=12) as socket:
            if self.socket is None and (socket.request is None or
                    socket.request.headers.get("Host") != parts.netloc):
                raise ValueError("Unexpected WebSocket origin")
            hello = json.loads(await asyncio.wait_for(socket.recv(),15))
            if hello.get("op")!=10:
                raise ValueError("Expected hello")
            interval = max(1,min(90,hello["d"]["heartbeat_interval"]/1000))
            await socket.send(json.dumps({"op":2,"d":{"token":headers["Authorization"],
                "intents":1<<25, "shard":[0,1],"properties":{"os":"linux","browser":"ccr","device":"ccr"}}}))
            seq = None
            waiting = False
            beat = time.monotonic()+interval
            try:
                while time.monotonic() < self.valid_until:
                    if time.monotonic() >= beat:
                        if waiting:
                            raise TimeoutError
                        await socket.send(json.dumps({"op":1,"d":seq}))
                        waiting = True
                        beat = time.monotonic()+interval
                    try:
                        raw = await asyncio.wait_for(socket.recv(),max(.01,beat-time.monotonic()))
                    except TimeoutError:
                        continue
                    event = json.loads(raw)
                    if event.get("op") in (7,9):
                        raise ConnectionError
                    if event.get("op")==11:
                        waiting=False
                    if event.get("s") is not None:
                        seq=event["s"]
                    if event.get("t")=="READY":
                        self.connected=True
                    await self.event(runtime,binding,event)
            finally:
                self.connected=False

    async def send(self,text,remote_id=None):
        body={"msg_type":0,"content":text if len(text)<=2000 else text[:1970]+"…请在手机端查看全文。"}
        if remote_id is not None:
            if not _fresh(self._recent.get(remote_id),300):
                return "skipped",0
            body.update(msg_id=remote_id,msg_seq=1)
        elif not self.available():
            return "skipped",0
        code, data = await self.request("POST",f"{self.api}/v2/users/{self.user}/messages",await self.auth(),body)
        if code==200 and data.get("id"):
            return "sent",0
        if 400<=code<500 and data.get("code"):
            return "failed",0
        return "unknown",0


class WeChat(PrivateBot):
    """Weixin iLink text only. Context tokens live in memory and expire conservatively."""
    channel = "wechat"
    api = "https://ilinkai.weixin.qq.com/ilink/bot/"

    def __init__(self, bot_id, user_id, token, *, transport=None, allow_initiative=False):
        super().__init__(bot_id,user_id,token,transport)
        self.allow_initiative = allow_initiative
        self._cursor = ""
        self._contexts = {}

    def available(self):
        return self.allow_initiative and self.connected and any(_fresh(stamp) for stamp,_ in self._contexts.values())

    async def _post(self, method, body):
        uin = base64.b64encode(str(secrets.randbits(32)).encode()).decode()
        headers = {"AuthorizationType":"ilink_bot_token","Authorization":"Bearer "+self._secret,"X-WECHAT-UIN":uin}
        return await self.request("POST",self.api+method,headers,
                                  dict(body,base_info={"channel_version":"1.0.2"}),
                                  50 if method=="getupdates" else 15)

    async def receive(self, runtime, binding):
        code,data = await self._post("getupdates",{"get_updates_buf":self._cursor})
        if code!=200 or data.get("ret")!=0 or data.get("errcode",0)!=0:
            raise ValueError("iLink unavailable")
        self.connected=True
        for msg in data.get("msgs",[]):
            if (msg.get("message_type")!=1 or msg.get("from_user_id")!=self.user
                    or msg.get("to_user_id") not in (None,"",self.app)
                    or msg.get("group_id") or msg.get("room_id") or msg.get("chatroom_id")):
                continue
            context = msg.get("context_token")
            stamp = msg.get("create_time_ms")
            mid = msg.get("message_id")
            if (not isinstance(context,str) or not context or len(context)>4096 or type(stamp)!=int
                    or not _fresh(stamp/1000) or type(mid) not in (int,str) or not mid):
                continue
            text = next(((item.get("text_item") or {}).get("text") for item in msg.get("item_list",[])
                         if item.get("type")==1),None)
            if not isinstance(text,str) or not text.strip() or len(text)>4096 or len(str(mid))>256:
                continue
            self._contexts = {k:v for k,v in self._contexts.items() if _fresh(v[0])}
            self._contexts.setdefault(str(mid),(stamp/1000,context))
            await self.accept(runtime,binding,str(mid),text)
        self._cursor = data.get("get_updates_buf") or self._cursor

    async def send(self,text,remote_id=None):
        if remote_id is None:
            if not self.available():
                return "skipped",0
            remote_id = max(self._contexts,key=lambda key:self._contexts[key][0])
        pair = self._contexts.get(remote_id)
        if not pair or not _fresh(pair[0]):
            return "skipped",0
        msg = {"from_user_id":"","to_user_id":self.user,"message_type":2,"message_state":2,
               "context_token":pair[1], "client_id":"ccr-"+uuid4().hex,
               "item_list":[{"type":1,"text_item":{"text":text if len(text)<=4000 else text[:3960]+"…请在手机端查看全文。"}}]}
        code,data = await self._post("sendmessage",{"msg":msg})
        if code==200 and data.get("ret")==0 and data.get("errcode",0)==0:
            return "sent",0
        if code<500 and (data.get("ret") or data.get("errcode")):
            return "failed",0
        return "unknown",0
