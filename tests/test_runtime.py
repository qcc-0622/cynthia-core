"""Race regressions for the single active generation and SQLite writer."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Timer
from unittest.mock import patch

from cynthia.api import create_app, stream
from cynthia.store import Store


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "core.db"
        self.store = Store(self.path)
        self.store.initialize()
        self.bindings = {"test-device": "phone"}

    async def test_model_self_cancellation_does_not_stall_the_queue(self):
        async def model(messages):
            if messages[-1]["content"] == "first":
                raise asyncio.CancelledError()
            yield "ok"

        first, _ = self.store.submit("phone", "1", "first")
        second, _ = self.store.submit("phone", "2", "second")
        app = create_app(self.path, self.bindings, model=model)
        async with app.router.lifespan_context(app):
            async with asyncio.timeout(3):
                while self.store.turn(second["turn_id"])["state"] != "completed":
                    await asyncio.sleep(0.01)
            self.assertEqual(self.store.turn(first["turn_id"])["state"], "failed")
            self.assertEqual(self.store.snapshot()["messages"][-1]["content"], "ok")

    async def test_late_claim_drains_before_restart(self):
        entered, release = Event(), Event()
        original = Store.claim
        receipt, _ = self.store.submit("phone", "1", "first")

        def slow_claim(store):
            entered.set()
            if not release.wait(3):
                raise TimeoutError
            return original(store)

        app = create_app(self.path, self.bindings)
        with patch.object(Store, "claim", slow_claim):
            async with app.router.lifespan_context(app):
                self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                second = create_app(self.path, self.bindings)
                with self.assertRaisesRegex(RuntimeError, "already has"):
                    async with second.router.lifespan_context(second):
                        pass
                # The transaction can still commit after the worker task is cancelled.
                Timer(0.05, release.set).start()
        async with app.router.lifespan_context(app):
            self.assertEqual(self.store.turn(receipt["turn_id"])["state"], "interrupted")

    async def test_old_preview_cannot_overtake_started_or_follow_completion(self):
        class RuntimeWithStalePreview:
            active = ("turn", None)
            preview = ["old text"]
            attempt = "old"
            changed = asyncio.Event()

        runtime = RuntimeWithStalePreview()
        runtime.store = self.store
        # No active turn in SQLite, e.g. query just before claim or after COMMIT.
        signal = asyncio.Event()
        signal.set()
        feed = stream(runtime, 0, ([], None), signal, True)
        next_frame = asyncio.create_task(anext(feed))
        try:
            self.store.submit("phone", "1", "first")
            frame = await asyncio.wait_for(next_frame, 2)
            self.assertIn("event: message.created", frame)
            self.assertNotIn("text.delta", frame)
        finally:
            await feed.aclose()
