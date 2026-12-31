import fcntl
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from cynthia.store import LATEST, Store
from gateway_lab.launch import Settings
from gateway_lab.ledger import Ledger
from gateway_lab.snapshot import copy_pair


class Deployment(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.original = self.root/"original"
        self.store = Store(self.original/"core.db")
        self.store.initialize(mode="integration")
        Ledger(self.original/"inference.db")

    def test_backup_stage_and_refusal_to_overwrite(self):
        tid = self.store.submit("fixture","1","测试问题")[0]["turn_id"]
        job = self.store.claim()
        self.store.complete(tid,job["attempt_id"],"已有回复")
        with self.store._transaction(write=True) as db:
            db.execute("INSERT INTO deliveries(channel,route,turn_id,kind,state,due,created) "
                       "VALUES ('telegram','test',?,'reply','queued',1,1)", (tid,))
        backup,stage = self.root/"backup",self.root/"new"
        copy_pair(self.original,backup)
        copy_pair(backup,stage,stage=True)
        self.assertEqual(Store(stage/"core.db").snapshot(),self.store.snapshot())
        for root,expected in [(self.original,"queued"),(backup,"queued"),(stage,"skipped")]:
            with closing(sqlite3.connect(root/"core.db")) as db:
                self.assertEqual(db.execute("SELECT state FROM deliveries").fetchone()[0],expected)
        with self.assertRaises(FileExistsError):
            copy_pair(backup,self.original,stage=True)
        self.assertEqual((stage/"core.db").stat().st_mode & 0o777,0o600)

    def test_active_worker_and_unfinished_requests(self):
        with (self.original/"core.db.lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                copy_pair(self.original,self.root/"copy")
        self.store.submit("fixture","queued","尚未回答")
        with self.assertRaises(ValueError):
            copy_pair(self.original,self.root/"new",stage=True)
        self.assertFalse((self.root/"new").exists())
        self.store.claim()
        with self.assertRaises(ValueError):
            copy_pair(self.original,self.root/"new",stage=True)

    def test_v16_existing_queue_upgrades_once(self):
        with self.store._transaction(write=True) as db:
            db.execute("DROP TABLE channel_inputs")
            db.execute("PRAGMA user_version=16")
            db.execute("INSERT INTO deliveries(channel,route,kind,state,due,created) "
                       "VALUES ('telegram','account','initiative','sent',1,1)")
        for _ in range(2):
            self.store.initialize(mode="integration")
        with self.store._transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],LATEST)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0],1)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_config_secrets_and_transport(self):
        sample = json.loads((Path(__file__).parents[1]/"deploy/config.example.json").read_text())
        with self.assertRaises(ValueError):
            Settings.model_validate_json(json.dumps(sample))
        sample.update(phone_token="test-only-phone-device-token",brain_token="test-only-brain-secret")
        cfg=Settings.model_validate_json(json.dumps(sample))
        self.assertNotIn(sample["phone_token"],repr(cfg))
        self.assertNotIn(sample["brain_token"],repr(cfg))
        for update in [{"brain_url":"http://example.invalid"}, {"brain_token":sample["phone_token"]},
                       {"chat":"fallback"}, {"unknown_field":1}]:
            with self.assertRaises(ValueError):
                Settings.model_validate_json(json.dumps(sample|update))
