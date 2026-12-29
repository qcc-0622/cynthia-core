"""Exercise autonomous contact choices without sending anything to any platform."""

import asyncio
import json
import unittest
from datetime import datetime
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from cynthia.api import create_app
from cynthia.gateway import Gateway
from cynthia.integration import Services
from cynthia.ombre import Ombre
from cynthia.outreach import Adapters, Endpoint, TZ
from gateway_lab.contact_sources import calendar_reader, memory_reader
from tests.mood_lab import MoodLab
from tests.tool_lab import TOKEN

NAMES = ["cynthia", "qq", "wechat", "telegram"]
BINDINGS = {"key-" + name: "device-" + name for name in NAMES}
PHONE = {"Authorization": "Bearer key-cynthia"}
TELE = {"Authorization": "Bearer key-telegram"}


class OutreachTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lab = lab = MoodLab(self.enterContext(TemporaryDirectory()))
        self.online = set(NAMES)
        self.signals = dict(diary="context", calendar="clear", todo="due", memory="clear")
        self.reads = []

        def reader(name):
            async def read(now):
                self.reads.append(name)
                return self.signals[name]
            return read

        adapters = Adapters({c: Endpoint("device-" + c, lambda key=c: key in self.online)
                             for c in NAMES}, readers={s: reader(s) for s in self.signals})
        backend = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(lab.service()), base_url="http://internal",
            headers={"Authorization": "Bearer " + TOKEN}))
        memory = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.MockTransport(lab.brain), base_url="http://memory"))
        app = create_app(lab.path, BINDINGS, life_binding="device-cynthia", outreach=adapters,
                         services=Services(Gateway(backend), Ombre(memory), "模拟人设", "demo",
                                           export_delay=None, draft_models=("demo",), outreach_models=("demo", "economy")))
        await self.enterAsyncContext(app.router.lifespan_context(app))
        self.rt = app.state.runtime
        self.life = self.rt.store.life
        self.now = datetime(2026, 6, 14, 10, tzinfo=TZ).timestamp()
        self.life.clock = lambda: self.now
        self.client = lab.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://app", headers=PHONE))
        self.cfg = {"keepalive_enabled": True, "min_minutes": 30, "max_minutes": 30,
                    "gap_minutes": 30, "outreach": {"channels": NAMES, "sources": list(self.signals),
                                                     "model": "economy"}}
        await self.configure()
        self.tid = await self.send("私聊示例", "1")

    async def configure(self):
        cfg = (await self.client.get("/v1/life/settings")).json()
        res = await self.client.put("/v1/life/settings", json={"revision": cfg["revision"], "settings": self.cfg})
        res.raise_for_status()

    async def send(self, text, key):
        res = await self.client.post("/v1/messages", headers=TELE, json={"content": text,
                                     "client_message_id": key})
        tid = res.raise_for_status().json()["turn_id"]
        await self.lab.wait(tid)
        return tid

    async def scan(self, response=None):
        if response is not None:
            self.lab.responses.append(response)
        self.now += 1800
        await self.life.scan(self.rt)
        return (await self.client.get("/v1/life/checks")).json()["items"][0]

    def payload(self):
        return json.loads(self.lab.calls[-1]["messages"][0]["content"][0]["text"])

    async def test_model_picks_wechat_after_telegram_without_broadcast(self):
        item = await self.scan({"channel": "wechat", "basis": "timing"})
        self.assertEqual((item["action"], item["channel"], item["decision_reason"]),
                         ("contact", "wechat", "model_timing"))
        self.assertEqual(self.payload()["last_channel"], "telegram")
        self.assertEqual(self.payload()["channels"], NAMES)
        self.assertEqual(self.payload()["minutes_since_contact"], 30)
        self.assertEqual(item["signals"], self.signals)
        self.assertEqual(self.lab.calls[-1]["tool_names"], [])
        self.assertNotIn("私聊示例", str(self.payload()))
        self.assertNotIn("device-", str(self.payload()))
        self.assertEqual(len((await self.client.get("/v1/messages")).json()["messages"]), 2)
        self.assertEqual(len(self.lab.queries), 1)
        self.assertEqual(self.rt.store.latest_usage()["input"], 100)
        self.assertEqual([e["purpose"] for e in self.rt.store.usage()], ["chat", "outreach"])
        self.assertEqual((await self.scan())["reason"], "awaiting_contact")
        self.assertEqual(len(self.lab.calls), 2)

    async def test_model_can_wait_then_pick_qq_or_telegram(self):
        item = await self.scan({"channel": None})
        self.assertEqual(item["decision_reason"], "model_wait")
        self.assertIsNone(item["channel"])
        self.assertEqual((await self.scan({"channel": "qq"}))["channel"], "qq")
        await self.send("接着聊", "2")
        self.assertEqual((await self.scan({"channel": "telegram"}))["channel"], "telegram")

    async def test_private_and_offline_never_fall_back(self):
        self.signals["memory"] = "follow_up"
        self.online.remove("cynthia")
        self.assertEqual((await self.scan())["decision_reason"], "private_unavailable")
        self.online.add("cynthia")
        self.assertEqual((await self.scan({"channel": "qq"}))["decision_reason"], "channel_rejected")
        self.assertEqual(self.payload()["channels"], ["cynthia"])
        self.assertEqual((await self.scan({"channel": "cynthia"}))["channel"], "cynthia")

    async def test_channel_and_reader_failure(self):
        self.online.clear()
        self.assertEqual((await self.scan())["decision_reason"], "no_available_channel")
        self.assertFalse(self.reads)
        self.online.add("qq")
        self.signals["calendar"] = "busy"
        self.assertEqual((await self.scan())["decision_reason"], "busy_schedule")
        self.signals["calendar"] = "不可信的正文"
        item = await self.scan()
        self.assertEqual(item["decision_reason"], "source_unavailable")
        self.assertNotIn("不可信", str(item))
        self.assertEqual(len(self.lab.calls), 1)

    async def test_mid_decision_chat_invalidates_choice_and_retains_bill(self):
        self.lab.release.clear()
        task = asyncio.create_task(self.scan({"channel": "telegram"}))
        await asyncio.wait_for(self.lab.started.wait(), 2)
        await self.send("我已经回来了", "2")
        self.lab.release.set()
        result = await task
        self.assertEqual(result["decision_reason"], "conversation_changed")
        self.assertIsNone(result["channel"])
        self.assertEqual(self.rt.store.usage()[1]["state"], "settled")

    async def test_unavailable_at_commit_and_malformed_answers(self):
        self.lab.release.clear()
        task = asyncio.create_task(self.scan({"channel": "qq"}))
        await asyncio.wait_for(self.lab.started.wait(), 2)
        self.online.remove("qq")
        self.lab.release.set()
        self.assertEqual((await task)["decision_reason"], "channel_unavailable")
        for choice in [{"channel": "qq", "send": True}, {"channel": "email"}, {"channel": ["wechat"]}]:
            item = await self.scan(choice)
            self.assertEqual(item["decision_reason"], "review_failed")
            self.assertIsNone(item["channel"])

    async def test_owner_only_and_no_unbound_or_duplicate_bindings(self):
        url = "/v1/life/channels"
        self.assertEqual((await self.client.get(url, headers=TELE)).status_code, 403)
        self.assertEqual((await self.client.get(url, headers={"Authorization": ""})).status_code, 401)
        state = await self.client.get(url)
        self.assertEqual(state.headers["cache-control"], "no-store")
        self.assertEqual(state.json()["bound"], NAMES)
        self.assertNotIn("device-", state.text)
        for name in ("device-cynthia", "not-bound"):
            with self.assertRaises(ValueError):
                Adapters({"qq": Endpoint(name, lambda: True)}).validate(BINDINGS, "device-cynthia")
        for cfg in ({"channels": NAMES}, {"model": "not-allowed"}, {"channels": ["qq", "qq"]},
                    {"channels": ["telegram", "email"]}, {"sources": ["admin"]}):
            result = await self.client.put("/v1/life/settings", json={
                "revision": 1, "settings": {"outreach": {"channels": NAMES, "model": "demo"} | cfg
                                            if cfg != {"channels": NAMES} else cfg}})
            self.assertEqual(result.status_code, 422)

    async def test_model_cap_and_contact_cap_are_independent(self):
        self.cfg["outreach"]["model_daily_cap"] = 1
        await self.configure()
        await self.scan({"channel": None})
        self.assertEqual((await self.scan())["decision_reason"], "model_daily_cap")
        self.cfg["daily_cap"] = 1
        self.cfg["outreach"].update(model_daily_cap=3, model="demo")
        await self.configure()
        self.assertEqual((await self.scan({"channel": "qq"}))["channel"], "qq")
        self.assertEqual(self.lab.calls[-1]["model_ref"], "demo")
        await self.send("新话题", "2")
        self.assertEqual((await self.scan())["reason"], "daily_cap")

    async def test_pause_while_waiting_and_resume(self):
        self.lab.release.clear()
        task = asyncio.create_task(self.scan({"channel": "wechat"}))
        await asyncio.wait_for(self.lab.started.wait(), 2)
        self.cfg["paused"] = True
        await self.configure()
        self.lab.release.set()
        self.assertEqual((await task)["decision_reason"], "settings_changed")
        self.cfg["paused"] = False
        await self.configure()
        self.assertEqual((await self.scan({"channel": "cynthia"}))["channel"], "cynthia")

    async def test_private_approved_options_still_chosen_by_model(self):
        self.cfg["outreach"]["private_channels"] = ["cynthia", "telegram"]
        self.signals["diary"] = "follow_up"
        await self.configure()
        item = await self.scan({"channel": "telegram"})
        self.assertEqual(self.payload()["channels"], ["cynthia", "telegram"])
        self.assertEqual(item["channel"], "telegram")

    async def test_model_timeout_has_no_fallback_or_charge_replay(self):
        self.lab.release.clear()
        with patch("cynthia.outreach.TIMEOUT", .15):
            item = await self.scan({"channel": "qq"})
        self.assertIsNone(item["channel"])
        self.assertEqual(item["decision_reason"], "review_failed")
        self.assertEqual(self.rt.store.pending_usage(), [item["attempt_id"]])
        self.assertEqual(len(self.lab.calls), 2)

    async def test_joint_wake_scans_make_one_choice(self):
        self.cfg.update(mood_enabled=True, wake_enabled=True, drive_threshold=.3)
        await self.configure()
        await self.send("下午面试", "2")
        self.lab.responses.append({"channel": "cynthia", "basis": "care"})
        self.now += 1800
        await asyncio.gather(*(self.life.scan(self.rt) for _ in range(4)))
        items = (await self.client.get("/v1/life/checks")).json()["items"]
        self.assertEqual([i["reason"] for i in items], ["coalesced", "consider_contact"])
        self.assertEqual(self.payload()["drive"], "care")
        self.assertEqual(self.payload()["mood"], "担心")
        self.assertEqual(self.payload()["channels"], ["cynthia"])
        self.assertEqual(len([c for c in self.lab.calls if c["purpose"] == "outreach"]), 1)

    async def test_restart_abandons_interrupted_review(self):
        self.now += 1800
        jobs = []
        await self.rt.write(self.life.tick, jobs)
        self.assertEqual(len(jobs), 1)
        await self.rt.write(self.rt.store.initialize, mode="integration")
        await self.life.scan(self.rt)
        item = (await self.client.get("/v1/life/checks")).json()["items"][0]
        self.assertEqual(item["decision_reason"], "interrupted")
        self.assertEqual(len(self.lab.calls), 1)

    async def previews(self):
        response = await self.client.get("/v1/life/initiative")
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.raise_for_status().json()

    async def test_draft_private_and_expiring(self):
        self.cfg["outreach"]["draft_model"] = "demo"
        await self.configure()
        self.lab.responses = [{"channel": "wechat"}, "带伞了吗？"]
        self.assertEqual((await self.scan())["action"], "contact")
        item = (await self.previews())["drafts"][0]
        self.assertEqual((item["body"], item["channel"]), ("带伞了吗？", "wechat"))
        self.assertEqual([r["purpose"] for r in self.rt.store.usage()], ["chat", "outreach", "draft"])
        self.assertEqual(self.lab.calls[-1]["model_ref"], "demo")
        self.assertIn("模拟人设", str(self.lab.calls[-1]["system"]))
        self.assertEqual(self.lab.calls[-1]["messages"][0]["content"][0]["text"], "私聊示例")
        self.assertEqual(len(self.lab.queries), 1)
        self.assertEqual((await self.client.get("/v1/life/initiative", headers=TELE)).status_code, 403)
        for path in ("messages", "life/checks", "events?follow=false", "turns/" + self.tid + "/activity"):
            self.assertNotIn("带伞了吗", (await self.client.get("/v1/" + path)).text)
        self.now += 86400
        self.assertFalse((await self.previews())["drafts"])

    async def test_draft_suppression_and_invalidation(self):
        self.cfg["outreach"]["draft_model"] = "demo"
        await self.configure()
        for text in ("[PASS]", "PASS", "密码：abcd", "<think>隐藏内容</think>", "字" * 501):
            self.lab.responses = [{"channel": "qq"}, text]
            self.assertEqual((await self.scan())["decision_reason"], "draft_withheld")
            self.assertFalse((await self.previews())["drafts"])
        self.lab.responses = [{"channel": "qq"}, "晚上好"]
        await self.scan()
        self.assertTrue((await self.previews())["drafts"])
        await self.send("我回来了", "2")
        self.assertFalse((await self.previews())["drafts"])

    async def test_duplicate_or_inflight_draft_cannot_be_kept(self):
        self.cfg["outreach"]["draft_model"] = "demo"
        await self.configure()
        self.lab.responses = [{"channel": "cynthia"}, "私聊示例！"]
        self.assertEqual((await self.scan())["decision_reason"], "draft_withheld")
        started, release = asyncio.Event(), asyncio.Event()
        original = self.rt._stream_inference

        async def delayed(services, request, on_text):
            if request["purpose"] == "draft":
                started.set()
                await release.wait()
            return await original(services, request, on_text)

        self.lab.responses = [{"channel": "cynthia"}, "刚才聊的事情怎么样了？"]
        with patch.object(self.rt, "_stream_inference", delayed):
            task = asyncio.create_task(self.scan())
            await asyncio.wait_for(started.wait(), 2)
            await self.send("刚才已经说完了", "2")
            release.set()
            self.assertEqual((await task)["decision_reason"], "conversation_changed")
        self.assertFalse((await self.previews())["drafts"])
        bills = [r for r in self.rt.store.usage() if r["purpose"] == "draft"]
        self.assertEqual([b["state"] for b in bills], ["settled", "settled"])

    async def test_changed_settings_and_unapproved_models(self):
        self.cfg["outreach"].update(planning=True, draft_model="demo")
        await self.configure()
        await self.scan({"channel": None, "plan": {"task": "review", "after_minutes": 30}})
        self.cfg["paused"] = True
        await self.configure()
        plan = (await self.previews())["plans"][0]
        self.assertEqual((plan["state"], plan["reason"]), ("cancelled", "settings_changed"))
        self.cfg["outreach"]["draft_model"] = "other"
        with self.assertRaises(httpx.HTTPStatusError) as exc:
            await self.configure()
        self.assertEqual(exc.exception.response.status_code, 422)

    async def test_planned_review_restarts_and_drafts_once(self):
        self.cfg["outreach"].update(planning=True, draft_model="demo")
        await self.configure()
        result = await self.scan({"channel": None, "plan": {"task": "calendar", "after_minutes": 45}})
        self.assertEqual(result["decision_reason"], "scheduled")
        plan = (await self.previews())["plans"][0]
        self.assertEqual(plan["due"], self.now + 2700)
        await self.rt.write(self.rt.store.initialize, mode="integration")
        self.assertEqual((await self.scan())["reason"], "plan_pending")
        self.lab.responses = [{"channel": "telegram"}, "这会儿有空吗？"]
        self.now += 900
        await asyncio.gather(*(self.life.scan(self.rt) for _ in range(3)))
        current = await self.previews()
        self.assertEqual(current["plans"][0]["state"], "completed")
        self.assertEqual(current["drafts"][0]["body"], "这会儿有空吗？")
        self.assertEqual(len(self.lab.calls), 4)
        self.assertIn("scheduled_review", str(self.lab.calls[-2]))
        self.assertEqual(self.reads.count("calendar"), 2)

    async def test_plan_stops_on_new_contact_cancel_or_expiry(self):
        self.cfg["outreach"]["planning"] = True
        await self.configure()
        schedule = {"channel": None, "plan": {"task": "todo", "after_minutes": 20}}
        for i, state in enumerate(("cancelled", "cancelled", "expired")):
            item = await self.scan(schedule)
            self.assertEqual(item["decision_reason"], "scheduled")
            if i == 0:
                path = "/v1/life/plans/" + str(item["id"])
                self.assertEqual((await self.client.delete(path, headers=TELE)).status_code, 403)
                self.assertTrue((await self.client.delete(path)).json()["cancelled"])
                self.assertFalse((await self.client.delete(path)).json()["cancelled"])
            elif i == 2:
                await self.scan()
            await self.send("新消息", str(i + 2))
            self.assertEqual((await self.previews())["plans"][0]["state"], state)

    async def test_plan_cannot_chain_or_expand_permissions(self):
        self.cfg["outreach"].update(planning=True, sources=["calendar"])
        await self.configure()
        forbidden = {"channel": None, "plan": {"task": "memory", "after_minutes": 30}}
        self.assertEqual((await self.scan(forbidden))["decision_reason"], "plan_rejected")
        schedule = {"channel": None, "plan": {"task": "review", "after_minutes": 30}}
        await self.scan(schedule)
        await self.scan(schedule)
        records = (await self.client.get("/v1/life/checks")).json()["items"]
        self.assertEqual(records[0]["reason"], "coalesced")
        self.assertEqual(records[1]["decision_reason"], "plan_rejected")
        self.assertEqual(len((await self.previews())["plans"]), 1)

    async def test_calendar_and_expiring_memory_snapshot(self):
        async def schedule(start, end):
            return [(start + 60, end), (start - 30, start + 20)]

        async def snapshot():
            return [{"review_at": self.now, "expires_at": self.now + 3600, "resolved": False}]

        self.assertEqual(await calendar_reader(schedule)(self.now), "busy")
        self.assertEqual(await memory_reader(snapshot)(self.now), "follow_up")
        self.assertEqual(await memory_reader(snapshot)(self.now + 3600), "clear")
