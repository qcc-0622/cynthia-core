"""P2 budget, private summarization and invalidation via the public chat API."""

import asyncio
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from cynthia import versions
from cynthia.context import Window
from cynthia.integration import SummaryPolicy
from cynthia.store import Store, _LEDGER_SCHEMA, _SCHEMA
from .lab import Lab

POLICY = SummaryPolicy("economy")


class SummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lab = Lab(Path(tmp.name) / "test.db")
        self.db = Store(self.lab.path)
        self.enterContext(patch("cynthia.context.RECENT_PAIRS", 1))

    def cached(self):
        with closing(sqlite3.connect(self.lab.path)) as conn:
            return conn.execute("SELECT through_seq,text FROM rolling_summary").fetchone()

    async def chat(self, number, text=None, **kwargs):
        tid = await self.lab.send(text or f"话题{number}", key=str(number))
        return tid, await self.lab.wait(tid, **kwargs)

    def calls(self, purpose):
        return [r for r in self.lab.calls if r["purpose"] == purpose]

    async def test_incremental_summary_after_restart_is_separate_from_export_and_chat(self):
        async with self.lab.run(summary=POLICY, delay=60) as client:
            await self.chat(1)
            await self.chat(2)
            self.assertEqual(self.calls("summary"), [])
            tid, details = await self.chat(3)
            self.assertEqual(self.cached(), (2, "话题1。"))
            self.assertEqual([row["purpose"] for row in details["usage"]], ["summary", "chat"])
            self.assertEqual([row["model_ref"] for row in details["usage"]], ["economy", "demo"])
            self.assertTrue(all(row["state"] == "settled" for row in details["usage"]))
            self.assertTrue(all(row["first_delta_ms"] >= 0 for row in details["usage"]))
            self.assertEqual(len(set(row["attempt_id"] for row in details["usage"])), 2)
            msg = self.calls("chat")[-1]
            self.assertEqual(str(msg).count("话题1"), 1)
            self.assertEqual(str(msg).count("话题2"), 1)
            self.assertNotIn("话题1", str(msg["system"]))
            self.assertNotIn("测试人设", str(self.calls("summary")))
            self.assertNotIn("测试记忆", str(self.calls("summary")))
            for path in ["/v1/messages", "/v1/events?follow=false", f"/v1/turns/{tid}/activity"]:
                self.assertNotIn("话题1。", (await client.get(path)).text)
        async with self.lab.run(summary=POLICY):
            await self.chat(4, memory="delivered")
            self.assertEqual(self.cached(), (4, "话题1。话题2。"))
            source = json.loads(self.calls("summary")[-1]["messages"][0]["content"][0]["text"])
            self.assertEqual(source["previous"], "话题1。")
            self.assertEqual([p["user"] for p in source["pairs"]], ["话题2"])
            self.assertEqual(len(self.lab.queries), 4)
            self.assertEqual(len(self.lab.exports), 1)
            self.assertNotIn("话题1", str(self.lab.exports))

    async def test_delete_covered_pair_rebuilds_from_survivors(self):
        async with self.lab.run(summary=POLICY) as client:
            tid, _ = await self.chat(1)
            await self.chat(2)
            await self.chat(3)
            self.assertIsNotNone(self.cached())
            result = await client.delete(f"/v1/turns/{tid}?version=1")
            self.assertEqual(result.status_code, 200)
            self.assertIsNone(self.cached())
            await self.chat(4)
            self.assertEqual(self.cached(), (4, "话题2。"))
            self.assertNotIn("话题1", str(self.lab.calls[-2:]))

    async def test_regenerating_former_summary_source_never_uses_own_old_answer(self):
        async with self.lab.run(summary=POLICY) as client:
            turns = [(await self.chat(i))[0] for i in (1, 2, 3)]
            self.assertEqual(self.cached()[0], 2)
            for tid in reversed(turns[1:]):
                result = await client.delete(f"/v1/turns/{tid}?version=1")
                self.assertEqual(result.status_code, 200)
            self.assertIsNotNone(self.cached())
            request = await client.post(f"/v1/turns/{turns[0]}/regenerate",
                                        json={"version": 1, "request_id": "redo"})
            self.assertEqual(request.status_code, 202)
            await self.lab.wait(turns[0])
            self.assertNotIn("【对话摘要】", str(self.lab.calls[-1]))
            self.assertEqual(str(self.lab.calls[-1]).count("话题1"), 1)
            self.assertIsNone(self.cached())

    async def test_reselect_covered_answer_invalidates_and_refolds(self):
        async def gateway(req):
            response = await self.lab.gateway(req)
            if len(self.lab.calls) == 2:
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                      text=response.text.replace("祝你顺利，结束了再聊！", "换一个答案"))
            return response

        async with self.lab.run(summary=POLICY, gateway=gateway, delay=60) as client:
            tid, _ = await self.chat(1)
            url = "/v1/turns/" + tid
            result = await client.post(url + "/regenerate", json={"version": 1, "request_id": "r"})
            self.assertEqual(result.status_code, 202)
            await self.lab.wait(tid)
            await self.chat(2)
            await self.chat(3)
            self.assertIn("换一个答案", str(self.calls("summary")[-1]))
            reply = await client.post(url + "/select", json={"version": 2, "target_version": 1})
            self.assertEqual(reply.status_code, 200)
            self.assertIsNone(self.cached())
            await self.chat(4)
            self.assertNotIn("换一个答案", str(self.calls("summary")[-1]))
            self.assertIn("祝你顺利", str(self.calls("summary")[-1]))

    async def test_reuse_a_frozen_prefix_without_calling_every_turn(self):
        with patch("cynthia.context.RECENT_PAIRS", 5):
            async with self.lab.run(summary=POLICY):
                for i in range(1, 10):
                    await self.chat(i)
                self.assertEqual(len(self.calls("summary")), 1)
                self.assertEqual(self.cached()[0], 8)
                for i in range(1, 10):
                    self.assertEqual(str(self.calls("chat")[-1]).count(f"话题{i}"), 1)

    async def test_timeout_keeps_chat_and_blocks_unresolved_summary_replays(self):
        async def slow(request):
            response = await self.lab.gateway(request)
            if json.loads(request.content)["purpose"] == "summary":
                await asyncio.sleep(10)
            return response

        async with self.lab.run(gateway=slow, summary=SummaryPolicy("cheap", timeout=0.02)):
            await self.chat(1)
            await self.chat(2)
            with self.assertLogs("cynthia.runtime", level="WARNING"):
                tid, activity = await self.chat(3)
            self.assertEqual([row["billing"] for row in activity["usage"]], ["pending", "settled"])
            self.assertIn("【较早对话节选】", str(self.calls("chat")[-1]))
            await self.chat(4)
            self.assertEqual(len(self.calls("summary")), 1)
            self.assertIsNone(self.cached())
        async with self.lab.run(summary=POLICY):
            activity = await self.lab.wait(tid, billing="settled")
            self.assertIsNone(activity["usage"][0]["first_delta_ms"])
            self.assertEqual(len(self.lab.lookups), 1)
            self.assertEqual(len(self.calls("summary")), 1)
            self.assertIsNone(self.cached())

    async def test_pause_while_summarizing_discards_text_but_settles_charge(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def slow(request):
            response = await self.lab.gateway(request)
            if json.loads(request.content)["purpose"] == "summary":
                started.set()
                await release.wait()
            return response

        async with self.lab.run(summary=POLICY, gateway=slow) as client:
            await self.chat(1)
            await self.chat(2)
            tid = await self.lab.send("话题3", key="3")
            await asyncio.wait_for(started.wait(), 2)
            await client.put("/v1/memory", json={"paused": True})
            release.set()
            activity = await self.lab.wait(tid)
            self.assertEqual([r["billing"] for r in activity["usage"]], ["settled", "settled"])
            self.assertIsNone(activity["memory"])
            self.assertIsNone(self.cached())
            self.assertNotIn("【对话摘要】", str(self.calls("chat")[-1]))
            self.assertNotIn("话题3", self.lab.queries)

    async def test_too_large_current_message_fails_before_optional_calls(self):
        async with self.lab.run(summary=POLICY, window=Window(1100, 150)):
            tid, details = await self.chat(1, "超" * 400, state="failed")
            self.assertEqual(self.db.turn(tid)["error_code"], "context_overflow")
            self.assertEqual(details["usage"], [])
            self.assertFalse(self.lab.calls)
            self.assertFalse(self.lab.queries)
            await self.chat(2)
            self.assertEqual(len(self.lab.calls), 1)

    async def test_window_forces_whole_pair_eviction_and_preserves_current_message(self):
        window = Window(1200, 150)
        with patch("cynthia.context.RECENT_PAIRS", 12):
            async with self.lab.run(summary=POLICY, window=window):
                await self.chat(1, "长" * 190)
                await self.chat(2, "新" * 180)
                self.assertEqual(len(self.calls("summary")), 1)
                for payload in self.calls("chat"):
                    self.assertGreaterEqual(window.remaining(payload), 0)
                latest = self.calls("chat")[-1]["messages"]
                self.assertEqual(len(latest), 1)
                self.assertEqual(latest[0]["content"][-1]["text"], "新" * 180)

    async def test_sensitive_fields_excluded_from_optional_calls(self):
        secret = "api_key = demo-private"
        async with self.lab.run(summary=POLICY):
            tid, details = await self.chat(1, secret)
            self.assertTrue(self.db.turn(tid)["memory_disabled"])
            self.assertIsNone(details["memory"])
            self.assertEqual(self.calls("chat")[0]["messages"][-1]["content"][-1]["text"], secret)
            await self.chat(2)
            await self.chat(3)
            await self.chat(4, memory="delivered")
            self.assertNotIn("demo-private", str(self.calls("summary")))
            self.assertNotIn("demo-private", str(self.lab.exports))
            self.assertNotIn(secret, self.lab.queries)
            self.assertIn("话题2", str(self.calls("summary")))

    async def test_oversized_old_exchange_does_not_stall_future_summaries(self):
        policy = SummaryPolicy("cheap", window=Window(1400, 256))
        async with self.lab.run(summary=policy):
            await self.chat(1, "很长的对话" * 1000)
            await self.chat(2)
            await self.chat(3)
            self.assertEqual(self.cached()[0], 2)
            request = self.calls("summary")[0]
            self.assertGreaterEqual(policy.window.remaining(request), 0)
            source = json.loads(request["messages"][0]["content"][0]["text"])
            self.assertTrue(source["pairs"][0]["excerpt"])
            self.assertIn("祝你顺利", source["pairs"][0]["assistant"])
            await self.chat(4)
            self.assertEqual(self.cached()[0], 4)
            self.assertIn("话题2", self.cached()[1])

    async def test_sensitive_model_outputs_cannot_be_persisted_as_memory_or_summary(self):
        async def gateway(req):
            response = await self.lab.gateway(req)
            body = response.text.replace("话题1。", "password: demo-private")
            if len(self.calls("chat")) == 3:
                body = body.replace("祝你顺利，结束了再聊！", "验证码是123456")
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=body)

        async with self.lab.run(summary=POLICY, gateway=gateway):
            await self.chat(1, memory="delivered")
            await self.chat(2, memory="delivered")
            tid, details = await self.chat(3)
            self.assertIsNone(self.cached())
            self.assertIsNone(details["memory"])
            self.assertTrue(self.db.turn(tid)["memory_disabled"])
            self.assertEqual(len(self.lab.exports), 2)
            self.assertNotIn("demo-private", str(self.lab.calls[-1]))

    async def test_cache_metrics_use_total_input_and_null_when_no_sample(self):
        async def gateway(req):
            response = await self.lab.gateway(req)
            body = response.text.replace('"input":100', '"input":0')
            if len(self.lab.calls) == 2:
                body = body.replace('"cache_read":0', '"cache_read":30')
                body = body.replace('"cache_write":0', '"cache_write":10')
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=body)

        async with self.lab.run(gateway=gateway):
            _, first = await self.chat(1)
            _, second = await self.chat(2)
            self.assertIsNone(first["usage"][0]["cache_ratio"])
            self.assertEqual(second["usage"][0]["cache_ratio"], 0.75)

    async def test_v3_upgrade_preserves_ledger_and_does_not_invent_summaries(self):
        with closing(sqlite3.connect(self.lab.path)) as db:
            db.executescript(_SCHEMA + _LEDGER_SCHEMA + """
                INSERT INTO deployment VALUES (1,'integration');
                INSERT INTO turns(id,state,attempt_id) VALUES ('t','failed','a');
                INSERT INTO usage(attempt_id,turn_id,model_ref,recall_state)
                VALUES ('a','t','old','empty');
                COMMIT;
            """ + versions.SCHEMA)
        self.db.initialize(mode="integration")
        self.assertEqual(self.db.usage()[0]["purpose"], "chat")
        self.assertEqual(self.db.pending_usage(), ["a"])
        self.assertIsNone(self.cached())
