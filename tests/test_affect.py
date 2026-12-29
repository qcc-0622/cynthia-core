"""Model-driven mood, using a synthetic Gateway and temporary SQLite files."""

import asyncio
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cynthia.affect import Change
from cynthia.life import SettingsUpdate, TZ
from cynthia.store import Store
from tests.tool_lab import ANSWER, TOKEN
from tests.mood_lab import CARE, HOME, MoodLab

OTHER = {"Authorization": "Bearer device2"}


class MoodApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lab = MoodLab(self.enterContext(TemporaryDirectory()))
        self.client = await self.enterAsyncContext(self.lab.run(
            internal=self.lab.service(), token=TOKEN, delay=None, life_binding="phone",
            mood_models=("economy", "demo")))

    async def get(self, path="life/mood"):
        return (await self.client.get("/v1/" + path)).raise_for_status().json()

    async def configure(self, model="economy", enabled=True):
        cfg = await self.get("life/settings")
        return await self.client.put("/v1/life/settings", json={
            "revision": cfg["revision"], "settings": {"mood_enabled": enabled, "mood_model": model}})

    async def wait_for(self, status):
        async with asyncio.timeout(3):
            while True:
                mood = await self.get()
                if mood["latest"] and mood["latest"]["status"] == status:
                    return mood
                await asyncio.sleep(.01)

    async def test_explicit_model_switch_and_private_history(self):
        for path in ("life/models", "life/mood/history"):
            self.assertEqual((await self.client.get("/v1/" + path, headers=OTHER)).status_code, 403)
        self.assertEqual(await self.get("life/models"), {"models": ["economy", "demo"], "chat_model": "demo"})
        self.assertEqual((await self.configure("not-granted")).status_code, 422)
        (await self.configure()).raise_for_status()
        self.assertTrue((await self.get("life/settings"))["mood_calls_enabled"])
        self.lab.responses = [CARE, HOME]
        tid = await self.lab.send("嗓子很疼，去趟医院")
        await self.lab.wait(tid)
        first = await self.wait_for("applied")
        self.assertEqual(first["current"]["worry"], "身体状况")
        self.assertEqual(first["current"]["label"], "担心")
        self.assertEqual((await self.get("usage/latest"))["latest"]["input"], 100)
        (await self.configure("demo")).raise_for_status()
        await self.lab.wait(await self.lab.send("没事啦", device=2))
        second = await self.wait_for("applied")
        self.assertIsNone(second["current"]["worry"])
        self.assertEqual([n["label"] for n in second["notes"]], ["担心", "安心"])
        history = (await self.get("life/mood/history"))["items"]
        self.assertEqual([i["model_ref"] for i in history], ["demo", "economy"])
        self.assertNotIn("嗓子", str(history))
        self.assertEqual(len((await self.get("life/mood/history?limit=1"))["items"]), 1)
        calls = [p for p in self.lab.calls if p["purpose"] == "mood"]
        self.assertEqual([p["model_ref"] for p in calls], ["economy", "demo"])
        self.assertEqual(len(self.lab.queries), 2)
        self.assertFalse(self.lab.exports)
        self.assertFalse(calls[0]["tool_names"])
        self.assertIn(ANSWER, str(calls[0]))
        self.assertNotIn("测试人设", str(calls))
        self.assertNotIn("嗓子", str(calls[1]))
        self.assertIn("身体状况", str(calls[1]["messages"]))
        activity = await self.get("turns/" + tid + "/activity")
        self.assertEqual([r["purpose"] for r in activity["usage"]], ["chat", "mood"])
        self.assertEqual(activity["usage"][-1]["amount_micros"], 7)
        self.assertNotIn("身体状况", str(await self.get("messages")))

    async def test_no_blocking_ordered_updates_and_replay(self):
        (await self.configure()).raise_for_status()
        self.lab.responses = [CARE, HOME]
        self.lab.release.clear()
        tid = await self.lab.send("第一条")
        await asyncio.wait_for(self.lab.started.wait(), 2)
        await self.lab.wait(tid)
        self.assertEqual(tid, await self.lab.send("第一条"))
        await self.lab.wait(await self.lab.send("第二条", key="2"))
        self.assertEqual((await self.get())["latest"]["status"], "queued")
        self.assertEqual(len(self.lab.calls), 3)
        self.lab.release.set()
        await self.wait_for("applied")
        self.assertEqual(len(self.lab.calls), 4)
        self.assertIn("身体状况", str(self.lab.calls[-1]["messages"]))

    async def test_invalid_model_result_is_billed_but_not_applied(self):
        (await self.configure()).raise_for_status()
        self.lab.responses = [CARE | {"send": "bad"}, CARE]
        tid = await self.lab.send("模拟输入")
        await self.lab.wait(tid)
        mood = await self.wait_for("failed")
        self.assertEqual(mood["current"]["label"], "平静")
        self.assertFalse(mood["notes"])
        self.assertNotIn("bad", str(mood))
        activity = await self.get("turns/" + tid + "/activity")
        self.assertEqual(activity["usage"][-1]["billing"], "settled")
        await self.lab.wait(await self.lab.send("继续", key="2"))
        self.assertEqual((await self.wait_for("applied"))["current"]["label"], "担心")

    async def test_switch_while_running_discards_old_response(self):
        (await self.configure()).raise_for_status()
        self.lab.responses = [CARE, HOME]
        self.lab.release.clear()
        await self.lab.send("旧模型")
        await asyncio.wait_for(self.lab.started.wait(), 2)
        (await self.configure("demo")).raise_for_status()
        self.lab.release.set()
        await self.lab.wait(await self.lab.send("新模型", key="2"))
        mood = await self.wait_for("applied")
        self.assertEqual([n["label"] for n in mood["notes"]], ["安心"])
        self.assertEqual((await self.get("life/mood/history"))["items"][1]["status"], "skipped")

    async def test_timeout_never_retries_and_does_not_break_chat(self):
        (await self.configure()).raise_for_status()
        self.lab.release.clear()
        with patch("cynthia.affect.TIMEOUT", .1):
            tid = await self.lab.send("超时")
            await self.wait_for("failed")
        await self.lab.wait(tid)
        self.assertEqual(len(self.lab.calls), 2)
        self.assertEqual((await self.get("turns/" + tid + "/activity"))["usage"][-1]["billing"], "pending")
        self.assertEqual((await self.get("usage/latest"))["latest"]["input"], 100)

    async def test_sensitive_and_paused_inputs_never_sent_for_analysis(self):
        (await self.configure()).raise_for_status()
        await self.lab.wait(await self.lab.send("密码：example"))
        (await self.client.put("/v1/memory", json={"paused": True})).raise_for_status()
        await self.lab.wait(await self.lab.send("不记录", key="2"))
        self.assertIsNone((await self.get())["latest"])
        self.assertEqual([p["purpose"] for p in self.lab.calls], ["chat", "chat"])


