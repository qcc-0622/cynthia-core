"""Synthetic v1 databases, usage receipts and delayed memory exports."""

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from cynthia.store import _LEDGER_SCHEMA, _SCHEMA, Conflict, NotFound, Store


V1_DATA = """
INSERT INTO turns(id,state,attempt_id) VALUES ('one','completed','a1'),('two','queued',NULL);
INSERT INTO events(kind,turn_id) VALUES
    ('message.created','one'),('turn.started','one'),('message.created','one'),
    ('turn.completed','one'),('message.created','two');
INSERT INTO messages(id,turn_id,role,content,source,external_id,reply_to,event_id) VALUES
    ('u1','one','user','question 1','phone','1',NULL,1),
    ('a1','one','assistant','old answer','core',NULL,'u1',3),
    ('u2','two','user','queued','phone','2',NULL,5);
"""


class LedgerTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "core.db"
        self.db = Store(self.path)

    def start(self, key="1"):
        self.db.submit("phone", key, "question " + key)
        job = self.db.claim()
        return job["id"], job["attempt_id"]

    def test_migration_preserves_v1_history_and_does_not_export_old_turns(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript(_SCHEMA + V1_DATA)
            rows = conn.execute(
                """SELECT id,seq,turn_id,role,content,source,reply_to,created_at,1 AS version
                   FROM messages ORDER BY seq"""
            )
            columns = [column[0] for column in rows.description]
            before = dict(messages=[dict(zip(columns, row)) for row in rows],
                          revision=3, cursor=5, has_more=False)
        self.db.initialize()
        self.db.initialize()
        snapshot = self.db.snapshot()
        snapshot.pop("profile"), snapshot.pop("open_ask")
        self.assertEqual(snapshot, before)
        self.assertEqual(self.db.exports(), [])
        self.assertEqual(self.db.usage(), [])
        self.assertEqual(self.db.claim()["messages"][-1]["content"], "queued")

    def test_v2_pending_export_and_replay_survive_upgrade(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript(_SCHEMA + V1_DATA + _LEDGER_SCHEMA + """
                INSERT INTO deployment VALUES (1,'integration');
                INSERT INTO memory_exports(id,turn_id,due_at) VALUES ('original','one',0);
                COMMIT;
            """)
        self.db.initialize(mode="integration")
        self.assertEqual(self.db.activity("one")["memory"]["version"], 1)
        self.assertEqual(self.db.events(0)[2]["data"]["content"], "old answer")
        self.assertEqual(self.db.events(0)[3]["data"]["attempt_id"], "a1")
        self.assertEqual(self.db.claim_export()["id"], "original")
        self.assertIsNone(self.db.claim_export())

    def test_migration_error_rolls_back_ddl(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript(_SCHEMA)
            conn.execute("CREATE TABLE memory_exports(dummy)")
        with self.assertRaises(sqlite3.OperationalError):
            self.db.initialize()
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
            self.assertIsNone(conn.execute("SELECT name FROM sqlite_master WHERE name='usage'").fetchone())

    def test_mode_guard_precedes_migration_and_recovery(self):
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript(_SCHEMA + V1_DATA)
            conn.execute("UPDATE turns SET state='running',attempt_id='a2' WHERE id='two'")
            conn.commit()
        turn = "two"
        with self.assertRaises(RuntimeError):
            self.db.initialize(mode="integration")
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT state FROM turns WHERE id='two'").fetchone()[0],
                             "running")
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
        self.db.initialize(mode="mock")
        self.assertEqual(self.db.turn(turn)["state"], "interrupted")
        with self.assertRaises(RuntimeError):
            self.db.initialize(mode="integration")

    def test_activity_is_scoped_to_one_turn_and_mode_guard_protects_exports(self):
        self.db.initialize(mode="integration")
        with self.assertRaises(NotFound):
            self.db.activity("unknown")
        for state in ("ok", "empty", "unavailable"):
            tid, aid = self.start(state)
            self.assertEqual(self.db.activity(tid), {"usage": [], "tools": [], "memory": None})
            self.db.begin_usage(tid, aid, "model", recall_state=state)
            self.db.complete(tid, aid, "answer", export_delay=0)
            details = self.db.activity(tid)
            self.assertEqual(details["usage"], [self.db.usage()[-1]])
            self.assertEqual(details["usage"][0]["recall_state"], state)
            self.assertEqual(details["memory"], self.db.exports()[-1])
            self.assertNotIn("answer", str(details))
        claimed = self.db.claim_export()
        with self.assertRaises(RuntimeError):
            self.db.initialize(mode="mock")
        self.assertTrue(self.db.finish_export(claimed["id"], "delivered"))
        self.db.initialize(mode="integration")

    def test_receipt_reconciliation_after_cancellation_and_restart(self):
        self.db.initialize()
        tid, attempt = self.start()
        self.assertFalse(self.db.begin_usage(tid, "stale", "model"))
        self.assertTrue(self.db.begin_usage(tid, attempt, "model"))
        self.assertFalse(self.db.begin_usage(tid, attempt, "model"))
        self.db.cancel(tid)
        self.assertFalse(self.db.complete(tid, attempt, "late", export_delay=0))
        self.assertFalse(self.db.begin_usage(tid, attempt, "model"))
        other, pending = self.start("2")
        self.assertTrue(self.db.begin_usage(other, pending, "model"))
        db = Store(self.path)
        db.initialize()
        self.assertEqual(db.pending_usage(), [attempt, pending])
        self.assertEqual(db.turn(other)["state"], "interrupted")
        receipt = dict(attempt_id=attempt, billing="settled", model="model", stop="end_turn",
                       input=9, output=6, cache_read=0, cache_write=2, amount_micros=120, unit="CNY")
        with self.assertRaises(NotFound):
            db.settle_usage(dict(receipt, attempt_id="missing"))
        for bad in (-1, 1.5, 2**63, True, None):
            with self.assertRaises(ValueError):
                db.settle_usage(dict(receipt, amount_micros=bad))
        self.assertTrue(db.settle_usage(receipt))
        self.assertFalse(db.settle_usage(receipt))
        with self.assertRaises(Conflict):
            db.settle_usage(dict(receipt, unit="credits"))
        self.assertEqual(db.pending_usage(), [pending])
        paid, unresolved = db.usage()
        self.assertEqual(paid["turn_id"], tid)
        self.assertEqual(paid["state"], "settled")
        self.assertEqual({k: paid[k] for k in receipt}, receipt)
        self.assertEqual(unresolved["state"], "pending")
        self.assertEqual(db.exports(), [])

    def test_export_intent_and_reply_are_one_transaction(self):
        self.db.initialize()
        tid, attempt = self.start()
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript("""
                CREATE TRIGGER block BEFORE INSERT ON memory_exports
                BEGIN SELECT RAISE(ABORT, 'write failed'); END;
            """)
        before = self.db.snapshot()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.complete(tid, attempt, "answer", export_delay=0)
        self.assertEqual(self.db.snapshot(), before)
        self.assertEqual(self.db.turn(tid)["state"], "running")
        self.assertEqual(self.db.exports(), [])

    def test_delay_withdrawal_and_crash_after_claim(self):
        self.db.initialize()
        with patch("cynthia.store.time.time", return_value=100):
            first = self.start()
            self.db.complete(*first, "private old answer", export_delay=30)
            second = self.start("2")
            self.assertTrue(self.db.complete(*second, "answer", export_delay=60))
            self.assertFalse(self.db.complete(*second, "dup", export_delay=60))
            self.assertIsNone(self.db.claim_export())
            self.assertEqual(self.db.next_export_due(), 130)
            self.assertTrue(self.db.skip_export(first[0]))
            self.assertEqual(self.db.next_export_due(), 160)
            self.assertFalse(self.db.skip_export(first[0]))
        with patch("cynthia.store.time.time", return_value=160):
            with ThreadPoolExecutor(max_workers=2) as pool:
                claims = list(pool.map(lambda _: self.db.claim_export(), range(2)))
        self.assertEqual(claims.count(None), 1)
        self.assertIsNone(self.db.next_export_due())
        claim = next(c for c in claims if c)
        self.assertEqual(claim["session_text"], "【用户】question 2\n\n【助手】answer")
        self.assertEqual(claim["turn_id"], second[0])
        self.assertFalse(self.db.skip_export(second[0]))
        self.db.initialize()
        self.assertFalse(self.db.finish_export(claim["id"], "delivered"))
        self.assertIsNone(self.db.claim_export())
        rows = self.db.exports()
        self.assertEqual([r["state"] for r in rows], ["skipped", "unknown"])
        self.assertNotIn("answer", str(rows))
        self.assertNotIn("question", str(rows))

    def test_terminal_export_states_cannot_be_requeued(self):
        self.db.initialize()
        states = ["delivered", "unknown", "skipped", "failed"]
        for state in states:
            self.db.complete(*self.start(state), "answer", export_delay=0)
            row = self.db.claim_export()
            with self.assertRaises(ValueError):
                self.db.finish_export(row["id"], "pending")
            self.assertTrue(self.db.finish_export(row["id"], state))
            self.assertFalse(self.db.finish_export(row["id"], state))
            self.assertIsNone(self.db.claim_export())
        self.assertEqual([r["state"] for r in self.db.exports()], states)
