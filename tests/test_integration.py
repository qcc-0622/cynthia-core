"""Core HTTP facade through both P2 transports. Synthetic temporary databases only."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from .lab import Lab


class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = Lab(Path(directory.name) / "test.db")

    async def test_t05_stable_prefix_one_recall_and_only_public_pair_exported(self):
        lab = self.lab
        async with lab.run() as client:
            first = await lab.send("下午去面试")
            self.assertEqual(first, await lab.send("下午去面试"))
            details = await lab.wait(first, memory="delivered", billing="settled")
            self.assertEqual(len(details["usage"]), 1)
            usage = details["usage"][0]
            self.assertEqual((usage["recall_state"], usage["amount_micros"]), ("ok", 300))
            self.assertEqual(lab.exports, [{
                "session_text": "【用户】下午去面试\n\n【助手】祝你顺利，结束了再聊！",
                "fingerprint": details["memory"]["id"],
            }])
            await lab.wait(await lab.send("结束啦", device=2), memory="delivered")
            self.assertEqual(lab.exports[1]["session_text"], "【用户】结束啦\n\n【助手】辛苦了，面试怎么样？")
            self.assertNotEqual(lab.exports[0]["fingerprint"][:16], lab.exports[1]["fingerprint"][:16])
            snapshot = (await client.get("/v1/messages")).json()
            self.assertEqual(len(snapshot["messages"]), 4)
            self.assertNotIn("测试", str(snapshot) + str(details))
        async with lab.run(model="economy"):
            await lab.wait(await lab.send("还没消息", key="2"), memory="delivered")
        a, b, c = lab.calls
        self.assertEqual(lab.queries, ["下午去面试", "结束啦", "还没消息"])
        self.assertEqual(b["messages"][:-1], c["messages"][:2])
        self.assertEqual(c["model_ref"], "economy")
        for call, query in zip(lab.calls, lab.queries, strict=True):
            self.assertEqual(call["system"], a["system"])
            self.assertEqual(str(call).count("测试人设"), 1)
            self.assertEqual(str(call).count("测试记忆"), 1)
            self.assertNotIn("测试记忆", str(call["system"]))
            self.assertEqual(call["messages"][-1]["content"][-1]["text"], query)
            self.assertEqual(call["tool_names"], [])
            self.assertNotIn("device1", str(call))

    async def test_t06_recall_deadline_unknown_ingest_no_resend_after_restart(self):
        lab = self.lab

        async def timeout(request):
            if request.url.path == "/mcp":
                await asyncio.sleep(10)
            await lab.brain(request)
            raise httpx.ReadTimeout("receipt lost")

        async with lab.run(brain=timeout, timeout=0.02):
            turn = await lab.send("消息")
            details = await lab.wait(turn, memory="unknown")
            self.assertEqual(details["usage"][0]["recall_state"], "unavailable")
            self.assertEqual(lab.calls[0]["messages"][0]["content"], [{"type": "text", "text": "消息"}])
        async with lab.run():
            await lab.wait(await lab.send("下一条", key="2"), memory="delivered")
            await lab.wait(turn, memory="unknown")
            self.assertEqual(len(lab.exports), 2)

    async def test_t06_withdrawal_auth_and_restart(self):
        lab = self.lab
        async with lab.run(delay=60) as client:
            turn = await lab.send("跳过这一轮")
            path = "/v1/turns/" + turn
            await lab.wait(turn, memory="pending")
            for method, suffix in [("GET", "/activity"), ("POST", "/memory/skip")]:
                denied = await client.request(method, path + suffix, headers={"Authorization": "Bearer bad"})
                self.assertEqual(denied.status_code, 401)
            self.assertEqual((await client.get("/v1/turns/missing/activity")).status_code, 404)
            for expected in (True, False):
                result = await client.post(path + "/memory/skip")
                self.assertIs(result.json()["withdrawn"], expected)
                self.assertEqual(result.json()["memory"]["state"], "skipped")
        async with lab.run():
            await lab.wait(turn, memory="skipped")
            await lab.wait(await lab.send("下一轮", key="2"), memory="delivered")
            self.assertEqual(len(lab.exports), 1)
            self.assertNotIn("跳过", str(lab.exports))

    async def test_interrupted_stream_reconciles_by_get_without_replaying_text(self):
        lab = self.lab

        async def truncate(request):
            await lab.gateway(request)
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text='event: text.delta\ndata: {"text":"unfinished"}\n\n')

        with self.assertLogs("cynthia.runtime", level="WARNING"):
            async with lab.run(gateway=truncate):
                turn = await lab.send("失败轮")
                activity = await lab.wait(turn, "failed", billing="pending")
                self.assertIsNone(activity["memory"])
        attempt = lab.calls[0]["attempt_id"]
        lab.receipts[attempt].update(stop="max_tokens", unit="credits")
        async with lab.run() as client:
            activity = await lab.wait(turn, "failed", billing="settled")
            self.assertEqual(activity["usage"][0]["unit"], "credits")
            self.assertEqual(lab.lookups, [attempt])
            await lab.wait(await lab.send("下一轮", key="2"), memory="delivered")
            self.assertEqual(len(lab.calls), 2)
            self.assertEqual(len(lab.calls[-1]["messages"]), 1)
            self.assertEqual(len(lab.exports), 1)
            self.assertNotIn("unfinished", (await client.get("/v1/messages")).text)

    async def test_cancel_after_inference_started_only_recovers_billing(self):
        lab = self.lab
        received = asyncio.Event()

        async def hanging(request):
            await lab.gateway(request)
            received.set()
            await asyncio.sleep(10)

        async with lab.run(gateway=hanging) as client:
            turn = await lab.send("取消本轮")
            await asyncio.wait_for(received.wait(), timeout=2)
            response = await client.post(f"/v1/turns/{turn}/cancel")
            self.assertEqual(response.json()["state"], "cancelled")
            await lab.wait(turn, "cancelled", billing="pending")
        async with lab.run() as client:
            await lab.wait(turn, "cancelled", billing="settled")
            self.assertEqual(len((await client.get("/v1/messages")).json()["messages"]), 1)
            self.assertEqual(len(lab.calls), 1)
            self.assertFalse(lab.exports)

    async def test_t07_private_fields_rejected_before_recall_and_export_opt_out(self):
        lab = self.lab
        async with lab.run(delay=None) as client:
            for extra in [{"system": "private"}, {"purpose": "background"}, {"tool_names": ["send"]}]:
                result = await client.post("/v1/messages", json={
                    "client_message_id": "1", "content": "私有指令", **extra,
                })
                self.assertEqual(result.status_code, 422)
            turn = await lab.send("正常消息")
            details = await lab.wait(turn)
            self.assertIsNone(details["memory"])
            self.assertEqual(lab.queries, ["正常消息"])
            self.assertFalse(lab.exports)
            self.assertNotIn("私有指令", str(lab.calls))

    async def test_t06_skipped_short_pair_does_not_revoke_chat(self):
        lab = self.lab

        async def short_answer(request):
            response = await lab.gateway(request)
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                  text=response.text.replace("祝你顺利，结束了再聊！", "好"))

        async with lab.run(gateway=short_answer) as client:
            turn = await lab.send("嗯")
            await lab.wait(turn, memory="skipped")
            self.assertEqual(len(lab.exports), 1)
            messages = (await client.get("/v1/messages")).json()["messages"]
            self.assertEqual([m["content"] for m in messages], ["嗯", "好"])

    async def test_slow_ingest_does_not_block_chat_or_allow_late_withdrawal(self):
        lab = self.lab
        sending = asyncio.Event()
        release = asyncio.Event()

        async def slow(request):
            response = await lab.brain(request)
            if request.url.path == "/api/ingest-session":
                sending.set()
                await release.wait()
            return response

        async with lab.run(brain=slow) as client:
            first = await lab.send("先发一句")
            await asyncio.wait_for(sending.wait(), 2)
            result = await client.post(f"/v1/turns/{first}/memory/skip")
            self.assertFalse(result.json()["withdrawn"])
            self.assertEqual(result.json()["memory"]["state"], "in_flight")
            second = await lab.send("再发一句", key="2")
            await lab.wait(second, memory="pending")
            release.set()
            await lab.wait(second, memory="delivered")
            self.assertEqual(len(lab.exports), 2)
