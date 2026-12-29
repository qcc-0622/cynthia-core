"""T06/T07. Real SQLite transactions and synthetic model/MCP transports only."""

import asyncio
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from cynthia.store import Conflict, NotFound, StaleTurn, Store
from .lab import Lab


class VersionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = Lab(Path(directory.name) / "lab.db")

    async def test_two_devices_regenerate_once_select_and_sync(self):
        lab = self.lab

        async def varied(request):
            reply = await lab.gateway(request)
            if len(lab.calls) == 2:
                return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                      text=reply.text.replace("祝你顺利，结束了再聊！", "第二个版本的完整回答。"))
            return reply

        async with lab.run(gateway=varied, delay=60) as client:
            tid = await lab.send("下午去面试")
            url = "/v1/turns/" + tid
            original = await lab.wait(tid, memory="pending")
            initial = (await client.get("/v1/messages")).json()
            request = {"version": 1, "request_id": "retry-1"}
            first, replay = await asyncio.gather(*(
                client.post(url + "/regenerate", json=request) for _ in range(2)
            ))
            self.assertEqual(sorted([first.status_code, replay.status_code]), [200, 202])
            self.assertEqual(first.json(), replay.json())
            details = await lab.wait(tid, memory="pending")
            self.assertEqual(len(details["usage"]), 2)
            self.assertEqual(details["memory"]["version"], 2)
            self.assertNotEqual(details["memory"]["id"], original["memory"]["id"])
            self.assertEqual(len(lab.calls[1]["messages"]), 1)
            self.assertNotEqual(lab.calls[0]["run_id"], lab.calls[1]["run_id"])
            self.assertEqual(lab.calls[1]["attempt_id"], first.json()["attempt_id"])
            other = {"Authorization": "Bearer device2"}
            versions = (await client.get(url + "/answers", headers=other)).json()
            self.assertEqual(versions["version"], 2)
            self.assertEqual([r["content"] for r in versions["answers"]],
                             ["祝你顺利，结束了再聊！", "第二个版本的完整回答。"])
            updated = (await client.get("/v1/messages", headers=other)).json()
            self.assertEqual(len(updated["messages"]), 2)
            self.assertEqual(updated["messages"][-1]["id"], initial["messages"][-1]["id"])
            self.assertEqual(updated["revision"], initial["revision"] + 1)
            self.assertEqual(updated["messages"][-1]["version"], 2)
            events = (await client.get("/v1/events?follow=false&after=4")).text
            self.assertIn("event: message.updated", events)
            self.assertNotIn("event: message.created", events)
            stale = await client.post(url + "/select", json={"version": 1, "target_version": 1})
            self.assertEqual(stale.status_code, 409)
            selected = await client.post(url + "/select", headers=other,
                                         json={"version": 2, "target_version": 1})
            self.assertEqual(selected.json()["version"], 3)
            self.assertEqual((await client.post(url + "/regenerate", json=request)).status_code, 200)
            await lab.wait(await lab.send("结束啦", device=2))
            self.assertEqual(len(lab.calls), 3)
            self.assertNotIn("第二个版本", str(lab.calls[-1]))
            self.assertEqual(lab.calls[-1]["messages"][1]["content"][0]["text"], "祝你顺利，结束了再聊！")
            self.assertNotIn("第二个版本", (await client.get("/v1/events?follow=false")).text)
            invalid = await client.post(url + "/regenerate", json={"version": 3, "request_id": "old"})
            self.assertEqual(invalid.status_code, 409)

    async def test_cancel_only_specific_regeneration_restores_original_and_unblocks_export(self):
        lab = self.lab
        started = asyncio.Event()

        async def gateway(request):
            response = await lab.gateway(request)
            if len(lab.calls) == 2:
                started.set()
                await asyncio.sleep(10)
            return response

        async with lab.run(gateway=gateway, delay=60) as client:
            tid = await lab.send("取消重新生成")
            url = "/v1/turns/" + tid
            await lab.wait(tid)
            queued = await client.post(url + "/regenerate", json={"version": 1, "request_id": "r"})
            attempt = queued.json()["attempt_id"]
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual((await client.post(url + "/cancel")).status_code, 409)
            self.assertEqual((await client.delete(url + "?version=1")).status_code, 409)
            cancelled = await client.post(url + "/cancel", params={"attempt_id": attempt})
            self.assertEqual(cancelled.json()["state"], "completed")
            self.assertEqual(cancelled.json()["regeneration"], "cancelled")
            db = Store(lab.path)
            self.assertIsNotNone(db.next_export_due())
            self.assertEqual(len(db.answers(tid)["answers"]), 1)
            await lab.wait(await lab.send("下一条", key="2"))
            self.assertEqual(lab.calls[-1]["messages"][1]["content"][0]["text"], "祝你顺利，结束了再聊！")

    async def test_deleted_turn_replay_auth_and_manual_memory_review(self):
        lab = self.lab
        async with lab.run() as client:
            tid = await lab.send("一段要删除的问答")
            url = "/v1/turns/" + tid
            await lab.wait(tid, memory="delivered")
            unauth = {"Authorization": "Bearer other"}
            for method, suffix in [("DELETE", "?version=1"), ("GET", "/answers"),
                                   ("POST", "/regenerate"), ("POST", "/select")]:
                self.assertEqual((await client.request(method, url + suffix, headers=unauth)).status_code,
                                 401)
            self.assertEqual((await client.delete(url + "?version=2")).status_code, 409)
            for _ in range(2):
                response = await client.delete(url + "?version=1")
                self.assertEqual(response.json()["state"], "deleted")
            self.assertEqual((await client.get(url + "/answers")).status_code, 404)
            activity = (await client.get(url + "/activity")).json()
            self.assertTrue(activity["memory"]["needs_review"])
            self.assertEqual(activity["memory"]["state"], "delivered")
            self.assertEqual(activity["usage"][0]["billing"], "settled")
            review = (await client.get("/v1/memory/review")).json()
            self.assertEqual([item["turn_id"] for item in review["items"]], [tid])
            self.assertTrue(review["items"][0]["deleted"])
            self.assertNotIn("要删除", str(review))
            self.assertEqual((await client.get("/v1/memory/review", headers=unauth)).status_code, 401)
            replay = (await client.get("/v1/events?follow=false")).text
            self.assertIn("event: message.deleted", replay)
            self.assertNotIn("一段要删除", replay)
            self.assertNotIn("祝你顺利", replay)
            self.assertEqual((await client.get("/v1/messages")).json()["messages"], [])
            await lab.wait(await lab.send("新话题", key="2"), memory="delivered")
            self.assertEqual(len(lab.calls[-1]["messages"]), 1)
            self.assertEqual(len(lab.exports), 2)

    async def test_excerpts_rebuilt_without_deleted_pair(self):
        lab = self.lab
        with patch("cynthia.context.RECENT_PAIRS", 1):
            async with lab.run(delay=60) as client:
                first = await lab.send("需要清除的第一轮")
                await lab.wait(first)
                for i in [2, 3]:
                    await lab.wait(await lab.send(f"第{i}轮", key=str(i)))
                self.assertEqual(str(lab.calls[-1]).count("需要清除的第一轮"), 1)
                self.assertNotIn("需要清除", str(lab.calls[-1]["system"]))
                removed = await client.delete(f"/v1/turns/{first}?version=1")
                self.assertEqual(removed.status_code, 200)
                await lab.wait(first, "deleted", memory="skipped")
                await lab.wait(await lab.send("第四轮", key="4"))
                self.assertNotIn("需要清除", str(lab.calls[-1]))
                self.assertIn("第2轮", str(lab.calls[-1]))
                self.assertEqual(len(lab.calls[-1]["messages"]), 3)
                self.assertTrue(all("较早对话节选" not in q for q in lab.queries))
                self.assertNotIn("较早对话节选", (await client.get("/v1/messages")).text)


class VersionStoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Store(Path(directory.name) / "db")
        self.db.initialize()
        self.input = self.db.submit("p", "1", "original prompt")[0]["message_id"]
        job = self.db.claim()
        self.turn = job["id"]
        self.first = job["attempt_id"]
        self.db.complete(self.turn, self.first, "old answer", export_delay=0)

    def regenerate(self):
        self.db.regenerate(self.turn, "p", "r", 1)
        return self.db.claim()["attempt_id"]

    def test_only_selected_answer_can_leave_and_history_is_erased(self):
        attempt = self.regenerate()
        self.assertIsNone(self.db.claim_export())
        self.assertFalse(self.db.complete(self.turn, self.first, "stale"))
        self.db.complete(self.turn, attempt, "new answer", export_delay=0)
        export = self.db.claim_export()
        self.assertEqual(export["session_text"], "【用户】original prompt\n\n【助手】new answer")
        self.db.select_answer(self.turn, 2, 1, 0)
        self.assertTrue(self.db.activity(self.turn)["memory"]["needs_review"])
        self.db.finish_export(export["id"], "delivered")
        self.assertIsNone(self.db.claim_export())
        self.db.delete_turn(self.turn, 3)
        with self.assertRaises(NotFound):
            self.db.answers(self.turn)
        with self.assertRaises(NotFound):
            self.db.submit("p", "2", "quote", self.input)
        with self.assertRaises(Conflict):
            self.db.submit("p", "1", "original prompt")
        with self.db._transaction() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM answer_history").fetchone()[0], 0)
            self.assertFalse(db.execute("SELECT 1 FROM messages WHERE content!=''").fetchone())

    def test_regeneration_crash_restores_original_and_replay_is_free(self):
        attempt = self.regenerate()
        self.db.initialize()
        self.assertEqual(self.db.turn(self.turn)["regeneration"], "interrupted")
        self.assertFalse(self.db.complete(self.turn, attempt, "late"))
        self.assertEqual(self.db.regenerate(self.turn, "p", "r", 1)[1], False)
        self.assertIsNone(self.db.claim())
        self.assertIn("old answer", self.db.claim_export()["session_text"])
        self.assertEqual(self.db.events(0)[1]["data"]["attempt_id"], self.first)

    def test_export_and_regenerate_have_one_winner(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            claim = pool.submit(self.db.claim_export)
            regen = pool.submit(self.regenerate)
        original = claim.result()
        self.db.complete(self.turn, regen.result(), "new", export_delay=0)
        updated = self.db.claim_export()
        self.assertEqual(sum(x is None for x in [original, updated]), 1)
        if original:
            self.assertTrue(self.db.activity(self.turn)["memory"]["needs_review"])
        else:
            self.assertIn("【助手】new", updated["session_text"])

    def test_failed_regeneration_preserves_skip_and_blocks_stale_edits(self):
        self.db.skip_export(self.turn)
        attempt = self.regenerate()
        self.db.fail(self.turn, attempt)
        self.assertEqual(self.db.turn(self.turn)["state"], "completed")
        self.db.regenerate(self.turn, "p", "again", 1)
        self.db.complete(self.turn, self.db.claim()["attempt_id"], "changed", export_delay=0)
        self.assertIsNone(self.db.claim_export())
        self.db.submit("p", "new", "later")
        self.db.claim()
        with self.assertRaises(StaleTurn):
            self.db.delete_turn(self.turn, 2)
        with self.assertRaises(StaleTurn):
            self.db.select_answer(self.turn, 2, 1, 0)
