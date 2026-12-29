"""Independent summary dispatches, ambiguous errors, failover and replay."""

from contextlib import closing
import sqlite3
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from cynthia.gateway import Gateway, Receipt
from cynthia.integration import SummaryPolicy
from cynthia.store import Store
from gateway_lab.app import create_gateway
from gateway_lab.pool import SummaryPool
from .test_internal import BODY, PATH
from .tool_lab import TOKEN, ToolLab

REQUEST = {**BODY, "purpose": "summary", "model_ref": "summary-pool", "max_output_tokens": 768,
           "tool_names": [], "toolset_revision": "none-v1"}


class PoolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.lab = ToolLab(directory.name)
        self.sent, self.cooled = [], []
        self.targets = [(SimpleNamespace(name=n), "model-" + n) for n in "abc"]
        self.used = True
        self.outcomes = ["failed", "end_turn"]
        self.pool = SummaryPool(
            model_ref="summary-pool", resolve=lambda: (self.targets, self.used), send=self.send,
            cool=lambda *route: self.cooled.append(route), unit="credits",
            allowed={(u.name, m) for u, m in self.targets}, max_calls=2,
        )

    async def send(self, upstream, payload):
        self.sent.append((upstream.name, payload))
        outcome = self.outcomes.pop(0)
        if outcome == "timeout":
            raise httpx.ReadTimeout("unknown")
        receipt = {"attempt_id": payload["attempt_id"], "model": payload["model_ref"],
                   "upstream": upstream.name, "stop": outcome, "billing": "settled",
                   "unit": "credits", "input": 5, "output": 1, "cache_read": 2, "cache_write": 0,
                   "amount_micros": 4 if outcome == "failed" else 11}
        return {"receipt": receipt, "text": "测试摘要" if outcome == "end_turn" else "",
                "retryable": True}

    def service(self):
        return create_gateway(self.lab.ledger, token=TOKEN, models={"chat": ["demo"],
                              "summary": ["summary-pool"]}, infer=self.lab.infer, summary_pool=self.pool)

    def client(self):
        client = httpx.AsyncClient(transport=httpx.ASGITransport(self.service()),
                                   base_url="http://local", headers={"Authorization": f"Bearer {TOKEN}"})
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_two_charges_single_total_replay_and_no_mixed_units(self):
        self.targets.insert(1, self.targets[0])
        client = self.client()
        text, receipt = [event async for event in Gateway(client).infer(REQUEST)]
        self.assertEqual(text, "测试摘要")
        self.assertEqual(self.cooled, [("a", "model-a")])
        self.assertEqual([n for n, _ in self.sent], ["a", "b"])
        self.assertEqual(receipt["amount_micros"], 15)
        self.assertEqual(receipt["input"], 10)
        self.assertEqual([r["attempt_id"] for r in receipt["charges"]],
                         [p["attempt_id"] for _, p in self.sent])
        self.assertEqual([r["amount_micros"] for r in receipt["charges"]], [4, 11])
        client = self.client()
        self.assertEqual((await client.post(PATH, json=REQUEST)).json(), receipt)
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(await Gateway(client).lookup("test-a"), receipt)
        first, last = receipt["charges"]
        for change in ({"unit": "CNY"}, {"amount_micros": 5}, {"stop": "end_turn"},
                       {"attempt_id": last["attempt_id"]}, {"attempt_id": "test-a"}):
            with self.assertRaises(ValidationError):
                Receipt.model_validate(receipt | {"charges": [first | change, last]})

    async def test_no_default_chat_fallback_when_all_targets_cooled(self):
        self.used = False
        client = self.client()
        await client.post(PATH, json=REQUEST)
        receipt = await Gateway(client).lookup("test-a")
        self.assertEqual((receipt["amount_micros"], receipt["stop"]), (0, "failed"))
        self.assertFalse(self.sent)
        self.assertFalse(self.lab.calls)

    async def test_unknown_second_cost_keeps_first_and_no_new_dispatch(self):
        self.outcomes = ["failed", "timeout"]
        client = self.client()
        self.assertEqual((await client.post(PATH, json=REQUEST)).status_code, 502)
        client = self.client()
        self.assertIsNone(await Gateway(client).lookup("test-a"))
        self.assertEqual((await client.post(PATH, json=REQUEST)).status_code, 202)
        path = PATH + "/test-a/dispatches"
        self.assertEqual((await client.get(path, headers={"Authorization":"Bearer device1"})).status_code, 401)
        first, second = (await client.get(path)).json()["dispatches"]
        self.assertEqual(first["amount_micros"], 4)
        self.assertEqual(second["billing"], "pending")
        self.assertEqual([n for n, _ in self.sent], ["a", "b"])

    async def test_timeout_on_first_site_never_tries_second(self):
        self.outcomes = ["timeout"]
        client = self.client()
        self.assertEqual((await client.post(PATH, json=REQUEST)).status_code, 502)
        self.assertIsNone(await Gateway(client).lookup("test-a"))
        self.assertEqual(len(self.sent), 1)

    async def test_v5_upgrade_keeps_existing_charges(self):
        from cynthia import context, versions
        from cynthia.store import _SCHEMA, _LEDGER_SCHEMA, _TOOL_SCHEMA
        from .test_ledger import V1_DATA

        with closing(sqlite3.connect(self.lab.path)) as db:
            db.executescript(_SCHEMA + V1_DATA + _LEDGER_SCHEMA + """
                INSERT INTO deployment VALUES (1,'integration');
                INSERT INTO usage(attempt_id,turn_id,model_ref,recall_state,state,amount_micros)
                VALUES ('a1','one','demo','ok','settled',37);
                COMMIT;
            """ + versions.SCHEMA + context.SCHEMA + _TOOL_SCHEMA)
        store = Store(self.lab.path)
        store.initialize(mode="integration")
        store.initialize(mode="integration")
        usage, = store.activity("one")["usage"]
        self.assertEqual(usage["amount_micros"], 37)
        self.assertEqual(usage["charges"], [])

    async def test_truncation_does_not_trigger_fallback(self):
        self.outcomes = ["max_tokens"]
        client = self.client()
        await client.post(PATH, json=REQUEST)
        self.assertEqual((await Gateway(client).lookup("test-a"))["stop"], "max_tokens")
        self.assertEqual(len(self.sent), 1)

    async def test_limit_stops_after_two_failures(self):
        self.outcomes = ["failed"] * 3
        client = self.client()
        await client.post(PATH, json=REQUEST)
        receipt = await Gateway(client).lookup("test-a")
        self.assertEqual(receipt["amount_micros"], 8)
        self.assertEqual(receipt["stop"], "failed")
        self.assertEqual(self.cooled, [("a", "model-a"), ("b", "model-b")])

    async def test_core_recovers_both_charges_after_lost_summary_stream(self):
        self.lab.steps = []
        original = Gateway.infer

        async def lose(gateway, payload):
            async for item in original(gateway, payload):
                if payload["purpose"] == "summary":
                    raise httpx.ReadTimeout("lost")
                yield item

        def session():
            return self.lab.run(internal=self.service(), token=TOKEN, summary=SummaryPolicy("summary-pool"))

        with patch("cynthia.context.RECENT_PAIRS", 1), patch.object(Gateway, "infer", lose):
            async with session():
                for i in range(3):
                    turn = await self.lab.send(f"问题{i}", key=str(i))
                    info = await self.lab.wait(turn, memory="delivered")
                self.assertEqual(info["usage"][0]["billing"], "pending")
        async with session():
            info = await self.lab.wait(turn, billing="settled")
        summary, chat = info["usage"]
        self.assertEqual((summary["model_ref"], summary["amount_micros"]), ("summary-pool", 15))
        self.assertEqual([c["upstream"] for c in summary["charges"]], ["a", "b"])
        self.assertEqual(chat["charges"], [])
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(self.lab.exports), 3)
        self.assertEqual(Store(self.lab.path).usage()[-2], summary)
