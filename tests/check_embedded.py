"""Run the companion under a trusted isolated gateway.main.app, no outbound access."""

import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from cynthia.gateway import Gateway
from cynthia.voice import Recognizer
from tests.test_voice import wav
from cynthia.integration import Services
from cynthia.ombre import Ombre
from cynthia.outreach import Adapters, Endpoint
from gateway_lab.contact_sources import diary_signal, reminder_signal
from gateway_lab.embedded import PREFIX, mount_companion
from tests.check_gateway_pool import isolate
from tests.tool_lab import TOKEN
from tests.mood_lab import MoodLab, CARE


class EmbeddedCheck(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from gateway import main, db, auth
        from gateway.routers import usage_api

        async def noop():
            pass

        for target in ("gateway.main.keepalive_loop", "gateway.main.balance_monitor_loop",
                       "gateway.main.price_sync_loop", "gateway.services.balance_guard.balance_watch_loop",
                       "gateway.services.reprice.reprice_now"):
            self.enterContext(patch(target, noop))
        self.enterContext(patch.object(auth, "GATEWAY_API_KEY", "gateway-test-only"))
        lab = self.lab = MoodLab(Path(tempfile.mkdtemp()))
        self.addAsyncCleanup(db.close_db)
        self.host = main.app
        # Run the isolated inference adapter inside the same Python process.
        internal = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://in-process.invalid", transport=httpx.ASGITransport(lab.service()),
            headers={"Authorization": "Bearer " + TOKEN}))
        memory = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://brain.invalid", transport=httpx.MockTransport(lab.brain)))
        async def recognize(raw, kind):
            return "只进草稿", None

        opts = dict(asr=Recognizer("mock", "fixture", ("audio/wav",), 60000, recognize),
                    bindings={"device1": "phone", "device2": "telegram-sim"}, owner="phone",
                    outreach=Adapters({"cynthia": Endpoint("phone", lambda: True),
                                       "telegram": Endpoint("telegram-sim", lambda: True)},
                                      readers={"diary": diary_signal, "todo": reminder_signal}),
                    services=Services(Gateway(internal), Ombre(memory), "合成人设", "demo", export_delay=None,
                                      mood_models=("demo", "economy"), outreach_models=("economy",)))
        with self.assertRaises(ValueError):
            mount_companion(self.host, path=db.DB_PATH, **opts)
        with self.assertRaises(ValueError):
            mount_companion(self.host, path=lab.path, compat_clients={"gateway-test-only": "orange"}, **opts)
        mount_companion(self.host, path=lab.path, compat_clients={"orange-test": "orange"}, **opts)
        with self.assertRaises(ValueError):
            mount_companion(self.host, path=lab.path, **opts)
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://local" + PREFIX, transport=httpx.ASGITransport(self.host),
            headers={"Authorization": "Bearer device1"}))
        lab.client = self.client
        self.now = datetime.now(usage_api.TZ).isoformat()

    async def test_one_host(self):
        from gateway import db, diary

        client = self.client
        other = {"Authorization": "Bearer device2"}
        async with self.host.router.lifespan_context(self.host):
            self.assertEqual((await client.get("http://local/health")).status_code, 200)
            self.assertEqual((await client.get("http://local/api/usage/daily")).status_code, 401)
            for path in ("/v1/diary", "/v1/usage/daily", "/v1/life/mood"):
                self.assertEqual((await client.get(path, headers=other)).status_code, 403)
                self.assertEqual((await client.get(path, headers={"Authorization": ""})).status_code, 401)

            entry = await diary.create_entry(content="合成正文", title="雨停以后", tags=["花"])
            items = await client.get("/v1/diary", params={"tag": "花"})
            self.assertEqual(items.headers["cache-control"], "no-store")
            self.assertEqual(items.json()["entries"][0]["slug"], entry["slug"])
            self.assertNotIn("content", items.json()["entries"][0])
            path = "/v1/diary/" + entry["slug"]
            self.assertEqual((await client.get(path)).json()["content"], "合成正文")
            await diary.update_entry(entry["slug"], content="改过的正文")
            self.assertEqual((await client.get(path)).json()["content"], "改过的正文")
            self.assertEqual((await client.get(path, headers=other)).status_code, 403)
            self.assertEqual((await client.delete(path)).status_code, 405)
            with patch.object(diary, "is_enabled", return_value=False):
                self.assertEqual((await client.get(path)).status_code, 404)
            await db.save_conversation("fixture", "assistant", "private", timestamp=self.now,
                                       tokens_in=100, cache_read_tokens=900, cost_usd=.25)
            daily = (await client.get("/v1/usage/daily")).json()
            gateway_report = await client.get("http://local/api/usage/daily?day_start_hour=5",
                                              headers={"Authorization": "Bearer gateway-test-only"})
            self.assertEqual(gateway_report.status_code, 200)
            self.assertEqual(gateway_report.json()["daily"], daily["daily"])
            self.assertEqual(daily["day_start_hour"], 5)
            self.assertEqual(daily["asr_usage"]["today"]["messages"], 0)
            self.assertEqual(daily["pending"]["asr"], 0)
            self.assertEqual(daily["today"]["hit_rate"], 90.)
            self.assertEqual(daily["today"]["cost"], .25)
            self.assertNotIn("private", str(daily))
            result = await client.post("/v1/transcribe", content=wav(), headers={"Content-Type": "audio/wav"})
            self.assertEqual(result.json()["text"], "只进草稿")
            report = (await client.get("/v1/usage/daily")).json()
            self.assertEqual(report["asr_usage"]["today"]["messages"], 1)
            self.assertEqual(report["companion_amount_micros"]["asr"]["CNY"], 1000)
            self.assertEqual(report["today"], daily["today"])
            self.assertNotIn("只进草稿", str(report))

            setup = await client.put("/v1/life/settings", json={
                "revision": 0, "settings": {"mood_enabled": True, "wake_enabled": True}})
            self.assertTrue(setup.json()["dry_run"])
            await self.lab.wait(await self.lab.send("下午去面试"))
            self.assertEqual((await client.get("/v1/life/mood")).json()["current"]["worry"], "面试结果")
            tid = await self.lab.send("结束啦", device=2)
            await self.lab.wait(tid)
            mood = (await client.get("/v1/life/mood")).json()
            self.assertEqual(mood["current"]["label"], "安心")
            self.assertIsNone(mood["current"]["worry"])
            latest = (await client.get("/v1/usage/latest")).json()["latest"]
            self.assertEqual(latest["attempt_id"], self.lab.calls[-1]["attempt_id"])
            self.assertEqual(latest["turn_id"], tid)
            self.assertEqual(latest["message_id"], mood["latest"]["message_id"])
            self.assertEqual(len((await client.get("/v1/messages")).json()["messages"]), 4)
            self.assertEqual(len(self.lab.calls), 2)
            self.assertFalse(self.lab.exports)
            await self.check_provider_routes()
            await self.check_reports()
            await self.check_mood()
            await self.check_contact()
        self.assertFalse(any(t.get_name() in {"life-clock", "cynthia-worker", "mood-analysis"} for t in asyncio.all_tasks()))

    async def check_contact(self):
        app = self.host.state.companion
        runtime = app.state.runtime
        life = runtime.store.life
        now = life.clock()
        life.clock = lambda: now
        config = (await self.client.get("/v1/life/settings")).json()
        config["settings"].update(keepalive_enabled=True, min_minutes=30, max_minutes=30,
                                  quiet_start=0, quiet_end=0, wake_enabled=False,
                                  outreach={"model": "economy", "channels": ["telegram", "cynthia"],
                                            "sources": ["diary", "todo"]})
        (await self.client.put("/v1/life/settings", json={
            "revision": config["revision"], "settings": config["settings"]})).raise_for_status()
        self.lab.responses = [{"channel": "cynthia", "basis": "privacy"}]
        now += 1800
        app.state.life_changed.set()
        async with asyncio.timeout(4):
            while True:
                page = (await self.client.get("/v1/life/checks")).json()
                if page["items"] and page["items"][0]["action"] in ("contact", "wait"):
                    break
                await asyncio.sleep(.02)
        item = page["items"][0]
        self.assertEqual(item["signals"], {"diary": "context", "todo": "clear"})
        self.assertEqual(item["channel"], "cynthia")
        self.assertNotIn("改过的正文", str(self.lab.calls[-1]))
        self.assertNotIn("身体状况", str(self.lab.calls[-1]))
        self.assertEqual(len((await self.client.get("/v1/messages")).json()["messages"]), 8)
        daily = (await self.client.get("/v1/usage/daily")).json()
        self.assertEqual(daily["outreach_usage"]["today"]["messages"], 1)
        self.assertEqual(daily["companion_amount_micros"]["outreach"]["CNY"], 7)
        self.assertEqual(daily["companion_amount_micros"]["chat"]["CNY"], 1200)
        self.assertEqual(daily["companion_amount_micros"]["mood"]["CNY"], 7)

    async def check_mood(self):
        config = (await self.client.get("/v1/life/settings")).json()
        config["settings"]["mood_model"] = "economy"
        (await self.client.put("/v1/life/settings", json={
            "revision": config["revision"], "settings": config["settings"]})).raise_for_status()
        self.lab.responses = [CARE]
        tid = await self.lab.send("有点不舒服", key="mood1", device=2)
        await self.lab.wait(tid)
        async with asyncio.timeout(3):
            while True:
                mood = (await self.client.get("/v1/life/mood")).json()
                if mood["latest"]["status"] == "applied":
                    break
                await asyncio.sleep(.01)
        self.assertEqual(mood["current"]["worry"], "身体状况")
        self.assertEqual(mood["latest"]["model_ref"], "economy")
        daily = (await self.client.get("/v1/usage/daily")).json()
        self.assertEqual(daily["mood_usage"]["today"]["messages"], 1)
        self.assertEqual(daily["mood_usage"]["today"]["input"], 42)
        self.assertEqual(daily["companion_amount_micros"]["mood"]["CNY"], 7)
        self.assertEqual(daily["companion_amount_micros"]["chat"]["CNY"], 1200)
        self.assertEqual(daily["summary_usage"]["today"]["messages"], 0)
        latest = (await self.client.get("/v1/usage/latest")).json()["latest"]
        self.assertEqual(latest["input"], 100)
        self.assertEqual(latest["turn_id"], tid)

    async def check_provider_routes(self):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(self.host),
                                     base_url="http://local") as orange:
            headers = {"x-api-key": "orange-test", "Idempotency-Key": "third"}
            discover = await orange.get("/v1/models", headers=headers)
            self.assertEqual(discover.json()["data"][0]["id"], "cynthia")
            body = {"model": "cynthia", "messages": [{"role": "user", "content": "我到家了"}]}
            a = await orange.post("/v1/messages", headers=headers, json=body)
            self.assertEqual(a.status_code, 200, a.text)
            b = await orange.post("/v1/chat/completions", json=body,
                                  headers={"Authorization": "Bearer orange-test", "Idempotency-Key": "third"})
            self.assertEqual(a.headers["X-Companion-Turn"], b.headers["X-Companion-Turn"])
            self.assertEqual((await orange.post("/v1/messages", json=body)).status_code, 401)
            self.assertEqual((await orange.get(PREFIX + "/v1/diary", headers=headers)).status_code, 401)
            self.assertEqual(len(self.lab.calls), 3)
            self.assertIn("结束啦", str(self.lab.calls[-1]))
            self.assertIn("下午去面试", str(self.lab.calls[-1]))
            messages = (await self.client.get("/v1/messages")).json()["messages"]
            self.assertEqual([m["source"] for m in messages[::2]], ["phone", "telegram-sim", "orange"])
            self.assertEqual(len(messages), 6)
            mood = (await self.client.get("/v1/life/mood")).json()
            self.assertEqual(mood["latest"]["message_id"], messages[-1]["id"])
            self.assertEqual((await self.client.get("/v1/usage/latest")).json()["latest"]["turn_id"],
                             a.headers["X-Companion-Turn"])

    async def check_reports(self):
        from gateway import costs, db
        client = self.client
        together = (await client.get("/v1/usage/daily")).json()
        self.assertEqual(together["today"]["messages"], 4)
        self.assertEqual(together["today"]["cost"], .2509)
        self.assertEqual(together["today"]["hit_rate"], round(900 / 1300 * 100, 1))
        self.assertEqual(together["companion_amount_micros"]["chat"]["CNY"], 900)
        self.assertEqual(sum(h["messages"] for h in together["hourly_today"]), 4)
        original = await client.get("http://local/api/usage/daily?day_start_hour=5",
                                    headers={"Authorization": "Bearer gateway-test-only"})
        self.assertEqual(original.json()["today"]["messages"], 1)
        # Historical pricing identifies credits by upstream. A new CNY receipt on
        # the same route must still enter the CNY chart, exactly once.
        await db.save_conversation("credit", "assistant", "private", timestamp=self.now,
                                   upstream_name="local", cost_usd=12)
        with patch.object(costs, "credit_upstreams", return_value=["local"]):
            split = (await client.get("/v1/usage/daily")).json()
        self.assertEqual(split["credits"]["today"]["credits"], 12)
        self.assertEqual(split["credits"]["today"]["messages"], 1)
        self.assertEqual(split["today"], together["today"])
        self.assertEqual(split["hourly_today"], together["hourly_today"])


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("python -B -m tests.check_embedded PATH_TO_TRUSTED_GATEWAY")
    source = Path(sys.argv.pop()).resolve(strict=True)
    old = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            isolate(source, Path(tmp))
            Path("gateway/static").mkdir()
            unittest.main(verbosity=2)
        finally:
            os.chdir(old)