class ModelStateTests(unittest.TestCase):
    def setUp(self):
        self.db = Store(Path(self.enterContext(TemporaryDirectory())) / "db")
        self.db.initialize(mode="integration")
        self.now = datetime(2026, 6, 14, 9, tzinfo=TZ).timestamp()
        self.life = self.db.life
        self.life.clock = lambda: self.now
        self.life.models = ("economy",)
        self.life.settings(SettingsUpdate(revision=0, settings=dict(
            mood_enabled=True, mood_model="economy", wake_enabled=True,
            gap_minutes=30, drive_threshold=.5, quiet_end=0, quiet_start=0)))

    def submit(self):
        self.db.submit("device", str(self.now), "合成输入")
        job = self.db.claim()
        self.db.complete(job["id"], job["attempt_id"], "回答")
        return self.life.claim_analysis()

    def settle(self, job, change=CARE):
        self.db.settle_usage(dict(attempt_id=job["attempt_id"], model="demo", upstream="lab",
                                  stop="end_turn", billing="settled", unit="CNY", input=42,
                                  output=12, cache_read=0, cache_write=0, amount_micros=7))
        self.life.finish_analysis(job["attempt_id"], Change(**change))

    def advance(self):
        self.now += 1800
        self.life.tick()
        return self.life.checks(1, 2**63-1)["items"][0]["reason"]

    def test_change_drives_wake_and_decays(self):
        self.settle(self.submit())
        self.assertEqual(self.advance(), "consider_contact")
        self.assertLess(self.life.mood()["current"]["emotions"]["担心"], .45)
        self.settle(self.submit())
        self.assertGreater(self.life.mood()["current"]["emotions"]["担心"], .8)
        self.now += 24 * 3600
        expected = (.45 * .5 ** .05 + .45) * .5 ** 2.4
        self.assertAlmostEqual(self.life.mood()["current"]["emotions"]["担心"], expected, places=4)
        self.now += 6 * 3600
        self.assertNotIn("担心", self.life.mood()["current"]["emotions"])
        self.assertEqual(self.life.mood()["current"]["worry"], "身体状况")

    def test_pending_and_space_suppress_wake(self):
        job = self.submit()
        self.assertEqual(self.advance(), "analysis_pending")
        self.settle(job, CARE | {"space": "request"})
        self.assertEqual(self.advance(), "requested_space")
        self.settle(self.submit(), HOME)
        self.assertEqual(self.advance(), "below_threshold")

    def test_delete_or_opt_out_discards_late_response_preserving_bill(self):
        for disable in (False, True):
            job = self.submit()
            if disable:
                self.life.settings(SettingsUpdate(revision=1, settings={}))
            else:
                self.db.delete_turn(job["id"], 1)
            self.settle(job)
            self.assertIsNone(self.life.mood()["current"])
            self.now += 1
        self.assertEqual(len(self.db.usage()), 2)

    def test_pause_discards_inflight_and_queued_without_resending(self):
        first = self.submit()
        self.now += 1
        self.assertIsNone(self.submit())
        self.db.memory_status(True)
        self.db.memory_status(False)
        self.settle(first)
        self.assertIsNone(self.life.claim_analysis())
        self.assertEqual([e["status"] for e in self.life.mood(10)["items"]], ["skipped", "skipped"])
        self.assertEqual(len(self.db.usage()), 1)

    def test_regeneration_and_duplicate_callback_do_not_change_first_analysis(self):
        job = self.submit()
        self.db.regenerate(job["id"], "device", "again", 1)
        retry = self.db.claim()
        self.db.complete(job["id"], retry["attempt_id"], "第二版")
        self.settle(job)
        first = self.life.mood()
        self.life.finish_analysis(job["attempt_id"], Change(**HOME))
        self.assertEqual(self.life.mood(), first)
        self.assertEqual(first["current"]["label"], "担心")
        self.assertIsNone(self.life.claim_analysis())

    def test_restart_has_no_second_charge(self):
        job = self.submit()
        self.db.initialize(mode="integration")
        self.assertIsNone(self.life.claim_analysis())
        self.assertEqual(self.life.mood()["latest"]["status"], "interrupted")
        self.settle(job)
        self.assertEqual(self.life.mood()["current"]["label"], "平静")
        self.assertEqual(len(self.db.usage()), 1)

    def test_schema_rejects_unbounded_or_private_model_output(self):
        for bad in ({"emotions": {"开心": 2}}, {"drives": {"care": float("nan")}},
                    {"space": True}, {"worry": "私人资料"}, {"pleasure": .51}, {"tool": "call"}):
            with self.assertRaises(ValueError):
                Change(**(CARE | bad))
