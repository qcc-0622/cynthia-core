"""The only write target is a disposable notebook inside the Gateway test database."""

import asyncio
import json
from contextlib import closing
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import httpx

from cynthia.gateway import Gateway
from cynthia.tools import NOTE, WRITE_REVISION
from gateway_lab.app import create_gateway
from gateway_lab.pricing import Price
from gateway_lab.providers import StreamProvider
from .test_providers import MODEL, RATES, Packets, events
from .test_internal import BODY, TOOLS
from .tool_lab import TOKEN, ToolLab

APPROVER = "test-only-approval-credential"
ARGS = {"notebook": "sandbox", "text": "合成便签内容"}
SECOND = {"Authorization": "Bearer device2"}


class ApprovalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = ToolLab(directory.name)
        self.lab.steps = [(NOTE, ARGS)]

    def app(self):
        return create_gateway(self.lab.ledger, token=TOKEN, approval_token=APPROVER,
                              models={"chat": ["demo"]}, infer=self.lab.infer)

    def session(self):
        return self.lab.run(internal=self.app(), token=TOKEN, tools=(NOTE,),
                            approval_token=APPROVER, approval_binding="phone")

    def notes(self):
        with closing(sqlite3.connect(self.lab.ledger)) as db:
            return [r[0] for r in db.execute("SELECT text FROM sandbox_notes")]

    async def proposal(self, tid):
        url = f"/v1/turns/{tid}/approval"
        async with asyncio.timeout(3):
            while True:
                resp = (await self.lab.client.get(url)).raise_for_status()
                self.assertEqual(resp.headers["cache-control"], "no-store")
                if view := resp.json()["pending"]:
                    return url, view
                await asyncio.sleep(.01)

    async def test_only_approver_sees_request_and_accepts_exactly_once(self):
        async with self.session() as client:
            tid = await self.lab.send("写一条测试便签", device=2)
            url, view = await self.proposal(tid)
            self.assertEqual(view["args"], ARGS)
            self.assertEqual(view["tool_amount_micros"], 0)
            self.assertEqual((await client.get(url, headers=SECOND)).status_code, 403)
            decision = {"approval_id": view["approval_id"], "approve": True}
            self.assertEqual((await client.post(url, json=decision, headers=SECOND)).status_code, 403)
            self.assertEqual((await client.post(url, json=decision | {"args": {}})).status_code, 422)
            bad = decision | {"approval_id": "0" * 32}
            self.assertEqual((await client.post(url, json=bad)).status_code, 409)
            self.assertEqual(self.notes(), [])
            results = await asyncio.gather(*(client.post(url, json=decision) for _ in range(2)))
            self.assertEqual(sorted(r.status_code for r in results), [200, 409])
            info = await self.lab.wait(tid, memory="delivered")
            self.assertEqual(self.notes(), [ARGS["text"]])
            self.assertEqual(info["tools"][0]["decision"], "approved")
            self.assertEqual(info["tools"][0]["state"], "completed")
            self.assertNotIn(ARGS["text"], str(info) + str(self.lab.exports))
            self.assertIsNone((await client.get(url)).json()["pending"])

    async def test_denial_and_expiry_are_not_dispatched(self):
        async with self.session() as client:
            tid = await self.lab.send("不要写入")
            url, view = await self.proposal(tid)
            (await client.post(url, json={"approval_id": view["approval_id"], "approve": False})).raise_for_status()
            denied = await self.lab.wait(tid, "failed")
            self.assertEqual(denied["tools"][0]["decision"], "denied")
            with patch("cynthia.runtime.APPROVAL_WAIT", .06):
                tid = await self.lab.send("超时", key="next")
                expired = await self.lab.wait(tid, "failed")
            self.assertEqual(expired["tools"][0]["decision"], "expired")
            self.assertEqual(self.notes(), [])
            self.assertFalse(self.lab.exports)

    async def test_cancel_removes_proposal_and_restart_never_dispatches(self):
        async with self.session() as client:
            tid = await self.lab.send("取消本轮")
            url, view = await self.proposal(tid)
            (await client.post(f"/v1/turns/{tid}/cancel")).raise_for_status()
        async with self.session() as client:
            await self.lab.wait(tid, "cancelled")
            res = await client.post(url, json={"approval_id": view["approval_id"], "approve": True})
            self.assertEqual(res.status_code, 409)
            self.assertFalse(self.notes())

    async def test_modified_args_expiry_and_replay_at_gateway(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(self.app()), base_url="https://lab.invalid",
                                     headers={"Authorization": f"Bearer {TOKEN}"}) as client:
            body = BODY | {"tool_names": [NOTE], "toolset_revision": WRITE_REVISION}
            _, tool, _ = [item async for item in Gateway(client).infer(body)]
            call = tool.model_dump() | {"run_id": body["run_id"], "action_key": "once",
                "toolset_revision": WRITE_REVISION, "deadline": int(time.time()) + 15,
                "approval_id": "one-approval"}
            approve = "/internal/v1/approvals"
            self.assertEqual((await client.post(TOOLS, json=call)).status_code, 403)
            self.assertEqual((await client.post(approve, json=call)).status_code, 401)
            auth = {"Authorization": f"Bearer {APPROVER}"}
            self.assertEqual((await client.post(approve, json=call, headers=auth)).status_code, 204)
            self.assertEqual((await client.post(approve, json=call, headers=auth)).status_code, 409)
            for change in [
                {"args": ARGS | {"text": "替换内容"}}, {"args": ARGS | {"notebook": "production"}},
                {"action_key": "other"}, {"approval_id": "other"}, {"deadline": call["deadline"] + 1},
                {"deadline": 1}, {"run_id": "other"}, {"toolset_revision": "read-v1"},
            ]:
                self.assertIn((await client.post(TOOLS, json=call | change)).status_code, [403, 422])
            self.assertFalse(self.notes())
            first, second = await asyncio.gather(*(client.post(TOOLS, json=call) for _ in range(2)))
            self.assertEqual(first.json()["audit_id"], second.json()["audit_id"])
            self.assertEqual(self.notes(), [ARGS["text"]])

    async def test_loss_after_atomic_write_reconciles_without_reexecution(self):
        original = Gateway.call_tool

        async def lost(gateway, call):
            await original(gateway, call)
            raise httpx.ReadTimeout("fixture")

        with patch.object(Gateway, "call_tool", lost):
            async with self.session() as client:
                tid = await self.lab.send("模拟中断")
                url, view = await self.proposal(tid)
                await client.post(url, json={"approval_id": view["approval_id"], "approve": True})
                info = await self.lab.wait(tid, "failed")
                self.assertEqual(info["tools"][0]["state"], "unknown")
        async with self.session():
            async with asyncio.timeout(3):
                while (await self.lab.wait(tid, "failed"))["tools"][0]["state"] != "completed":
                    await asyncio.sleep(.01)
        self.assertEqual(self.notes(), [ARGS["text"]])
        self.assertEqual(len(self.lab.calls), 1)
        self.assertFalse(self.lab.exports)

    async def test_regenerate_cannot_reuse_permission(self):
        async with self.session() as client:
            tid = await self.lab.send("模拟笔记")
            url, view = await self.proposal(tid)
            old = {"approval_id": view["approval_id"], "approve": True}
            (await client.post(url, json=old)).raise_for_status()
            await self.lab.wait(tid)
            response = await client.post(f"/v1/turns/{tid}/regenerate",
                                         json={"request_id": "again", "version": 1})
            response.raise_for_status()
            _, fresh = await self.proposal(tid)
            self.assertNotEqual(fresh["approval_id"], old["approval_id"])
            self.assertEqual((await client.post(url, json=old)).status_code, 409)
            (await client.post(url, json={"approval_id": fresh["approval_id"],
                                          "approve": False})).raise_for_status()
            info = await self.lab.wait(tid)
            self.assertEqual([r["decision"] for r in info["tools"]], ["approved", "denied"])
            self.assertEqual(self.notes(), [ARGS["text"]])

    async def test_invalid_approval_credential_records_no_dispatch(self):
        async with self.lab.run(internal=self.app(), token=TOKEN, tools=(NOTE,),
                                approval_token="expired", approval_binding="phone") as client:
            tid = await self.lab.send("审批凭证测试")
            url, view = await self.proposal(tid)
            (await client.post(url, json={"approval_id": view["approval_id"],
                                          "approve": True})).raise_for_status()
            info = await self.lab.wait(tid, "failed")
            self.assertEqual(info["tools"][0]["decision"], "approved")
            self.assertEqual(info["tools"][0]["state"], "failed")
            self.assertFalse(self.notes())
            with closing(sqlite3.connect(self.lab.ledger)) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM actions").fetchone()[0], 0)

    async def test_streamed_note_waits_for_explicit_approval(self):
        wires = ["".join(events("anthropic", name=NOTE, args=json.dumps(ARGS, ensure_ascii=False))),
                 "".join(events("anthropic", text="已记好模拟笔记。"))]

        def handle(request):
            return httpx.Response(200, stream=Packets(wires.pop(0)),
                                  headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(base_url="https://provider.invalid",
                                     transport=httpx.MockTransport(handle)) as remote:
            provider = StreamProvider(remote, protocol="anthropic", upstream="local", model=MODEL,
                                      price=Price(RATES, "CNY"))
            app = create_gateway(self.lab.ledger, token=TOKEN, approval_token=APPROVER,
                                 models={"chat": ["demo"]}, infer=provider)
            async with self.lab.run(internal=app, token=TOKEN, tools=(NOTE,),
                                    approval_token=APPROVER, approval_binding="phone") as client:
                tid = await self.lab.send("记一条模拟笔记")
                url, view = await self.proposal(tid)
                self.assertEqual(view["args"], ARGS)
                self.assertFalse(self.notes())
                self.assertEqual(len(wires), 1)
                (await client.post(url, json={"approval_id": view["approval_id"],
                                              "approve": True})).raise_for_status()
                info = await self.lab.wait(tid)
                self.assertEqual(self.notes(), [ARGS["text"]])
                self.assertEqual([u["amount_micros"] for u in info["usage"]], [51, 51])

    async def test_default_off_and_no_write_handler_registration(self):
        with self.assertRaises(ValueError):
            create_gateway(self.lab.ledger, token=TOKEN, approval_token=TOKEN, models={}, infer=self.lab.infer)
        with self.assertRaises(ValueError):
            create_gateway(self.lab.ledger, token=TOKEN, readers={NOTE: self.lab.weather},
                           models={}, infer=self.lab.infer)
        with self.assertRaises(ValueError):
            async with self.lab.run(internal=self.app(), tools=(NOTE,), token=TOKEN):
                self.fail("unexpected write capability")
