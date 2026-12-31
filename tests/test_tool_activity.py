"""Tool activity in the chat stream and on answers. No arguments or results leave Core."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from cynthia.store import Store
from cynthia.tools import CALENDAR, NOTE, WEATHER
from .tool_lab import ANSWER, QUESTION, ToolLab


def frames(text):
    result = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in lines:
            result.append((lines["event"], json.loads(lines["data"])))
    return result


class ActivityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = ToolLab(directory.name)

    async def test_events_and_answer_list_two_tools(self):
        lab = self.lab
        async with lab.session() as client:
            turn = await lab.send(QUESTION)
            activity = await lab.wait(turn)
            replay = (await client.get("/v1/events?follow=false")).text
            rows = (await client.get("/v1/messages")).json()["messages"]
        events = [(k, d) for k, d in frames(replay) if k.startswith("tool.")]
        self.assertEqual([(k, d["name"], d["status"]) for k, d in events], [
            ("tool.started", WEATHER, "started"), ("tool.finished", WEATHER, "succeeded"),
            ("tool.started", CALENDAR, "started"), ("tool.finished", CALENDAR, "succeeded")])
        generation = activity["tools"][0]["generation_id"]
        for kind, data in events:
            self.assertEqual(data["turn_id"], turn)
            self.assertEqual(data["attempt_id"], generation)
            self.assertIn(data["label"], ("查天气", "看日程"))
            self.assertEqual(data["duration_ms"] is None, kind == "tool.started")
        self.assertEqual(events[0][1]["tool_id"], events[1][1]["tool_id"])
        self.assertNotEqual(events[0][1]["tool_id"], events[2][1]["tool_id"])
        for raw in ("杭州", "2026-12-29", "模拟预报原文", "action_key", "audit"):
            self.assertNotIn(raw, json.dumps([d for _, d in events], ensure_ascii=False))
        answer = rows[1]
        self.assertEqual(answer["content"], ANSWER)
        self.assertEqual([(t["name"], t["label"], t["status"]) for t in answer["tools"]],
                         [(WEATHER, "查天气", "succeeded"), (CALENDAR, "看日程", "succeeded")])
        self.assertTrue(all(isinstance(t["duration_ms"], int) for t in answer["tools"]))
        self.assertNotIn("tools", rows[0])
        detail = activity["tools"][0]
        self.assertEqual((detail["label"], detail["tool_id"]), ("查天气", events[0][1]["tool_id"]))
        self.assertIsInstance(detail["duration_ms"], int)

    async def test_plain_answer_has_no_tools(self):
        self.lab.steps = []
        async with self.lab.session() as client:
            await self.lab.wait(await self.lab.send("你好"))
            rows = (await client.get("/v1/messages")).json()["messages"]
            replay = (await client.get("/v1/events?follow=false")).text
        self.assertNotIn("tools", rows[1])
        self.assertNotIn("tool.started", replay)


class InterruptedCall(unittest.TestCase):
    def test_interruption_reports_unknown_then_late_receipt(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "core.db")
            store.initialize(mode="integration")
            tid = store.submit("phone", "1", "测试")[0]["turn_id"]
            job = store.claim()
            attempt = job["attempt_id"]
            with store._transaction(write=True) as db:
                db.execute("""INSERT INTO usage(turn_id,attempt_id,model_ref,recall_state,state,stop)
                              VALUES (?,?,'m','empty','settled','tool_use')""", (tid, attempt))
            call = SimpleNamespace(name=WEATHER, action_key="k" * 32, attempt_id=attempt)
            self.assertTrue(store.reserve_tool(job, call, used_memory=False))
            store.interrupt_running()
            store.settle_tool(SimpleNamespace(status="completed", audit_id="a1", action_key="k" * 32))
            events = [(e["event"], e["data"].get("status"), e["data"].get("duration_ms"))
                      for e in store.events(0) if e["event"].startswith("tool.")]
            # Durable events project the current state; the late receipt adds a second finish.
            self.assertEqual(events, [("tool.started", "started", None), ("tool.finished", "succeeded", None),
                                      ("tool.finished", "succeeded", None)])

    def test_denied_write_reports_started_and_failed(self):
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "core.db")
            store.initialize(mode="integration")
            tid = store.submit("phone", "1", "测试")[0]["turn_id"]
            job = store.claim()
            with store._transaction(write=True) as db:
                db.execute("""INSERT INTO usage(turn_id,attempt_id,model_ref,recall_state,state,stop)
                              VALUES (?,?,'m','empty','settled','tool_use')""", (tid, job["attempt_id"]))
            call = SimpleNamespace(name=NOTE, action_key="n" * 32, attempt_id=job["attempt_id"])
            self.assertTrue(store.reserve_tool(job, call, used_memory=False, decision="denied"))
            events = [(e["event"], e["data"]["status"], e["data"]["label"])
                      for e in store.events(0) if e["event"].startswith("tool.")]
            self.assertEqual(events, [("tool.started", "started", "写便签"), ("tool.finished", "failed", "写便签")])


if __name__ == "__main__":
    unittest.main()
