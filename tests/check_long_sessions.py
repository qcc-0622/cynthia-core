"""Offline end-to-end checks for the optional full-session Brain route."""

from pathlib import Path
import tempfile
import unittest

import httpx

from cynthia.ombre import Ombre
from ombre_lab import create_app
from tests.check_ombre import KEY, Models, brain, run_checks
from tests.lab import Lab


START = "本来约了周六。"
MIDDLE = "后来改到周日。"
END = "地点定在蓝松天文馆。"
FACT = "观星改到周日，地点定在蓝松天文馆。"
PROMPT = START + "甲" * 8000 + MIDDLE + "🔭" * 8000 + END
PAIR = f"【用户】{PROMPT}\n\n【助手】祝你顺利，结束了再聊！"
PATH = "/api/ingest-session/full"


class SessionChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.models = Models()

    async def test_whole_pair_one_receipt_and_recall_from_other_device(self):
        def extract(content):
            if all(mark in content for mark in (START, MIDDLE, END, "【助手】祝你顺利")):
                return [{"content": FACT, "importance": 7}], "stop"
            return [], "stop"

        self.models.summarize = extract
        lab = Lab(self.root / "core.db")
        async with brain(self.root, self.models) as (server, client):
            server.config["dehydration"]["full_session_max_bytes"] = 96 * 1024
            ledger = self.root / "receipts.db"
            app = create_app(ledger, client, "test")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), trust_env=False,
                                         base_url="https://receipts.invalid",
                                         headers={"Authorization": "Bearer test"}) as receipts:
                ombre = Ombre(client, receipts=receipts)
                async with lab.run(ombre=ombre):
                    details = await lab.wait(await lab.send(PROMPT), memory="delivered")
                    self.assertEqual(details["usage"][0]["recall_state"], "empty")
                    key = details["memory"]["id"]
                self.assertEqual(await ombre.ingest(key, PAIR), "delivered")
                self.assertEqual(await ombre.lookup(key), "delivered")
                self.assertEqual(self.models.summaries, [PAIR])
                bucket, = await server.bucket_mgr.list_all()
                self.assertIn(FACT, await server.bucket_mgr.get_content(bucket["id"]))
                async with lab.run(ombre=ombre, delay=60):
                    await lab.wait(await lab.send("约好哪一天观星？", device=2), memory="pending")
                    reference = lab.calls[-1]["messages"][-1]["content"][0]["text"]
                    self.assertIn(FACT, reference)
            self.assertNotIn(END.encode(), ledger.read_bytes())

    async def test_legacy_at_limit_and_full_at_one_over(self):
        async with brain(self.root, self.models) as (server, client):
            server.config["dehydration"]["full_session_max_bytes"] = 96 * 1024
            self.models.items = []
            short = "甲" * 4000
            long = short + "🔭"
            self.assertEqual(await Ombre(client).ingest(KEY, short), "skipped")
            self.assertEqual(await Ombre(client).ingest("b" * 32, long), "skipped")
            self.assertEqual(self.models.summaries, [short, long])

    async def test_budget_disabled_exact_limit_and_auth(self):
        async with brain(self.root, self.models) as (server, client):
            data = {"session_text": PAIR, "fingerprint": KEY}
            config = server.config["dehydration"]
            size = len(PAIR.encode())
            denied = await client.post(PATH, headers={"X-Brain-Token": "wrong"}, json=data)
            self.assertEqual(denied.status_code, 401)
            self.assertEqual((await client.post(PATH, json=data)).status_code, 403)
            config["full_session_max_bytes"] = size - 1
            self.assertEqual((await client.post(PATH, json=data)).status_code, 413)
            self.assertEqual(self.models.summaries, [])
            config["full_session_max_bytes"] = size
            self.models.items = []
            self.assertEqual(await Ombre(client).ingest(KEY, PAIR), "skipped")
            self.assertEqual(self.models.summaries, [PAIR])
            self.assertEqual(await server.bucket_mgr.list_all(), [])

    async def test_repair_keeps_assistant_tail_and_no_partial_json_salvage(self):
        text = "【用户】请记住最后的约定。\n\n【助手】" + "甲" * 5100 + END + "  "
        responses = iter(['[{"content":"不完整记录"},', [{"content": FACT}]])
        self.models.summarize = lambda content: (next(responses), "stop")
        async with brain(self.root, self.models) as (server, client):
            server.config["dehydration"]["full_session_max_bytes"] = 96 * 1024
            self.assertEqual(await Ombre(client).ingest(KEY, text), "delivered")
            self.assertEqual(self.models.summaries, [text, text])
            bucket, = await server.bucket_mgr.list_all()
            self.assertIn(FACT, await server.bucket_mgr.get_content(bucket["id"]))

    async def test_incomplete_or_malformed_extraction_never_writes(self):
        async with brain(self.root, self.models) as (server, client):
            server.config["dehydration"]["full_session_max_bytes"] = 96 * 1024
            for i, (output, reason, calls) in enumerate((
                ([{"content": FACT}], "length", 1),
                ("broken", "stop", 2),
                ([{"content": FACT}, {"name": "缺内容"}], "stop", 1),
                ("", "stop", 1),
            )):
                self.models.summaries.clear()
                self.models.summarize = lambda content: (output, reason)
                self.assertEqual(await Ombre(client).ingest(str(i) * 32, PAIR), "unknown")
                self.assertEqual(self.models.summaries, [PAIR] * calls)
                self.assertEqual(await server.bucket_mgr.list_all(), [])


if __name__ == "__main__":
    run_checks()
