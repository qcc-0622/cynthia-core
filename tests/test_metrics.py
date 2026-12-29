"""Latest selected bubble, even through summaries, retries and tools."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from cynthia.api import sse
from cynthia.context import Window
from cynthia.integration import SummaryPolicy
from cynthia.metrics import Sample
from cynthia.store import Store
from tests.lab import Lab
from tests.tool_lab import QUESTION, ToolLab


URL = "/v1/usage/latest"


class MetricsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.lab = Lab(self.root / "metrics.db")

    async def latest(self, client):
        result = await client.get(URL)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["cache-control"], "no-store")
        return result.json()["latest"]

    async def test_selected_version_delete_restart_and_no_guess(self):
        async with self.lab.run(delay=None, window=Window(limit=16384)) as client:
            self.assertIsNone(await self.latest(client))
            self.assertEqual((await client.get(URL, headers={"Authorization": "Bearer bad"})).status_code, 401)
            tid = await self.lab.send("第一问")
            await self.lab.wait(tid)
            first = await self.latest(client)
            self.assertEqual(first["window_limit"], 16384)
            self.assertEqual(first["message_id"], (await client.get("/v1/messages")).json()["messages"][-1]["id"])
            url = "/v1/turns/" + tid
            await client.post(url + "/regenerate", json={"request_id": "again", "version": 1})
            await self.lab.wait(tid)
            second = await self.latest(client)
            self.assertNotEqual(first["attempt_id"], second["attempt_id"])
            self.assertEqual(second["version"], 2)
            await client.post(url + "/select", json={"target_version": 1, "version": 2})
            self.assertEqual(await self.latest(client), first | {"version": 3})
        async with self.lab.run(delay=None) as client:
            self.assertEqual(await self.latest(client), first | {"version": 3})
            other = await self.lab.send("下一个", key="2")
            await self.lab.wait(other)
            self.assertEqual((await self.latest(client))["turn_id"], other)
            await client.delete(f"/v1/turns/{other}?version=1")
            self.assertEqual(await self.latest(client), first | {"version": 3})
        db = Store(self.lab.path)
        db.submit("phone", "3", "unknown")
        job = db.claim()
        db.complete(job["id"], job["attempt_id"], "没有用量数据")
        self.assertIsNone(db.latest_usage())

    async def test_only_last_inference_after_two_tools_and_summary(self):
        lab = ToolLab(self.root)
        with patch("cynthia.context.RECENT_PAIRS", 1):
            async with lab.session(summary=SummaryPolicy("summary-pool")) as client:
                for i in range(3):
                    info = await lab.wait(await lab.send(QUESTION, key=str(i)))
                sample = await self.latest(client)
        self.assertEqual(len(info["usage"]), 4)
        self.assertEqual(info["usage"][0]["purpose"], "summary")
        self.assertTrue(all(u["billing"] == "settled" for u in info["usage"]))
        final = info["usage"][-1]
        self.assertEqual(sample["attempt_id"], final["attempt_id"])
        self.assertEqual(sample["output"], final["output"])
        self.assertEqual(sample["amount_micros"], final["amount_micros"])

    async def test_cancelled_generation_never_replaces_bubble(self):
        started = asyncio.Event()

        async def wait(request):
            result = await self.lab.gateway(request)
            if len(self.lab.calls) > 1:
                started.set()
                await asyncio.sleep(20)
            return result

        async with self.lab.run(gateway=wait, delay=None) as client:
            tid = await self.lab.send("问题")
            await self.lab.wait(tid)
            original = await self.latest(client)
            path = f"/v1/turns/{tid}"
            req = await client.post(path + "/regenerate", json={"version": 1, "request_id": "retry"})
            await asyncio.wait_for(started.wait(), 2)
            self.assertEqual(await self.latest(client), original)
            await client.post(path + "/cancel", params={"attempt_id": req.json()["attempt_id"]})
            self.assertEqual(await self.latest(client), original)

    async def test_pooled_charges_and_context_ratio(self):
        async def gateway(req):
            await self.lab.gateway(req)
            receipt = list(self.lab.receipts.values())[-1]
            final = dict(receipt, upstream="second", attempt_id="up2", input=3072,
                         cache_write=1024, cache_read=28672)
            failed = dict(receipt, upstream="first", attempt_id="up1", stop="failed")
            total = dict(final, attempt_id=receipt["attempt_id"], charges=[failed, final],
                         input=3172, output=16, amount_micros=600)
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text=sse("text.delta", {"text": "ok"}) + sse("inference.completed", total))

        async with self.lab.run(gateway=gateway, delay=None) as client:
            info = await self.lab.wait(await self.lab.send("测试"))
            self.assertEqual(info["usage"][0]["amount_micros"], 600)
            stats = await self.latest(client)
            for bounds, expected in [((32768, 34000), "normal"), ((34000, 40000), "low"),
                                     ((20000, 30000), "high")]:
                result = await client.get(URL, params=dict(zip(("low", "high"), bounds)))
                self.assertEqual(result.json()["latest"]["range_status"], expected)
            for invalid in ("low=30000", "high=30000", "low=40000&high=100"):
                self.assertEqual((await client.get(URL + "?" + invalid)).status_code, 422)
            self.assertEqual(stats["input"], 32768)
            self.assertEqual(stats["output"], 8)
            self.assertEqual(stats["cache_ratio"], 0.875)
            self.assertEqual(stats["context_ratio"], 0.25)
            self.assertEqual(stats["amount_micros"], 300)
            self.assertIsNone(stats["input_tok_s"])
            self.assertGreater(stats["output_tok_s"], 0)

    async def test_elapsed_and_missing_input(self):
        db = Store(self.lab.path)
        db.initialize(mode="integration")
        db.submit("phone", "1", "问")
        job = db.claim()
        aid = job["attempt_id"]
        db.begin_usage(job["id"], aid, "main")
        db.settle_usage(dict(attempt_id=aid, model="main", stop="end_turn", input=0, cache_read=0,
                             cache_write=0, output=36, amount_micros=20, unit="CNY", billing="settled"),
                        first_delta_ms=600)
        db.complete(job["id"], aid, "答", sample=Sample(aid, 1200., 131072))
        stats = db.latest_usage()
        self.assertIsNone(stats["cache_ratio"])
        self.assertEqual(stats["first_delta_ms"], 600)
        self.assertEqual(stats["output_tok_s"], 30)
