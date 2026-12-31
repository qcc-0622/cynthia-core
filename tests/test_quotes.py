"""Quote v2: user sentence quotes and verified assistant quotes."""

import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from cynthia import quotes
from cynthia.api import create_app

BINDINGS = {"owner-token": "phone"}
PHONE = {"Authorization": "Bearer owner-token"}


class Units(unittest.TestCase):
    def test_utf16_offsets(self):
        text = "好😀ab"
        self.assertEqual(quotes.u16(text), 5)
        self.assertEqual(quotes.slice16(text, 1, 3), "😀")
        self.assertIsNone(quotes.slice16(text, 1, 2))  # Half a surrogate pair.
        self.assertIsNone(quotes.slice16(text, 0, 9))

    def test_match_exact_then_normalized_and_most_recent(self):
        older = ("a" * 32, "今天，我去了公园。然后吃了饭！")
        newer = ("b" * 32, "😀 我去了 公园")
        self.assertEqual(quotes.match([newer, older], "然后吃了饭"),
                         {"source_message_id": "a" * 32, "text": "然后吃了饭", "start": 9, "end": 14})
        # Whitespace, punctuation and full-width differences are tolerated; newest wins.
        found = quotes.match([newer, older], "我去了公园")
        self.assertEqual(found["source_message_id"], "b" * 32)
        self.assertEqual(found["text"], "我去了 公园")
        self.assertEqual(quotes.slice16(newer[1], found["start"], found["end"]), found["text"])
        self.assertEqual(quotes.match([("c" * 32, "ＡＢＣ测试")], "abc测试")["text"], "ＡＢＣ测试")
        self.assertIsNone(quotes.match([older], "编造的话"))
        self.assertIsNone(quotes.match([older], "。"))

    def filtered(self, chunks, candidates=(("a" * 32, "我今天面试有点紧张，不过还好"),), clock=None):
        out, found = [], []
        f = quotes.QuoteFilter(list(candidates), out.append, found.append,
                               **({"clock": clock} if clock else {}))
        for chunk in chunks:
            f.feed(chunk)
        f.close()
        return "".join(out), found

    def test_filter_passes_plain_text_immediately(self):
        out, f = [], []
        flt = quotes.QuoteFilter([], out.append, f.append)
        flt.feed("你好")
        self.assertEqual(out, ["你好"])
        flt.feed("<quote>x</quote>")
        self.assertEqual("".join(out), "你好<quote>x</quote>")

    def test_filter_extracts_verified_quote(self):
        text, found = self.filtered(["  <quo", "te>我今天面试有", "点紧张</quote>\n别担", "心。"])
        self.assertEqual(text, "别担心。")
        self.assertEqual(found, [{"source_message_id": "a" * 32, "text": "我今天面试有点紧张", "start": 0, "end": 9}])

    def test_filter_drops_unverified_quote(self):
        text, found = self.filtered(["<quote>你说你不紧张</quote>别担心。"])
        self.assertEqual((text, found), ("别担心。", []))

    def test_filter_gives_up_on_unclosed_or_slow_tag(self):
        text, found = self.filtered(["<quote>" + "长" * 250])
        self.assertEqual((text, found), ("长" * 250, []))
        now = [0.0]
        text, found = self.filtered(["<quote>我今天", "面试"], clock=lambda: now[0])
        self.assertEqual(text, "我今天面试")
        ticks = iter([0.0, 0.1, 2.0, 2.0])
        text, found = self.filtered(["<quote>我今", "天", "面试</quote>"], clock=lambda: next(ticks))
        self.assertEqual(found, [])
        self.assertEqual(text, "我今天面试</quote>")


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "core.db"
        self.contexts = []
        self.reply = "好的。"

    def client(self):
        async def model(messages):
            self.contexts.append(messages)
            yield self.reply

        return TestClient(create_app(self.path, BINDINGS, model=model))

    def send(self, client, key, content, status=202, **extra):
        response = client.post("/v1/messages", headers=PHONE,
                               json={"client_message_id": key, "content": content, **extra})
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def wait(self, client, turn_id):
        deadline = time.monotonic() + 4
        while client.get("/v1/turns/" + turn_id, headers=PHONE).json()["state"] != "completed":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)

    def extras(self, turn_id):
        from cynthia import media
        from cynthia.store import Store
        with Store(self.path)._transaction() as db:
            return media.context_blocks(db, turn_id)

    def messages(self, client):
        return client.get("/v1/messages", headers=PHONE).json()["messages"]

    def test_user_quote_validated_corrected_and_stored(self):
        self.reply = "第一句。😀第二句很长。第二句很长。"
        with self.client() as client:
            first = self.send(client, "1", "开始")
            self.wait(client, first["turn_id"])
            answer = self.messages(client)[1]
            quote = {"source_message_id": answer["id"], "text": "第二句很长。", "start": 6, "end": 12}
            receipt = self.send(client, "2", "怎么讲", quote=quote)
            self.assertEqual(receipt["quote"], quote)
            self.wait(client, receipt["turn_id"])
            row = self.messages(client)[2]
            self.assertEqual(row["reply_to"], answer["id"])
            self.assertEqual(row["quote"], {**quote, "source_role": "assistant", "source_deleted": False})
            self.assertEqual(self.extras(receipt["turn_id"])[0]["text"],
                             "【用户引用了你之前说的一段话，仅作参考】\n「第二句很长。」")
            # Wrong offsets are moved to the nearest real occurrence.
            fixed = self.send(client, "3", "再说", quote={**quote, "start": 12, "end": 14})
            self.assertEqual((fixed["quote"]["start"], fixed["quote"]["end"]), (12, 18))
            self.wait(client, fixed["turn_id"])
            bad = client.post("/v1/messages", headers=PHONE, json={
                "client_message_id": "4", "content": "x", "quote": {**quote, "text": "没有这句"}})
            self.assertEqual((bad.status_code, bad.json()["code"]), (422, "quote_mismatch"))
            other = client.post("/v1/messages", headers=PHONE, json={
                "client_message_id": "5", "content": "x", "quote": quote, "reply_to": first["message_id"]})
            self.assertEqual(other.status_code, 422)
            missing = client.post("/v1/messages", headers=PHONE, json={
                "client_message_id": "6", "content": "x", "quote": {**quote, "source_message_id": "f" * 32}})
            self.assertEqual(missing.status_code, 404)
            # Idempotent replay compares source and text, not the corrected offsets.
            self.assertEqual(self.send(client, "3", "再说", 200, quote={**quote, "start": 12, "end": 14}), fixed)
            conflict = client.post("/v1/messages", headers=PHONE, json={
                "client_message_id": "3", "content": "再说", "quote": {**quote, "text": "第一句。"}})
            self.assertEqual(conflict.status_code, 409)

    def test_long_quote_truncated_in_prompt_only(self):
        self.reply = "长" * 500
        with self.client() as client:
            first = self.send(client, "1", "开始")
            self.wait(client, first["turn_id"])
            answer = self.messages(client)[1]
            quote = {"source_message_id": answer["id"], "text": "长" * 400, "start": 0, "end": 400}
            receipt = self.send(client, "2", "嗯", quote=quote)
            self.wait(client, receipt["turn_id"])
            self.assertEqual(self.messages(client)[2]["quote"]["text"], "长" * 400)
            self.assertTrue(self.extras(receipt["turn_id"])[0]["text"].endswith("「" + "长" * 300 + "…」"))

    def test_edit_keeps_or_drops_quote(self):
        self.reply = "甲。乙。"
        with self.client() as client:
            first = self.send(client, "1", "开始")
            self.wait(client, first["turn_id"])
            answer = self.messages(client)[1]
            quote = {"source_message_id": answer["id"], "text": "乙。", "start": 2, "end": 4}
            sent = self.send(client, "2", "原话", quote=quote)
            self.wait(client, sent["turn_id"])
            edited = self.send(client, "3", "改过的话", replace={"turn_id": sent["turn_id"], "version": 1})
            self.assertEqual(edited["quote"], quote)
            self.wait(client, edited["turn_id"])
            rows = self.messages(client)
            self.assertEqual([r["content"] for r in rows], ["开始", "甲。乙。", "改过的话", "甲。乙。"])
            self.assertEqual(rows[2]["quote"]["text"], "乙。")
            self.assertEqual(rows[2]["reply_to"], answer["id"])
            self.assertEqual(self.send(client, "3", "改过的话", 200,
                                       replace={"turn_id": sent["turn_id"], "version": 1}), edited)
            dropped = self.send(client, "4", "不引用了", quote=None,
                                replace={"turn_id": edited["turn_id"], "version": 1})
            self.assertIsNone(dropped["quote"])
            self.wait(client, dropped["turn_id"])
            self.assertNotIn("quote", self.messages(client)[2])

    def test_assistant_quote_event_storage_and_versions(self):
        with self.client() as client:
            self.reply = "<quote>我今天面试有点紧张</quote>\n别担心。"
            first = self.send(client, "1", "我今天面试有点紧张，不过还好")
            self.wait(client, first["turn_id"])
            rows = self.messages(client)
            self.assertEqual(rows[1]["content"], "别担心。")
            expected = {"source_message_id": first["message_id"], "text": "我今天面试有点紧张",
                        "start": 0, "end": 9, "source_role": "user", "source_deleted": False}
            self.assertEqual(rows[1]["quote"], expected)
            replay = client.get("/v1/events?follow=false", headers=PHONE).text
            self.assertNotIn("<quote>", replay)
            self.assertIn('"quote":{"source_message_id"', replay)
            self.reply = "<quote>编造</quote>重来一次。"
            turn = client.get("/v1/turns/" + first["turn_id"], headers=PHONE).json()
            client.post(f"/v1/turns/{first['turn_id']}/regenerate", headers=PHONE,
                        json={"request_id": "r1", "version": turn["version"]})
            deadline = time.monotonic() + 4
            while self.messages(client)[1]["version"] != 2:
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            self.assertEqual(self.messages(client)[1]["content"], "重来一次。")
            self.assertNotIn("quote", self.messages(client)[1])
            client.post(f"/v1/turns/{first['turn_id']}/select", headers=PHONE,
                        json={"version": 2, "target_version": 1})
            restored = self.messages(client)[1]
            self.assertEqual((restored["version"], restored["content"]), (3, "别担心。"))
            self.assertEqual(restored["quote"], expected)
            # Deleting the turn clears its quote snapshots.
            client.delete(f"/v1/turns/{first['turn_id']}?version=3", headers=PHONE)
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(self.path)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM quotes").fetchone()[0], 0)

    def test_quoted_source_deleted_flag(self):
        self.reply = "甲。"
        with self.client() as client:
            first = self.send(client, "1", "开始")
            self.wait(client, first["turn_id"])
            answer = self.messages(client)[1]
            second = self.send(client, "2", "嗯", quote={"source_message_id": answer["id"], "text": "甲。",
                                                        "start": 0, "end": 2})
            self.wait(client, second["turn_id"])
            # Delete the older turn directly in storage: the API only deletes the latest.
            from cynthia.store import Store
            store = Store(self.path)
            with store._transaction(write=True) as db:
                store._erase(db, first["turn_id"], 1)
            row = self.messages(client)[0]
            self.assertEqual(row["quote"]["source_deleted"], True)
            self.assertEqual(row["quote"]["text"], "甲。")


