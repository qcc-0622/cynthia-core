"""P1 HTTP acceptance tests. All requests stay in the in-process ASGI transport."""

import asyncio
import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event

from fastapi.testclient import TestClient

from cynthia.api import create_app


BINDINGS = {"test-device-a": "phone", "test-device-b": "telegram"}
PHONE = {"Authorization": "Bearer test-device-a"}
TELEGRAM = {"Authorization": "Bearer test-device-b"}


class ApiTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "conversation.sqlite3"

    def client(self, **options):
        return TestClient(create_app(self.path, BINDINGS, **options))

    def send(self, client, text, key="1", device=PHONE):
        response = client.post(
            "/v1/messages",
            headers=device,
            json={"client_message_id": key, "content": text},
        )
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()

    def wait_turn(self, client, receipt, target="completed"):
        deadline = time.monotonic() + 4
        while True:
            response = client.get("/v1/turns/" + receipt["turn_id"], headers=PHONE)
            self.assertEqual(response.status_code, 200, response.text)
            turn = response.json()
            if turn["state"] == target:
                return turn
            if time.monotonic() >= deadline:
                self.fail(f"Expected {target}, got {turn}")
            time.sleep(0.01)

    def test_t01_two_devices_share_context_and_history(self):
        contexts = []

        async def model(messages):
            contexts.append([(m["role"], m["content"]) for m in messages])
            yield "祝你顺利。" if len(contexts) == 1 else "面试怎么样？"

        with self.client(model=model) as client:
            first = self.send(client, "下午去面试")
            self.wait_turn(client, first)
            second = self.send(client, "结束啦", device=TELEGRAM)
            self.wait_turn(client, second)
            self.assertEqual(contexts, [
                [("user", "下午去面试")],
                [("user", "下午去面试"), ("assistant", "祝你顺利。"), ("user", "结束啦")],
            ])
            history = client.get("/v1/messages", headers=PHONE).json()
            self.assertEqual(history, client.get("/v1/messages", headers=TELEGRAM).json())
            rows = history["messages"]
            self.assertEqual([row["content"] for row in rows],
                             ["下午去面试", "祝你顺利。", "结束啦", "面试怎么样？"])
            self.assertEqual([rows[i]["source"] for i in (0, 2)], ["phone", "telegram"])
            self.assertEqual(len({row["id"] for row in rows}), 4)
            page = client.get("/v1/messages?limit=2", headers=PHONE).json()
            self.assertTrue(page["has_more"])
            self.assertEqual(page["messages"], rows[-2:])
            older = client.get(f"/v1/messages?limit=2&before_seq={rows[2]['seq']}", headers=PHONE)
            self.assertEqual(older.json()["messages"], rows[:2])
            self.assertFalse(older.json()["has_more"])

    def test_t02_concurrent_retries_are_scoped_to_device(self):
        start = Barrier(5, timeout=5)
        body = {"client_message_id": "same-key", "content": "你好"}

        def post(device):
            start.wait()
            return client.post("/v1/messages", headers=device, json=body)

        with self.client() as client:
            with ThreadPoolExecutor(max_workers=5) as pool:
                *phone, other = pool.map(post, [PHONE] * 4 + [TELEGRAM])
            self.assertCountEqual([r.status_code for r in phone], [202, 200, 200, 200])
            self.assertEqual(other.status_code, 202)
            for key in ("turn_id", "message_id", "seq", "event_id"):
                self.assertEqual(len({r.json()[key] for r in phone}), 1)
                self.assertNotEqual(other.json()[key], phone[0].json()[key])
            for change in ({"content": "改过了"}, {"reply_to": other.json()["message_id"]}):
                res = client.post("/v1/messages", headers=PHONE, json=body | change)
                self.assertEqual(res.status_code, 409)
            for r in (phone[0], other):
                self.wait_turn(client, r.json())
            rows = client.get("/v1/messages", headers=PHONE).json()["messages"]
            self.assertEqual(len(rows), 4)
            for r in (phone[0], other):
                user, reply = [m for m in rows if m["turn_id"] == r.json()["turn_id"]]
                self.assertEqual(reply["role"], "assistant")
                self.assertEqual(reply["reply_to"], user["id"])

    def test_t03_replay_after_restart_excludes_partial_text(self):
        with self.client() as client:
            receipt = self.send(client, "下午去面试")
            final = self.wait_turn(client, receipt)
        with self.client() as client:
            replay = client.get("/v1/events?after=0&follow=false", headers={
                **TELEGRAM, "Last-Event-ID": str(receipt["event_id"])
            })
            self.assertEqual(replay.status_code, 200)
            self.assertTrue(replay.headers["content-type"].startswith("text/event-stream"))
            events = []
            for frame in replay.text.replace("\r\n", "\n").split("\n\n"):
                fields = dict(line.split(":", 1) for line in frame.splitlines() if ":" in line)
                if "event" in fields:
                    events.append((int(fields["id"]), fields["event"].strip(), json.loads(fields["data"])))
            self.assertEqual([e[1] for e in events], ["turn.started", "message.created", "turn.completed"])
            ids = [receipt["event_id"]] + [e[0] for e in events]
            self.assertEqual(ids, sorted(set(ids)))
            self.assertEqual(events[1][2]["id"], final["message_id"])
            self.assertEqual(events[-1][2]["turn_id"], receipt["turn_id"])

    def test_t03_expired_cursor_requires_resnapshot(self):
        with self.client(event_retention=2) as client:
            self.wait_turn(client, self.send(client, "测试过期"))
            url = "/v1/events?follow=false&after="
            self.assertEqual(client.get(url + "0", headers=PHONE).status_code, 410)
            snapshot = client.get("/v1/messages", headers=PHONE).json()
            self.assertEqual(len(snapshot["messages"]), 2)
            cursor = snapshot["cursor"]
            self.assertEqual(client.get(url + str(cursor), headers=PHONE).status_code, 200)
            self.assertEqual(client.get(url + str(cursor + 1), headers=PHONE).status_code, 422)

    def test_t04_cancel_disposes_partial_reply_and_worker_continues(self):
        started = Event()
        contexts = []

        async def model(messages):
            contexts.append([m["content"] for m in messages])
            if len(contexts) == 1:
                yield "残片"
                started.set()
                await asyncio.sleep(2)
            yield "终稿"

        with self.client(model=model) as client:
            receipt = self.send(client, "请取消")
            self.assertTrue(started.wait(3))
            url = "/v1/turns/" + receipt["turn_id"] + "/cancel"
            for _ in range(2):
                res = client.post(url, headers=TELEGRAM)
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(res.json()["state"], "cancelled")
            second = self.send(client, "重新开始", "2")
            self.wait_turn(client, second)
            late = client.post("/v1/turns/" + second["turn_id"] + "/cancel", headers=PHONE)
            self.assertEqual(late.json()["state"], "completed")
            self.assertEqual(contexts[-1], ["重新开始"])
            rows = client.get("/v1/messages", headers=PHONE).json()["messages"]
            self.assertEqual([r["content"] for r in rows], ["请取消", "重新开始", "终稿"])

    def test_t04_restart_interrupts_running_turn_and_resumes_queue(self):
        started = Event()

        async def slow(messages):
            yield "残片"
            started.set()
            await asyncio.sleep(3)

        with self.client(model=slow) as client:
            running = self.send(client, "重启前")
            self.assertTrue(started.wait(3))
            queued = self.send(client, "重启后", device=TELEGRAM)
            self.wait_turn(client, queued, "queued")

        resumed = []

        async def model(messages):
            resumed.append([m["content"] for m in messages])
            yield "恢复成功"

        with self.client(model=model) as client:
            self.wait_turn(client, running, "interrupted")
            self.wait_turn(client, queued)
            self.assertEqual(resumed, [["重启后"]])
            rows = client.get("/v1/messages", headers=PHONE).json()["messages"]
            self.assertEqual([r["content"] for r in rows], ["重启前", "重启后", "恢复成功"])

    def test_only_bound_devices_and_valid_user_messages(self):
        with self.client() as client:
            for headers in ({}, {"Authorization": "Bearer invalid"}):
                for url in ["/v1/messages", "/v1/turns/missing", "/v1/events?follow=false"]:
                    self.assertEqual(client.get(url, headers=headers).status_code, 401)
            for payload in ({"content": "没有 ID"}, {"client_message_id": "1", "content": "  "},
                            {"client_message_id": "1", "content": "test", "system": "override"}):
                res = client.post("/v1/messages", headers=PHONE, json=payload)
                self.assertEqual(res.status_code, 422)
            self.assertEqual(client.get("/v1/messages", headers=PHONE).json()["messages"], [])
