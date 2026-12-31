"""Gateway business-day filtering and per-attempt billing on synthetic receipts."""

import json
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from cynthia.store import LATEST, Store
from gateway_lab.report import TZ, companion_rows


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "report.db")
        self.db.initialize(mode="integration")
        self.start = datetime(2026, 6, 14, 5, tzinfo=TZ)
        self.turn = self.db.submit("phone", "1", "模拟问题")[0]["turn_id"]

    def reserve(self, key, at, purpose="chat"):
        with self.db._transaction(write=True) as db:
            db.execute("""INSERT INTO usage(attempt_id,turn_id,model_ref,recall_state,created_at,purpose)
                          VALUES (?,?,'mock','empty',?,?)""", (key, self.turn, at, purpose))

    @staticmethod
    def bill(key, **kw):
        return dict(attempt_id=key, model="test", stop="end_turn", upstream="lab",
                    billing="settled", unit="CNY", input=30, output=5, cache_read=60,
                    cache_write=10, amount_micros=1500) | kw

    def test_start_inclusive_pending_reconciliation_and_delete(self):
        self.reserve("old", "2026-06-13T20:59:59.999Z")
        self.db.settle_usage(self.bill("old"))
        self.reserve("ok", "2026-06-13T21:00:00.000Z")
        self.db.settle_usage(self.bill("ok"))
        self.reserve("unsettled", "2026-06-14T18:34:23.000Z")
        rows, pending, totals = companion_rows(self.db, self.start)
        self.assertEqual(pending, {"chat": 1, "summary": 0, "mood": 0, "outreach": 0, "draft": 0, "asr": 0})
        self.assertEqual(totals["chat"], {"CNY": 1500, "credits": 0})
        self.assertEqual(rows["chat"][0]["dh"], "2026-06-14T05")
        self.assertEqual(rows["chat"][0]["input_tokens"], 30)
        bill = self.bill("unsettled", unit="credits", amount_micros=120000)
        self.assertTrue(self.db.settle_usage(bill))
        self.assertFalse(self.db.settle_usage(bill))
        self.db.cancel(self.turn)
        self.db.delete_turn(self.turn, 1)
        rows, pending, totals = companion_rows(self.db, self.start)
        self.assertEqual(pending["chat"], 0)
        self.assertEqual(totals["chat"], {"CNY": 1500, "credits": 120000})
        self.assertEqual({r["dh"] for r in rows["chat"]}, {"2026-06-14T05", "2026-06-15T02"})
        self.assertNotIn(self.turn, json.dumps(rows))

    def test_summary_failover_charged_once_outside_chat(self):
        self.reserve("summary", "2026-06-13T21:00:00.000Z", purpose="summary")
        self.reserve("unknown", "2026-06-13T22:00:00.000Z", purpose="summary")
        parts = [self.bill("a", stop="failed", upstream="alternate"), self.bill("b")]
        self.db.settle_usage(self.bill("summary", input=60, output=10, cache_read=120,
                                        cache_write=20, amount_micros=3000, charges=parts))
        rows, pending, totals = companion_rows(self.db, self.start)
        self.assertEqual([r["messages"] for r in rows["summary"]], [1, 1])
        self.assertEqual({r["upstream"][0] for r in rows["summary"]}, {"alternate", "lab"})
        self.assertEqual(totals["summary"]["CNY"], 3000)
        self.assertEqual(rows["chat"], [])
        self.assertEqual(pending, {"chat": 0, "summary": 1, "mood": 0, "outreach": 0, "draft": 0, "asr": 0})

    def test_v10_original_check_constraint_and_both_purposes_survive_upgrade(self):
        # Run the original migrations only, stopping immediately before v11.
        with TemporaryDirectory() as root:
            old = Store(Path(root) / "old.db")
            with (patch("cynthia.delivery.SCHEMA", ""),
                  patch("cynthia.controls.SCHEMA", ""),
                  patch("cynthia.media.SCHEMA", ""),
                  patch("cynthia.affect.SCHEMA", "CREATE TABLE mood_jobs(state TEXT);"),
                  patch("cynthia.initiative.SCHEMA", "CREATE TABLE followups(state TEXT,reason TEXT);"
                                                     "CREATE TABLE contact_drafts(body TEXT);"),
                  patch("cynthia.outreach.SCHEMA", "CREATE TABLE contact_reviews(action TEXT,reason TEXT);")):
                old.initialize(mode="integration")
            tid = old.submit("phone", "old", "before upgrade")[0]["turn_id"]
            with old._transaction(write=True) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
                db.execute("DROP TABLE contact_drafts")
                db.execute("DROP TABLE followups")
                db.execute("DROP TABLE contact_reviews")
                db.execute("DROP TABLE mood_jobs")
                for purpose in ("chat", "summary"):
                    db.execute("""INSERT INTO usage(attempt_id,turn_id,model_ref,recall_state,purpose)
                                  VALUES (?,?,'old','empty',?)""", (purpose, tid, purpose))
            old.settle_usage(self.bill("summary"))
            before = old.usage()
            old.initialize(mode="integration")
            self.assertEqual(old.usage(), before)
            self.assertEqual(old.pending_usage(), ["chat"])
            with old._transaction(write=True) as db:
                db.execute("""INSERT INTO usage(attempt_id,turn_id,model_ref,recall_state,purpose)
                              VALUES ('mood',?,'new','empty','mood')""", (tid,))
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_v9_to_v17_preserves_bill_and_index(self):
        self.reserve("old", "2026-06-13T22:30:00.000Z")
        self.db.settle_usage(self.bill("old"))
        with self.db._transaction(write=True) as db:
            db.execute("DROP TABLE followups")
            db.execute("DROP TABLE contact_drafts")
            db.execute("DROP TABLE contact_reviews")
            db.execute("DROP TABLE mood_jobs")
            db.execute("DROP INDEX usage_created_at")
            db.execute("PRAGMA user_version=9")
        self.db.initialize(mode="integration")
        self.db.initialize(mode="integration")
        with self.db._transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], LATEST)
            self.assertIn("usage_created_at", [r["name"] for r in db.execute("PRAGMA index_list(usage)")])
        self.assertEqual(companion_rows(self.db, self.start)[2]["chat"]["CNY"], 1500)
