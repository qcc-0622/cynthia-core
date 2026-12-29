"""Bounded history, cached-prefix inputs and deletion over a synthetic long chat."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cynthia import context
from cynthia.store import Store


class ContextTests(unittest.TestCase):
    def test_ten_thousand_complete_pairs_only_latest_window_is_sent(self):
        with TemporaryDirectory() as root:
            db = Store(Path(root) / "lab.db")
            db.initialize()
            with db._transaction(write=True) as conn:
                conn.executemany(
                    "INSERT INTO turns(id,state) VALUES (?,'completed')",
                    ((str(i),) for i in range(10000)),
                )
                conn.executemany(
                    """INSERT INTO messages(id,turn_id,role,content,source,event_id)
                       VALUES (?,?,?,?,?,?)""",
                    ((f"{role}{i}", str(i), role, f"{role}-{i}", "test", -2*i-j)
                     for i in range(10000) for j, role in enumerate(("user", "assistant"), 1)),
                )
            db.submit("a", "1", "current")
            job = db.claim()
            self.assertEqual(len(job["messages"]), 25)
            self.assertEqual(job["messages"][0]["content"], "user-9988")
            self.assertEqual(job["messages"][-1]["content"], "current")
            summary = job["summary"]
            self.assertEqual(summary["through_seq"], 19976)
            self.assertIn("user-9980", summary["text"])
            self.assertNotIn("user-9979", summary["text"])
            self.assertNotIn("user-9988", summary["text"])
            self.assertEqual(len(summary["text"].splitlines()), 16)
            self.assertEqual(db.snapshot()["revision"], 20001)

    def test_oversize_pair_keeps_latest_prompt_whole_and_out_of_excerpts(self):
        with TemporaryDirectory() as root:
            db = Store(Path(root) / "lab.db")
            db.initialize()
            db.submit("a", "1", "first")
            first = db.claim()
            db.complete(first["id"], first["attempt_id"], "x" * context.RECENT_CHARS)
            latest = "测" * 16384
            db.submit("a", "2", latest)
            job = db.claim()
            self.assertEqual(job["messages"], [{"role": "user", "content": latest}])
            self.assertIn("first", job["summary"]["text"])
            self.assertLess(len(job["summary"]["text"]), 128)
            self.assertEqual(len(db.snapshot()["messages"][1]["content"]), context.RECENT_CHARS)