if __name__ == "__main__":
    unittest.main()


class ServicePathTests(unittest.IsolatedAsyncioTestCase):
    async def test_guidance_quote_event_and_history_without_tags(self):
        import json
        import httpx
        from cynthia.api import sse
        from .lab import Lab

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        lab = Lab(Path(tmp.name) / "core.db")
        long_text = "我今天面试有点紧张，不过面试官人很好，最后还问了我周末的安排，我说想去海边走走看看日落。"
        replies = iter(["<quote>我今天面试有点紧张</quote>\n别担心。", "<quote>不存在</quote>好的。"])
        calls = []

        async def gateway(request):
            data = json.loads(request.content)
            calls.append(data)
            receipt = {"attempt_id": data["attempt_id"], "stop": "end_turn", "model": data["model_ref"],
                       "input": 1, "cache_read": 0, "cache_write": 0, "output": 1,
                       "unit": "CNY", "amount_micros": 1, "billing": "settled"}
            text = next(replies)
            body = "".join(sse("text.delta", {"text": text[i:i + 3]}) for i in range(0, len(text), 3))
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text=body + sse("inference.completed", receipt))

        async with lab.run(gateway=gateway, delay=None) as client:
            first = await lab.send(long_text)
            await lab.wait(first)
            second = await lab.send("嗯", key="2")
            await lab.wait(second)
            rows = (await client.get("/v1/messages")).json()["messages"]
        self.assertEqual([r["content"] for r in rows], [long_text, "别担心。", "嗯", "好的。"])
        self.assertEqual(rows[1]["quote"]["text"], "我今天面试有点紧张")
        self.assertNotIn("quote", rows[3])
        self.assertIn(quotes.GUIDANCE, [b["text"] for b in calls[0]["messages"][-1]["content"]])
        self.assertNotIn(quotes.GUIDANCE, str(calls[0]["system"]) + str(calls[1]))
        self.assertNotIn("<quote>", str(calls[1]["messages"]))


class LiveQuoteEvent(unittest.IsolatedAsyncioTestCase):
    async def test_quote_precedes_parts_and_replays_on_reconnect(self):
        import asyncio
        from types import SimpleNamespace
        from cynthia.api import stream
        from cynthia.store import Store
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "core.db")
            store.initialize()
            tid = store.submit("phone", "1", "hi")[0]["turn_id"]
            job = store.claim()
            quote = {"turn_id": tid, "attempt_id": job["attempt_id"], "source_message_id": "a" * 32,
                     "text": "hi", "start": 0, "end": 2}
            runtime = SimpleNamespace(active=(tid, None), attempt=job["attempt_id"], preview=["好"],
                                      quote=quote, changed=asyncio.Event(), store=store)
            for _ in range(2):
                cursor = store.event_page(0)[0][-1]["id"]
                frames = stream(runtime, cursor, store.event_page(cursor), runtime.changed, True)
                first = await asyncio.wait_for(anext(frames), 2)
                second = await asyncio.wait_for(anext(frames), 2)
                await frames.aclose()
                self.assertTrue(first.startswith("event: quote\n"), first)
                self.assertIn('"text":"hi"', first)
                self.assertTrue(second.startswith("event: text.delta\n"), second)
