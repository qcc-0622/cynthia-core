"""Synthetic contacts and an accelerated server clock, without tool access."""

import sqlite3
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from cynthia.api import create_app
from cynthia.life import Policy, SettingsUpdate, TZ
from cynthia.mood import Mood, project
from cynthia.store import LATEST, Store
from tests.test_api import BINDINGS, PHONE, TELEGRAM


class LifeTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "lab.sqlite3"
        self.now = datetime(2026, 6, 14, 9, tzinfo=TZ).timestamp()
        self.open_store()

    def open_store(self):
        self.db = Store(self.path)
        self.db.initialize()
        self.life = self.db.life
        self.life.clock = lambda: self.now

    def configure(self, **changes):
        current = self.life.settings()
        return self.life.settings(SettingsUpdate(
            revision=current["revision"], settings=Policy(**(current["settings"] | changes))))

    def contact(self, text="下午面试", device="phone"):
        key = str(self.db.snapshot()["revision"])
        receipt, _ = self.db.submit(device, key, text)
        job = self.db.claim()
        self.assertEqual(job["id"], receipt["turn_id"])
        self.assertTrue(self.db.complete(job["id"], job["attempt_id"], "收到"))
        return job["id"]

    def checks(self):
        return self.life.checks(100, 2**63-1)["items"]

    def advance(self, minutes):
        self.now += minutes * 60
        self.life.tick()
        return self.checks()[0]["reason"]

    def test_halves_and_notes_compare_to_last_shown(self):
        mood = Mood(0, instant=(1., 0., 0.), base=(0.25, 0., 0.), emotions={"担心": 1.})
        mood.advance(7200)
        self.assertAlmostEqual(mood.instant[0] - mood.base[0], 0.375)
        mood.advance(14400)
        self.assertAlmostEqual(mood.drives["idle"], 0.5)
        mood.advance(36000)
        self.assertAlmostEqual(mood.emotions["担心"], 0.5)
        mood.advance(72 * 3600)
        self.assertAlmostEqual(mood.base[0], 0.125)
        rows = [dict(message_id=i, signal=s, at=0, note_threshold=.25)
                for i, s in enumerate(["contact", "share", "share"])]
        _, notes = project(rows, 0)
        self.assertEqual([x["message_id"] for x in notes], [0, 2])

    def test_opt_in_excludes_old_queued_failed_private_and_cancelled(self):
        self.contact()
        self.db.submit("phone", "old", "面试")
        self.configure(mood_enabled=True)
        job = self.db.claim()
        self.db.complete(job["id"], job["attempt_id"], "正常")
        self.contact("面试 密码：example")
        self.db.memory_status(True)
        self.contact()
        self.db.memory_status(False)
        queued, _ = self.db.submit("phone", "skip", "面试")
        self.db.cancel(queued["turn_id"])
        self.db.submit("phone", "fail", "面试")
        job = self.db.claim()
        self.db.fail(job["id"], job["attempt_id"])
        self.assertIsNone(self.life.mood()["current"])
        self.assertIsNone(self.life.tick())

    def test_edit_replay_and_erasure(self):
        self.configure(mood_enabled=True)
        turn = self.contact()
        first = self.life.mood()
        self.assertEqual(first["current"]["drives"]["care"], .35)
        self.assertFalse(self.db.submit("phone", "0", "下午面试")[1])
        self.db.regenerate(turn, "phone", "retry", 1)
        job = self.db.claim()
        self.db.complete(turn, job["attempt_id"], "新答复")
        self.db.select_answer(turn, 2, 1, None)
        self.assertEqual(first, self.life.mood())
        self.open_store()
        self.assertEqual(first, self.life.mood())
        self.db.delete_turn(turn, 3)
        self.assertIsNone(self.life.mood()["current"])
        self.assertEqual(self.life.mood()["notes"], [])

    def test_pause_resume_and_expiration(self):
        self.configure(keepalive_enabled=True, min_minutes=15, max_minutes=15)
        self.contact()
        self.assertEqual(self.advance(15), "recent_chat")
        self.configure(paused=True)
        self.now += 7200
        self.assertIsNone(self.life.tick())
        self.configure(paused=False)
        self.assertEqual(self.life.tick(), self.now + 900)
        self.assertEqual(self.advance(15), "review_tasks")
        self.now += 3600
        self.open_store()
        self.assertEqual(self.advance(0), "expired")
        self.assertEqual(len(self.checks()), 3)
        self.assertEqual(len(self.db.snapshot()["messages"]), 2)
        self.assertFalse(self.db.usage())
        self.assertFalse(self.db.exports())

    def test_overlap_restart_daily_cap_and_concurrent_ticks(self):
        self.configure(mood_enabled=True, wake_enabled=True, drive_threshold=.3, daily_cap=1,
                       gap_minutes=30, keepalive_enabled=True, min_minutes=30, max_minutes=30)
        self.contact()
        self.now += 1800
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(set(pool.map(lambda _: self.life.tick(), range(8))), {self.now + 1800})
        self.assertEqual([c["reason"] for c in self.checks()], ["coalesced", "consider_contact"])
        self.assertEqual(self.checks()[1]["drive"], "care")
        self.open_store()
        self.contact("好", "telegram")
        self.advance(30)
        self.assertEqual(self.checks()[1]["reason"], "daily_cap")
        self.assertEqual(len(self.db.snapshot()["messages"]), 4)
        self.assertFalse(self.db.usage())

    def test_foreground_wins_and_result_changes_decision(self):
        self.configure(mood_enabled=True, wake_enabled=True, drive_threshold=.3, gap_minutes=30)
        self.contact()
        self.now += 1800
        self.db.submit("telegram", "1", "结束啦")
        self.assertEqual(self.advance(0), "busy")
        job = self.db.claim()
        self.db.complete(job["id"], job["attempt_id"], "好")
        self.assertIsNone(self.life.mood()["current"]["worry"])
        self.assertEqual(self.advance(30), "below_threshold")

    def test_no_repeat_and_cross_midnight(self):
        self.now = datetime(2026, 6, 14, 22, tzinfo=TZ).timestamp()
        self.configure(mood_enabled=True, wake_enabled=True, drive_threshold=.3,
                       gap_minutes=30, check_minutes=15, quiet_start=23*60+30)
        self.contact()
        self.assertEqual(self.advance(15), "recent_chat")
        self.assertEqual(self.advance(15), "consider_contact")
        self.assertEqual(self.advance(15), "cooldown")
        self.assertEqual(self.advance(15), "awaiting_contact")
        self.assertEqual(self.advance(15), "awaiting_contact")
        self.assertEqual(self.advance(15), "quiet_hours")
        self.advance(15)
        self.assertEqual(self.advance(15), "quiet_hours")
        self.assertFalse(Policy().quiet(datetime(2026, 6, 15, 8)))
        self.assertFalse(Policy(quiet_start=60, quiet_end=60).quiet(datetime(2026, 6, 15, 1)))

    def test_v7_upgrade_without_history_replay(self):
        self.contact()
        before = self.db.snapshot()
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        db.executescript("DROP TABLE answer_metrics; DROP INDEX latest_reply; "
                         "DROP TABLE followups; DROP TABLE contact_drafts; DROP TABLE contact_reviews; DROP TABLE mood_jobs; DROP TABLE life; DROP TABLE mood_contacts; DROP TABLE life_checks;"
                         "PRAGMA user_version=7;")
        self.open_store()
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], LATEST)
        self.configure(mood_enabled=True)
        self.assertIsNone(self.life.mood()["current"])
        self.assertEqual(self.db.snapshot(), before)

    def test_server_clock_drains_due_work_at_startup_and_pages_checks(self):
        self.now = time.time() - 1802
        self.configure(mood_enabled=True, wake_enabled=True, drive_threshold=.3, gap_minutes=30,
                       keepalive_enabled=True, min_minutes=30, max_minutes=30, quiet_start=0, quiet_end=0)
        self.contact()
        app = create_app(self.path, BINDINGS, life_binding="phone")
        with TestClient(app) as client:
            for _ in range(100):
                url = "/v1/life/checks?limit=1"
                page = client.get(url, headers=PHONE).json()
                if page["items"]:
                    break
                time.sleep(.01)
            self.assertTrue(page["has_more"])
            last = page["items"][0]
            self.assertEqual(last["reason"], "coalesced")
            earlier = client.get(url + "&before=" + str(last["id"]), headers=PHONE).json()
            self.assertFalse(earlier["has_more"])
            self.assertEqual(earlier["items"][0]["reason"], "consider_contact")
            self.assertEqual(len(self.db.snapshot()["messages"]), 2)
        self.assertEqual(len(self.checks()), 2)

    def test_pause_only_stops_wakes_and_note_preference_preserves_timer(self):
        old = self.configure(mood_enabled=True, wake_enabled=True, keepalive_enabled=True)
        self.now += 15
        new = self.configure(show_notes=False)
        self.assertEqual(new["mood_due"], old["mood_due"])
        self.assertEqual(new["keepalive_due"], old["keepalive_due"])
        self.configure(paused=True)
        self.contact()
        self.assertEqual(self.life.mood()["current"]["label"], "担心")
        self.assertFalse(self.life.mood()["notes"])
        self.assertIsNone(self.life.tick())

    def test_http_owner_validation_and_cross_channel_state(self):
        async def model(messages):
            yield "好"

        app = create_app(self.path, BINDINGS, model=model, life_binding="phone")
        url = "/v1/life/settings"
        with TestClient(app) as client:
            for path in [url, "/v1/life/checks", "/v1/life/mood"]:
                self.assertEqual(client.get(path).status_code, 401)
                self.assertEqual(client.get(path, headers=TELEGRAM).status_code, 403)
                self.assertEqual(client.get(path, headers=PHONE).headers["cache-control"], "no-store")
            for opts in [{"min_minutes": 50, "max_minutes": 30}, {"daily_cap": -1},
                         {"mood_enabled": 1}, {"send": True}, {"wake_enabled": True}]:
                self.assertEqual(client.put(url, headers=PHONE, json={
                    "revision": 0, "settings": opts}).status_code, 422)
            body = {"revision": 0, "settings": {"mood_enabled": True}}
            self.assertEqual(client.put(url, headers=TELEGRAM, json=body).status_code, 403)
            self.assertTrue(client.put(url, headers=PHONE, json=body).json()["dry_run"])
            self.assertEqual(client.put(url, headers=PHONE, json=body).status_code, 409)
            for key, text, headers in [("1", "下午要去面试", PHONE), ("2", "结束啦", TELEGRAM)]:
                sent = client.post("/v1/messages", headers=headers, json={
                    "client_message_id": key, "content": text}).json()
                for _ in range(100):
                    turn = client.get("/v1/turns/" + sent["turn_id"], headers=PHONE).json()
                    if turn["state"] == "completed":
                        break
                    time.sleep(.01)
                state = client.get("/v1/life/mood", headers=PHONE).json()
                self.assertEqual(state["latest"]["message_id"], turn["message_id"])
                self.assertEqual(state["current"]["worry"], "面试结果" if key == "1" else None)
            self.assertEqual([n["label"] for n in state["notes"]], ["担心", "安心"])
            self.assertNotIn("安心", client.get("/v1/messages", headers=PHONE).text)
            self.assertNotIn("担心", client.get("/v1/events?follow=false", headers=PHONE).text)
            self.assertEqual(client.get("/v1/life/checks", headers=PHONE).json()["items"], [])
            client.put(url, headers=PHONE, json={"revision": 1, "settings": {}})
            self.assertIsNone(client.get("/v1/life/mood", headers=PHONE).json()["current"])
