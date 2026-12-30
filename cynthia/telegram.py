"""Optional single-owner Telegram Bot API adapter. No default bot or network worker."""
import asyncio
import logging
import re
import time

import httpx


def cursor(store, route):
    with store._transaction() as db:
        row = db.execute("SELECT offset FROM telegram_offsets WHERE route=?", (route,)).fetchone()
        return row[0] if row else 0


def advance(store, route, offset):
    with store._transaction(write=True) as db:
        db.execute("""INSERT INTO telegram_offsets VALUES (?,?) ON CONFLICT(route)
                      DO UPDATE SET offset=MAX(offset,excluded.offset)""", (route,offset))


class Telegram:
    channel = "telegram"
    def __init__(self, token, owner_id, *, transport=None):
        if not re.fullmatch(r"[1-9][0-9]{0,19}:[A-Za-z0-9_-]{12,128}",token):
            raise ValueError("Invalid bot credential")
        if type(owner_id) is not int or not 0 < owner_id < 2**52:
            raise ValueError("Invalid private recipient")
        self.owner_id = owner_id
        self.route = token.split(":",1)[0] + ":" + str(owner_id)
        self._token = token
        self.transport = transport or httpx.AsyncHTTPTransport(retries=0,trust_env=False)

    async def _call(self, method, data):
        # Use a fixed HTTPS origin without redirect handling or client URL access logs.
        request = httpx.Request("POST","https://api.telegram.org/bot"+self._token+"/"+method,json=data)
        async with asyncio.timeout(35 if method=="getUpdates" else 12):
            response = await self.transport.handle_async_request(request)
            try:
                await response.aread()
                return response.status_code, response.json()
            finally:
                await response.aclose()

    async def send(self, text, remote_id=None):
        # One dispatch per reply. Keep the full text in the shared timeline.
        if len(text) > 4096:
            text = text[:4000] + "\n…请在 CCR 查看完整回复。"
        status, body = await self._call("sendMessage", {"chat_id":self.owner_id,"text":text})
        if status == 200 and body.get("ok") is True:
            result = body.get("result", {})
            chat = result.get("chat", {})
            if chat.get("type") == "private" and chat.get("id")==self.owner_id and result.get("message_id"):
                return "sent", 0
        if status == 429 and body.get("ok") is False:
            delay = body.get("parameters",{}).get("retry_after")
            if type(delay) is int and 1 <= delay <= 300:
                return "rate_limited", delay
        if 400 <= status < 500 and body.get("ok") is False:
            return "failed", 0
        return "unknown", 0

    def private_text(self, update):
        msg = update.get("message")
        if not isinstance(msg,dict):
            return None
        chat, sender = msg.get("chat") or {}, msg.get("from") or {}
        if (chat.get("type") != "private" or chat.get("id") != self.owner_id
                or sender.get("id") != self.owner_id or sender.get("is_bot") is not False):
            return None
        text = msg.get("text")
        if (type(msg.get("date")) is not int or not -60 <= time.time()-msg["date"] < 3600
                or not isinstance(text,str) or not text.strip() or len(text)>4096
                or text.startswith("/")):
            return None
        return text

    async def receive(self, runtime, binding):
        offset = await asyncio.to_thread(cursor, runtime.store, self.route)
        code, data = await self._call("getUpdates", dict(offset=offset,limit=50,timeout=20,
                                                       allowed_updates=["message"]))
        if code != 200 or data.get("ok") is not True or not isinstance(data.get("result"),list):
            raise RuntimeError("Telegram polling unavailable")
        for update in data["result"]:
            uid = update.get("update_id")
            if type(uid) is not int or not offset <= uid < 2**63-1:
                continue
            text = self.private_text(update)
            if text:
                # Cursor and the inbound message commit together, including on crash/replay.
                await runtime.submit(binding, "telegram:"+self.route+":"+str(uid), text,
                                     telegram=(self.route, uid+1))
            else:
                await runtime.write(advance,runtime.store,self.route,uid+1)
            offset = uid+1

    async def poll(self, runtime, binding):
        while True:
            try:
                await self.receive(runtime,binding)
                await asyncio.sleep(.2)
            except Exception as exc:
                logging.getLogger(__name__).warning("Telegram receive failed (%s)",type(exc).__name__)
                await asyncio.sleep(10)
