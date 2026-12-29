import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from cynthia.store import Conflict, CursorExpired, InvalidCursor, NotFound, Store


class StoreTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "core.sqlite"
        self.store = Store(self.path)
        self.store.initialize()

    def test_idempotency_across_threads_and_bindings(self):
        gate = Barrier(5)

        def submit(binding):
            gate.wait(timeout=5)
            return self.store.submit(binding, "local-1", "你好")

        with ThreadPoolExecutor(max_workers=5) as pool:
            *first, second = pool.map(submit, ["phone"] * 4 + ["telegram"])
        self.assertEqual(sum(new for _, new in first), 1)
        self.assertTrue(second[1])
        self.assertTrue(all(receipt == first[0][0] for receipt, _ in first))
        self.assertNotEqual(first[0][0]["turn_id"], second[0]["turn_id"])
        with self.assertRaises(Conflict):
            self.store.submit("phone", "local-1", "hi")
        with self.assertRaises(Conflict):
            self.store.submit("phone", "local-1", "你好", second[0]["message_id"])
        with self.assertRaises(NotFound):
            self.store.submit("phone", "local-2", "你好", "missing")
        self.assertEqual(self.store.snapshot()["revision"], 2)
        self.assertEqual(len(self.store.events(0)), 2)

    def test_context_is_in_turn_order_even_if_next_input_arrives_early(self):
        for i in range(3):
            self.store.submit("phone", str(i), f"U{i}")

        for i in range(3):
            turn = self.store.claim()
            expected = []
            for j in range(i):
                expected.extend([{"role": "user", "content": f"U{j}"},
                                 {"role": "assistant", "content": f"A{j}"}])
            expected.append({"role": "user", "content": f"U{i}"})
            self.assertEqual(turn["messages"], expected)
            self.assertIsNone(self.store.claim())
            self.assertTrue(self.store.complete(turn["id"], turn["attempt_id"], f"A{i}"))

        latest = self.store.snapshot(limit=3)
        older = self.store.snapshot(latest["messages"][0]["seq"], limit=3)
        self.assertTrue(latest["has_more"])
        self.assertFalse(older["has_more"])
        self.assertEqual([m["reply_to"] for m in latest["messages"]],
                         [m["id"] for m in older["messages"]])
        self.assertEqual(latest["revision"], 6)
        self.assertEqual(latest["cursor"], 12)
        self.assertIsNone(self.store.claim())

    def test_cursor_boundary_and_original_receipt_outlive_event_retention(self):
        db = Store(self.path, event_retention=2)
        receipt, _ = db.submit("a", "1", "hello")
        run = db.claim()
        self.assertTrue(db.complete(run["id"], run["attempt_id"], "world"))
        self.assertEqual(db.submit("a", "1", "hello"), (receipt, False))
        with self.assertRaises(CursorExpired):
            db.events(1)
        for bad_cursor in (-1, 5):
            with self.assertRaises(InvalidCursor):
                db.events(bad_cursor)
        events = db.events(2)
        self.assertEqual([e["event"] for e in events], ["message.created", "turn.completed"])
        self.assertEqual(events[0]["data"], db.snapshot()["messages"][-1])
        self.assertEqual(events[1]["data"]["message_id"], events[0]["data"]["id"])
        self.assertEqual(db.events(4), [])

    def test_crash_recovery_and_backup(self):
        db = self.store
        db.submit("a", "1", "interrupted")
        old = db.claim()
        db.submit("b", "2", "survives")
        reopened = Store(self.path)
        reopened.initialize()
        reopened.initialize()
        self.assertEqual(reopened.turn(old["id"])["state"], "interrupted")
        self.assertFalse(db.complete(old["id"], old["attempt_id"], "stale"))
        self.assertEqual([e["event"] for e in reopened.events(3)], ["turn.interrupted"])
        turn = reopened.claim()
        self.assertEqual(turn["messages"], [{"role": "user", "content": "survives"}])
        self.assertFalse(reopened.fail(turn["id"], old["attempt_id"]))
        self.assertTrue(reopened.complete(turn["id"], turn["attempt_id"], "done"))

        backup = self.path.with_name("backup.sqlite")
        with closing(sqlite3.connect(self.path)) as source, closing(sqlite3.connect(backup)) as target:
            self.assertEqual(source.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            source.backup(target)
        restored = Store(backup)
        restored.initialize()
        self.assertEqual(restored.snapshot(), reopened.snapshot())
        self.assertEqual(restored.events(0), reopened.events(0))

    def test_cancel_and_complete_have_one_winner(self):
        self.store.submit("a", "1", "hello")
        turn = self.store.claim()
        tid, attempt = turn["id"], turn["attempt_id"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            cancellation = pool.submit(self.store.cancel, tid)
            completion = pool.submit(self.store.complete, tid, attempt, "answer")
        winner = "completed" if completion.result() else "cancelled"
        self.assertEqual(cancellation.result()["state"], winner)
        self.assertEqual(self.store.cancel(tid), cancellation.result())
        self.assertFalse(self.store.complete(tid, attempt, "duplicate"))
        self.assertFalse(self.store.fail(tid, attempt))
        self.assertEqual(len(self.store.snapshot()["messages"]), 1 + int(winner == "completed"))
        self.assertEqual([e["event"] for e in self.store.events(2) if e["event"].startswith("turn.")],
                         [f"turn.{winner}"])

    def test_failed_and_cancelled_turns_excluded_from_future_context(self):
        cancelled, _ = self.store.submit("a", "1", "cancel")
        self.store.cancel(cancelled["turn_id"])
        self.store.submit("a", "2", "fail")
        run = self.store.claim()
        self.assertTrue(self.store.fail(run["id"], run["attempt_id"]))
        self.assertEqual(self.store.turn(run["id"])["state"], "failed")
        self.store.submit("a", "3", "new")
        self.assertEqual(self.store.claim()["messages"], [{"role": "user", "content": "new"}])
