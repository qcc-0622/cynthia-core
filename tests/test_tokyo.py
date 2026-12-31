"""Local-only checks for the systemd profile and independent cold copies."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx

from gateway_lab.archive import backup, restore
from gateway_lab.launch import Settings, brain_client
from gateway_lab.systemd_entry import preflight


class LocalTransport(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        sample = Path(__file__).parents[1]/"deploy/systemd/config.example.json"
        self.settings = json.loads(sample.read_text())
        self.settings.update(phone_token="local-fixture-only-phone-token", brain_token="test-brain")
        self.cfg = Settings(**self.settings)

    def test_exact_origin_requires_both_fields(self):
        url = "http://127.0.0.1:18081"
        for other in ("http://localhost:18081", "http://127.0.0.2:18081", "http://[::1]:18081",
                      "http://127.0.0.1:18080", "http://127.0.0.1:18081@other.invalid",
                      url+"/mcp", url+"/../", url+"?k=1", url+"#x", url+" ", "http://127.1:18081",
                      "https://brain.invalid"):
            with self.subTest(other=other), self.assertRaises(ValueError):
                Settings(**(self.settings | {"brain_url":other}))
        for port in (0, 65536, True, "18081", None):
            with self.subTest(port=port), self.assertRaises(ValueError):
                Settings(**(self.settings | {"brain_loopback_port":port}))
        self.assertEqual(self.cfg.brain_url, url)

    async def test_no_redirect_or_ambient_proxy(self):
        requests = []
        def handler(req):
            requests.append(req)
            return httpx.Response(307, headers={"location":"https://other.invalid/steal"})
        async with brain_client(self.cfg, httpx.MockTransport(handler)) as client:
            self.assertFalse(client.trust_env)
            self.assertEqual((await client.post("/mcp")).status_code, 307)
        self.assertEqual(len(requests), 1)
        self.assertEqual(str(requests[0].url), "http://127.0.0.1:18081/mcp")
        self.assertEqual(requests[0].headers["X-Brain-Token"], "test-brain")

    def test_systemd_rejects_shared_state_and_credentials(self):
        work = Path(self.enterContext(TemporaryDirectory())).resolve()
        root, state = work/"host", work/"state"
        (root/"gateway").mkdir(parents=True)
        (root/"gateway/main.py").touch()
        (root/"data").mkdir()
        state.mkdir()
        cfg = Settings(**(self.settings | {"directory":str(state)}))
        env = dict(GATEWAY_API_KEY="gateway", ADMIN_PASSWORD="test", ADMIN_SECRET_KEY="admin")
        self.assertEqual(preflight(cfg,root,state,env), 18765)
        for update in [dict(GATEWAY_API_KEY=""), dict(ADMIN_PASSWORD="admin"),
                       dict(LUNE_PORT="18081"), dict(DB_PATH="production.db"),
                       dict(LUNE_PORT="90000"), dict(ADMIN_SECRET_KEY=self.settings["phone_token"])]:
            with self.assertRaises(ValueError):
                preflight(cfg, root, state, env | update)
        with self.assertRaises(ValueError):
            preflight(cfg, root, root/"data", env)
        trial = env | {"LUNE_COMPANION_ONLY":"1"}
        self.assertEqual(preflight(cfg, root, state, trial), 18765)
        with self.assertRaises(ValueError):
            preflight(cfg, root, state, env | {"LUNE_COMPANION_ONLY":"true"})
        with self.assertRaises(ValueError):
            preflight(cfg.model_copy(update={"ccr_delivery":True}), root, state, trial)
        (root/"data/gateway.db").symlink_to(work/"other.sqlite")
        with self.assertRaises(ValueError):
            preflight(cfg, root, state, trial)
        (root/".env").touch()
        with self.assertRaises(ValueError):
            preflight(cfg,root,state,env)


class ColdArchive(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.source = self.base/"source"
        self.source.mkdir()
        (self.source/"empty").mkdir()
        (self.source/"settings.json").write_text('{"fixture":true}')
        self.files = {"gateway":self.source}
        self.dest = self.base/"backup"
        self.out = self.base/"restore"

    def test_directory_mount_file_mount_and_uncheckpointed_wal(self):
        self.files["portrait"] = self.base/"portrait.md"
        self.files["portrait"].write_text("合成文本")
        with closing(sqlite3.connect(self.source/"gateway.db")) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE entries(name)")
            db.execute("INSERT INTO entries VALUES ('fixture')")
            db.commit()
            self.assertTrue((self.source/"gateway.db-wal").stat().st_size)
            with self.assertRaises(ValueError):
                backup({"db":self.source/"gateway.db"}, self.dest)
            self.assertEqual(backup(self.files,self.dest), 1)
        self.assertEqual(restore(self.dest,self.out), 1)
        self.assertTrue((self.out/"gateway/empty").is_dir())
        self.assertEqual((self.out/"portrait").read_text(), "合成文本")
        self.assertEqual(self.out.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.out/"gateway/settings.json").stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(self.out/"gateway/gateway.db")) as db:
            self.assertEqual(db.execute("SELECT * FROM entries").fetchall(), [("fixture",)])
        with self.assertRaises(FileExistsError):
            restore(self.dest, self.source)

    def test_reject_damage_and_unlisted_files(self):
        backup(self.files, self.dest)
        for name in ("extra", "settings.json"):
            (self.dest/"data/gateway"/name).write_text("modified")
            with self.assertRaises(ValueError):
                restore(self.dest,self.out)
            self.assertFalse(self.out.exists())
            if name == "extra":
                (self.dest/"data/gateway/extra").unlink()

    def test_no_overwrite_links_special_entries_or_recursive_copy(self):
        with self.assertRaises(FileExistsError):
            backup(self.files, self.source)
        with self.assertRaises(ValueError):
            backup(self.files, self.source/"new")
        with self.assertRaises(ValueError):
            backup({"../escape":self.source}, self.dest)
        (self.source/"alias").symlink_to(self.source/"settings.json")
        with self.assertRaises(ValueError):
            backup(self.files,self.dest)
        self.assertFalse(self.dest.exists())

    def test_source_change_aborts_publish(self):
        from gateway_lab import archive
        copy = archive._copy
        def changing(*args):
            copy(*args)
            (self.source/"later").write_text("changed")
        with patch.object(archive, "_copy", changing), self.assertRaises(ValueError):
            backup(self.files, self.dest)
        self.assertFalse(self.dest.exists())

    def test_truncated_database_not_published(self):
        (self.source/"truncated.db").write_bytes(b"")
        with self.assertRaises(ValueError):
            backup(self.files, self.dest)
        self.assertFalse(self.dest.exists())

    def test_invalid_database_not_published(self):
        (self.source/"bad").write_bytes(b"SQLite format 3\0" + bytes(4096))
        with self.assertRaises(sqlite3.DatabaseError):
            backup(self.files,self.dest)
        self.assertFalse(self.dest.exists())
