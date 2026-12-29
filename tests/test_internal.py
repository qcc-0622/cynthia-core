"""Exercise the private service directly, including replays across a restart."""

import asyncio
import time
import unittest
from tempfile import TemporaryDirectory

import httpx

from cynthia.gateway import Gateway
from cynthia.tools import NAMES, WEATHER, ToolRequest, continuation
from .tool_lab import TOKEN, ToolLab

PATH = "/internal/v1/inferences"
TOOLS = "/internal/v1/tool-calls"
BODY = {
    "run_id": "test-run", "attempt_id": "test-a", "purpose": "chat", "model_ref": "demo",
    "policy_version": 1, "system": [{"type": "text", "text": "合成人设"}],
    "messages": [{"role": "user", "content": [{"type": "text", "text": "出门带伞吗"}]}],
    "toolset_revision": "read-v1", "tool_names": list(NAMES),
    "max_output_tokens": 2048, "stream": True,
}


class InternalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = ToolLab(directory.name)

    def client(self):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(self.lab.service()),
                                   base_url="https://local.invalid", trust_env=False,
                                   headers={"Authorization": f"Bearer {TOKEN}"})
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_private_auth_purpose_caps_no_legacy_routes(self):
        client = self.client()
        for path in (PATH, TOOLS, PATH + "/a", TOOLS + "/a", "/internal/v1/tools"):
            method = "POST" if path in (PATH, TOOLS) else "GET"
            response = await client.request(method, path, headers={"Authorization": "Bearer device1"})
            self.assertEqual(response.status_code, 401)
        for path in ("/v1/messages", "/v1/chat/completions"):
            self.assertEqual((await client.post(path, json=BODY)).status_code, 404)
        for change, status in [
            ({"policy_version": 2}, 409), ({"toolset_revision": "later"}, 409),
            ({"purpose": "summary", "model_ref": "summary-pool"}, 403),
            ({"model_ref": "summary-pool"}, 403), ({"tool_names": ["mail.send"]}, 403),
            ({"max_output_tokens": 2049}, 422), ({"source": "admin"}, 422),
            ({"purpose": "job"}, 422), ({"max_output_tokens": True}, 422),
        ]:
            response = await client.post(PATH, json=BODY | change)
            self.assertEqual(response.status_code, status)
            self.assertNotIn("合成人设", response.text)
        self.assertEqual((await client.post(PATH, content=b"x"*262145)).status_code, 413)
        self.assertFalse(self.lab.calls)
        result = await client.get("/internal/v1/tools?purpose=chat")
        self.assertEqual([x["name"] for x in result.json()["tools"]], list(NAMES))
        self.assertEqual((await client.get("/internal/v1/tools?purpose=job")).status_code, 403)

    async def test_one_provider_claim_concurrent_restart_and_conflicts(self):
        entered, release = asyncio.Event(), asyncio.Event()
        infer = self.lab.infer

        async def slow(payload):
            entered.set()
            await release.wait()
            return await infer(payload)

        self.lab.infer = slow
        client = self.client()
        task = asyncio.create_task(client.post(PATH, json=BODY))
        await asyncio.wait_for(entered.wait(), 2)
        try:
            self.assertEqual((await client.post(PATH, json=BODY)).status_code, 202)
            self.assertIsNone(await Gateway(client).lookup("test-a"))
            for change in ({"max_output_tokens": 100}, {"attempt_id": "new-id"}):
                self.assertEqual((await client.post(PATH, json=BODY | change)).status_code, 409)
        finally:
            release.set()
            await task
        client = self.client()
        receipt = await Gateway(client).lookup("test-a")
        self.assertEqual(receipt["stop"], "tool_use")
        self.assertEqual((await client.post(PATH, json=BODY)).json(), receipt)
        self.assertEqual(len(self.lab.calls), 1)

    async def test_unresolved_provider_error_stays_pending_after_restart(self):
        async def timeout(payload):
            self.lab.calls.append(payload)
            raise TimeoutError

        self.lab.infer = timeout
        self.assertEqual((await self.client().post(PATH, json=BODY)).status_code, 502)
        self.assertEqual((await self.client().post(PATH, json=BODY)).status_code, 202)
        self.assertEqual(len(self.lab.calls), 1)

    async def test_bind_one_tool_to_exact_attempt_args_grant_and_result(self):
        client = self.client()
        text, tool, receipt = [event async for event in Gateway(client).infer(BODY)]
        self.assertIsInstance(tool, ToolRequest)
        self.assertEqual(receipt["stop"], "tool_use")
        call = {**tool.model_dump(), "action_key": "once", "run_id": "test-run",
                "deadline": int(time.time()) + 10, "toolset_revision": "read-v1"}
        for change in [
            {"name": "mail.send"}, {"args": {"city": "上海"}}, {"args": {"city": "杭州", "x": "1"}},
            {"deadline": 1}, {"deadline": int(time.time()) + 90}, {"attempt_id": "new"},
            {"run_id": "other"}, {"call_id": "other"}, {"source": "job"},
        ]:
            self.assertIn((await client.post(TOOLS, json=call | change)).status_code, (403, 422))
        self.assertFalse(self.lab.reads)
        result = (await client.post(TOOLS, json=call)).raise_for_status().json()
        client = self.client()
        audit = (await client.get(TOOLS + "/once")).json()
        self.assertEqual(audit["audit_id"], result["audit_id"])
        self.assertNotIn("result", audit)
        self.assertEqual((await client.post(TOOLS, json=call)).json(), audit)
        for change in ({"args": {"city": "上海"}}, {"action_key": "twice"}):
            self.assertEqual((await client.post(TOOLS, json=call | change)).status_code, 409)
        self.assertEqual(self.lab.reads, [(WEATHER, {"city": "杭州"})])
        nxt = continuation(BODY, text, tool, result["result"], "test-b")
        for bad in [nxt | {"system": [{"type": "text", "text": "changed"}]},
                    continuation(BODY, text, tool, "forged", "test-b"),
                    continuation(BODY, "changed", tool, result["result"], "test-b")]:
            self.assertEqual((await client.post(PATH, json=bad)).status_code, 409)
        self.assertEqual((await client.post(PATH, json=nxt)).status_code, 200)
        self.assertEqual(len(self.lab.calls), 2)

    async def test_gateway_also_rejects_repeat_operation_under_fresh_ids(self):
        self.lab.steps[1] = self.lab.steps[0]
        client = self.client()
        payload = BODY
        for i in range(2):
            text, tool, _ = [event async for event in Gateway(client).infer(payload)]
            call = {**tool.model_dump(), "action_key": f"once-{i}", "run_id": BODY["run_id"],
                    "deadline": int(time.time()) + 10, "toolset_revision": "read-v1"}
            response = await client.post(TOOLS, json=call)
            if i == 0:
                result = response.raise_for_status().json()
                payload = continuation(payload, text, tool, result["result"], "attempt-two")
            else:
                self.assertEqual(response.status_code, 409)
        self.assertEqual(len(self.lab.reads), 1)

    async def test_untrusted_tool_result_rejected_and_audited(self):
        async def sensitive_result(args):
            return "password: synthetic-secret"

        self.lab.weather = sensitive_result
        client = self.client()
        _, tool, _ = [event async for event in Gateway(client).infer(BODY)]
        call = {**tool.model_dump(), "action_key": "key", "run_id": BODY["run_id"],
                "deadline": int(time.time()) + 10, "toolset_revision": "read-v1"}
        response = await client.post(TOOLS, json=call)
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("synthetic-secret", response.text)
        audit = await Gateway(client).lookup_tool("key")
        self.assertEqual(audit.status, "failed")
        self.assertEqual((await client.post(TOOLS, json=call)).json(), audit.model_dump())
