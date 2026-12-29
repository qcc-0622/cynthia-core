"""Persistent pause must cover running, queued and future exchanges."""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from .lab import Lab


class MemoryControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = Lab(Path(directory.name) / "lab.db")

    async def test_pause_persists_and_never_backfills(self):
        lab = self.lab
        async with lab.run(delay=60) as client:
            tid = await lab.send("尚未写记忆")
            await lab.wait(tid, memory="pending")
            body = {"paused": True}
            denied = await client.put("/v1/memory", json=body,
                                      headers={"Authorization": "Bearer invalid"})
            self.assertEqual(denied.status_code, 401)
            self.assertEqual((await client.put("/v1/memory", json={"paused": "false"})).status_code, 422)
            self.assertEqual((await client.put("/v1/memory", json=body)).json(),
                             {"paused": True, "in_flight": 0})
            await lab.wait(tid, memory="skipped")
        async with lab.run() as client:
            self.assertTrue((await client.get("/v1/memory")).json()["paused"])
            second = await lab.send("暂停期间", device=2)
            details = await lab.wait(second)
            self.assertIsNone(details["memory"])
            self.assertNotIn("测试记忆", str(lab.calls[-1]))
            self.assertEqual(len(lab.queries), 1)
            await client.put("/v1/memory", json={"paused": False})
            await lab.wait(await lab.send("恢复以后", key="next"), memory="delivered")
            self.assertEqual(lab.queries, ["尚未写记忆", "恢复以后"])
            self.assertEqual(len(lab.exports), 1)
            self.assertNotIn("暂停期间", str(lab.exports))

    async def test_pause_during_recall_suppresses_result_and_queued_turn(self):
        lab = self.lab
        started = asyncio.Event()
        release = asyncio.Event()

        async def brain(request):
            response = await lab.brain(request)
            if json.loads(request.content).get("method") == "tools/call":
                started.set()
                await release.wait()
            return response

        async with lab.run(brain=brain) as client:
            first = await lab.send("检索中")
            await asyncio.wait_for(started.wait(), 2)
            second = await lab.send("已排队", key="2")
            for paused in [True, False]:
                result = await client.put("/v1/memory", json={"paused": paused})
                self.assertIs(result.json()["paused"], paused)
            release.set()
            for tid in (first, second):
                details = await lab.wait(tid)
                self.assertEqual(details["usage"][0]["recall_state"], "unavailable")
                self.assertIsNone(details["memory"])
            self.assertEqual(lab.queries, ["检索中"])
            self.assertNotIn("测试记忆", str(lab.calls))
            self.assertFalse(lab.exports)

    async def test_already_sending_cannot_be_recalled(self):
        lab = self.lab
        started = asyncio.Event()
        release = asyncio.Event()

        async def brain(request):
            response = await lab.brain(request)
            if request.url.path == "/api/ingest-session":
                started.set()
                await release.wait()
            return response

        async with lab.run(brain=brain) as client:
            tid = await lab.send("已经发出")
            await asyncio.wait_for(started.wait(), 2)
            result = await client.put("/v1/memory", json={"paused": True})
            self.assertEqual(result.json()["in_flight"], 1)
            release.set()
            await lab.wait(tid, memory="delivered")
            self.assertEqual(len(lab.exports), 1)
