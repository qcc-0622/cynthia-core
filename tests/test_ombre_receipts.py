"""Crash, replay and privacy checks for the optional Brain receipt service."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx

from cynthia.ombre import Ombre
from cynthia.store import Store
from ombre_lab import create_app
from tests.lab import Lab

KEY = "abcdef01" * 4
URL = "/internal/v1/exports/" + KEY
TEXT = "这是一段只用于模拟测试的合成对话，请不要保存到回执表。"


class ReceiptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.lab = Lab(root / "core.db")
        self.path = root / "receipts.db"

    async def service(self, handler=None, hook=None):
        upstream = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.MockTransport(handler or self.lab.brain),
            base_url="https://brain.invalid", trust_env=False))
        app = create_app(self.path, upstream, "fixture")
        client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="https://internal.invalid", trust_env=False,
            headers={"Authorization": "Bearer fixture"}, event_hooks={"response": [hook] if hook else []}))
        return Ombre(upstream, receipts=client)

    async def test_auth_and_validation_precede_reservation(self):
        ombre = await self.service()
        client = ombre.receipts
        wrong = {"Authorization": "Bearer invalid"}
        self.assertEqual((await client.get(URL, headers=wrong)).status_code, 401)
        self.assertEqual((await client.post(URL, content=b"{", headers=wrong)).status_code, 401)
        self.assertEqual((await client.post(URL + "0", json={"session_text": TEXT})).status_code, 400)
        for data in (None, [], {"session_text": 0}, {"session_text": " "},
                     {"session_text": TEXT, "extra": True}):
            self.assertEqual((await client.post(URL, json=data)).status_code, 400)
        self.assertEqual((await client.get(URL)).status_code, 404)
        self.assertEqual(await ombre.lookup(KEY), "unknown")
        self.assertEqual(await ombre.ingest("../mcp", TEXT), "unknown")
        self.assertEqual(self.lab.exports, [])

    async def test_concurrent_workers_restarts_and_conflicts(self):
        sent, release = asyncio.Event(), asyncio.Event()

        async def slow(request):
            sent.set()
            await release.wait()
            return await self.lab.brain(request)

        a, b = await self.service(slow), await self.service()
        task = asyncio.create_task(a.ingest(KEY, TEXT))
        try:
            await asyncio.wait_for(sent.wait(), 2)
            self.assertEqual(await b.ingest(KEY, TEXT), "unknown")
            self.assertEqual((await b.receipts.get(URL)).status_code, 202)
            self.assertEqual(await b.ingest(KEY, TEXT + "新"), "failed")
            self.assertEqual(await b.ingest(KEY[:16] + "0" * 16, TEXT), "failed")
        finally:
            release.set()
            self.assertEqual(await task, "delivered")
        restarted = await self.service()
        self.assertEqual(await restarted.ingest(KEY, TEXT), "delivered")
        self.assertEqual(await restarted.lookup(KEY), "delivered")
        self.assertEqual(self.lab.exports, [{"fingerprint": KEY, "session_text": TEXT}])
        self.assertNotIn(TEXT.encode(), self.path.read_bytes())

    async def test_cancellation_leaves_a_durable_reservation(self):
        sent = asyncio.Event()

        async def stall(request):
            await self.lab.brain(request)
            sent.set()
            await asyncio.Event().wait()

        ombre = await self.service(stall)
        task = asyncio.create_task(ombre.ingest(KEY, TEXT))
        await asyncio.wait_for(sent.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        restarted = await self.service()
        self.assertEqual(await restarted.lookup(KEY), "unknown")
        self.assertEqual(await restarted.ingest(KEY, TEXT), "unknown")
        self.assertEqual(len(self.lab.exports), 1)

    async def test_partial_ambiguous_and_terminal_outcomes(self):
        outcomes = [
            (httpx.Response(200, json={"items": 2, "created": 1, "merged": 0}), "unknown"),
            (httpx.ReadTimeout("lost"), "unknown"),
            (httpx.Response(401), "failed"),
            (httpx.Response(200, json={"skipped": "too short"}), "skipped"),
        ]
        for i, (reply, expected) in enumerate(outcomes):
            async def handler(request):
                await self.lab.brain(request)
                if isinstance(reply, Exception):
                    raise reply
                return reply

            ombre = await self.service(handler)
            key = str(i) * 32
            self.assertEqual(await ombre.ingest(key, TEXT), expected)
            self.assertEqual(await ombre.lookup(key), expected)
            self.assertEqual(await ombre.ingest(key, TEXT), expected)
            self.assertEqual(len(self.lab.exports), i + 1)

    async def test_bad_receipt_never_falls_back_to_direct_write(self):
        def handler(request):
            return httpx.Response(200, json={"fingerprint": "f" * 32, "state": "delivered"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                                     base_url="https://invalid.invalid") as receipts:
            client = Ombre((await self.service()).client, receipts=receipts)
            self.assertEqual(await client.ingest(KEY, TEXT), "unknown")
            self.assertEqual(await client.lookup(KEY), "unknown")
        self.assertEqual(self.lab.exports, [])

    async def test_old_brain_rejects_long_session_without_losing_chat(self):
        calls = []

        async def legacy(request):
            if request.url.path == "/mcp":
                return await self.lab.brain(request)
            calls.append(request.url.path)
            return httpx.Response(404)

        lab = self.lab
        text = "开场" + "甲" * 5000 + "末尾"
        ombre = await self.service(legacy)
        async with lab.run(ombre=ombre) as core:
            turn = await lab.send(text)
            info = await lab.wait(turn, memory="failed")
            history = (await core.get("/v1/messages")).json()["messages"]
            self.assertEqual(history[0]["content"], text)
            self.assertEqual(len(history), 2)
            key = info["memory"]["id"]
            self.assertEqual(await ombre.lookup(key), "failed")
            self.assertEqual(await ombre.ingest(key, f"【用户】{text}\n\n【助手】{history[1]['content']}"),
                             "failed")
        self.assertEqual(calls, ["/api/ingest-session/full"])

    async def test_secret_after_legacy_boundary_blocks_entire_export(self):
        lab = self.lab
        async with lab.run(ombre=await self.service()):
            info = await lab.wait(await lab.send("甲" * 5000 + "验证码是 234567"))
            self.assertIsNone(info["memory"])
            self.assertEqual(lab.queries, [])
            self.assertEqual(lab.exports, [])

    async def test_lost_reply_then_delete_and_restart_only_gets_receipt(self):
        requests = []

        async def lose_reply(response):
            requests.append((response.request.method, response.request.url.path))
            if response.request.method == "POST":
                raise httpx.ReadTimeout("after durable commit")

        lab = self.lab
        async with lab.run(ombre=await self.service(hook=lose_reply)) as core:
            turn = await lab.send(TEXT)
            original = await lab.wait(turn, memory="unknown")
            key = original["memory"]["id"]
            (await core.delete(f"/v1/turns/{turn}?version=1")).raise_for_status()
            (await core.put("/v1/memory", json={"paused": True})).raise_for_status()
        db = Store(lab.path)
        self.assertEqual(db.unknown_exports(), [])
        db.memory_status(False)
        self.assertEqual(db.unknown_exports(), [key])
        async with lab.run(ombre=await self.service(hook=lose_reply)) as core:
            updated = await lab.wait(turn, state="deleted", memory="delivered")
            self.assertTrue(updated["memory"]["needs_review"])
            self.assertEqual((await core.get("/v1/messages")).json()["messages"], [])
        route = "/internal/v1/exports/" + key
        self.assertEqual(requests, [("POST", route), ("GET", route)])
        self.assertFalse(db.reconcile_export(key, "failed"))
        self.assertEqual(len(lab.exports), 1)
        self.assertEqual(len(lab.calls), 1)
