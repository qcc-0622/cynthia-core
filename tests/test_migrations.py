"""Forward-only upgrade from a 0.8.2-shaped database (user_version 17)."""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from cynthia.store import LATEST, Store
from gateway_lab.snapshot import copy_pair

FIXTURE = Path(__file__).parent / "fixtures" / "core-0.8.2.sql"


def restore(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(FIXTURE.read_text(encoding="utf-8"))
        assert db.execute("PRAGMA user_version").fetchone()[0] == 17


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.path = self.root / "core.db"
        restore(self.path)

    def test_upgrade_keeps_history_and_is_idempotent(self):
        with closing(sqlite3.connect(self.path)) as db:
            before = db.execute("SELECT id,content,version,deleted FROM messages ORDER BY seq").fetchall()
        store = Store(self.path)
        store.initialize(mode="integration")
        store.initialize(mode="integration")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], LATEST)
            self.assertEqual(db.execute("SELECT id,content,version,deleted FROM messages ORDER BY seq").fetchall(),
                             before)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        snapshot = store.snapshot()
        self.assertEqual([m["content"] for m in snapshot["messages"]],
                         ["第一条：今天下雨了，我没带伞。", "记得买把伞。", "你说得对", "嗯。"])
        self.assertEqual(snapshot["profile"]["assistant"]["name"], "Cynthia")
        receipt, created = store.submit("phone", "new", "升级后的消息")
        self.assertTrue(created)
        job = store.claim()
        self.assertTrue(store.complete(receipt["turn_id"], job["attempt_id"], "收到。"))

    def test_backup_tool_copies_upgraded_pair(self):
        from gateway_lab.ledger import Ledger
        Store(self.path).initialize(mode="integration")
        Ledger(self.root / "inference.db")
        copy_pair(self.root, self.root / "backup")
        copied = Store(self.root / "backup" / "core.db")
        copied.initialize(mode="integration")
        self.assertEqual(copied.snapshot(), Store(self.path).snapshot())

    def test_newer_database_is_refused(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(f"PRAGMA user_version={LATEST + 1}")
        with self.assertRaises(RuntimeError):
            Store(self.path).initialize(mode="integration")


if __name__ == "__main__":
    unittest.main()
