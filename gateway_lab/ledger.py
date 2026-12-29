"""One durable reservation per attempt and per tool grant, independent of chat storage."""

import hashlib
import json
import sqlite3
import time
from contextlib import closing, contextmanager

from fastapi import HTTPException

from cynthia.tools import MAX_CALLS, NOTE, ToolRequest, continuation


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def prefix(payload):
    """Everything up to, but excluding, the last user block. Only the attempt ID can change."""
    return digest({**payload, "attempt_id": "", "messages": payload["messages"][:-1]})


class Ledger:
    def __init__(self, path):
        self.path = path
        with self.write() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS inferences (
                    id TEXT PRIMARY KEY, run TEXT NOT NULL, step INTEGER NOT NULL,
                    fingerprint TEXT NOT NULL, receipt TEXT, grant_hash TEXT,
                    expires REAL, next_prefix TEXT,
                    UNIQUE(run,step)
                );
                CREATE TABLE IF NOT EXISTS mcp_scopes (
                    parent TEXT PRIMARY KEY REFERENCES inferences(id), epochs TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dispatches (
                    id TEXT PRIMARY KEY, parent TEXT NOT NULL REFERENCES inferences(id),
                    upstream TEXT NOT NULL, model TEXT NOT NULL, receipt TEXT,
                    UNIQUE(parent,upstream,model)
                );
                CREATE TABLE IF NOT EXISTS approvals (
                    id TEXT PRIMARY KEY, parent TEXT UNIQUE NOT NULL REFERENCES inferences(id),
                    fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sandbox_notes (
                    action_key TEXT PRIMARY KEY REFERENCES actions(id), text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS actions (
                    id TEXT PRIMARY KEY, parent TEXT NOT NULL UNIQUE REFERENCES inferences(id),
                    fingerprint TEXT NOT NULL, receipt TEXT, result_hash TEXT,
                    call_hash TEXT UNIQUE NOT NULL, operation_hash TEXT UNIQUE NOT NULL
                );
            """)

    @contextmanager
    def write(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    def lookup(self, key, *, action=False):
        with closing(sqlite3.connect(self.path)) as db:
            table = "actions" if action else "inferences"
            row = db.execute(f"SELECT receipt FROM {table} WHERE id=?", (key,)).fetchone()
            if row is None:
                raise HTTPException(404)
            return json.loads(row[0]) if row[0] else None

    @staticmethod
    def replay(db, table, key, fingerprint):
        prior = db.execute(f"SELECT fingerprint,receipt FROM {table} WHERE id=?", (key,)).fetchone()
        if prior is None:
            return None
        if prior["fingerprint"] != fingerprint:
            raise HTTPException(409)
        return json.loads(prior["receipt"]) if prior["receipt"] else {"status": "pending"}

    def admit(self, payload, step, epochs):
        key, run = payload["attempt_id"], payload["run_id"]
        fingerprint = digest(payload)
        with self.write() as db:
            prior = self.replay(db, "inferences", key, fingerprint)
            if prior:
                return prior
            if step:
                row = db.execute(
                    """SELECT i.next_prefix,a.result_hash,s.epochs FROM inferences i
                       JOIN actions a ON i.id=a.parent LEFT JOIN mcp_scopes s ON i.id=s.parent
                       WHERE i.run=? AND i.step=?""",
                    (run, step - 1),
                ).fetchone()
                if (not row or step > MAX_CALLS or row["next_prefix"] != prefix(payload)
                        or json.loads(row["epochs"] or "{}") != epochs
                        or row["result_hash"] != digest(payload["messages"][-1])):
                    raise HTTPException(409)
            if not db.execute(
                "INSERT OR IGNORE INTO inferences(id,run,step,fingerprint) VALUES(?,?,?,?)",
                (key, run, step, fingerprint),
            ).rowcount:
                raise HTTPException(409)

            if epochs:
                db.execute("INSERT INTO mcp_scopes VALUES(?,?)", (key, json.dumps(epochs)))

    def epoch(self, call):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT epochs FROM mcp_scopes WHERE parent=?", (call.attempt_id,)).fetchone()
            return json.loads(row[0]).get(call.name) if row else None

    def settle(self, payload, receipt, text, tool):
        grant_hash = next_prefix = None
        if tool:
            grant_hash = digest([payload["toolset_revision"], tool.model_dump()])
            next_prefix = prefix(continuation(payload, text, tool, "", ""))
        with self.write() as db:
            db.execute(
                """UPDATE inferences SET receipt=?,grant_hash=?,expires=?,next_prefix=?
                   WHERE id=? AND receipt IS NULL""",
                (json.dumps(receipt), grant_hash, time.time() + 30, next_prefix, payload["attempt_id"]),
            )

    def reserve_dispatch(self, parent, key, upstream, model):
        with self.write() as db:
            db.execute("INSERT INTO dispatches(id,parent,upstream,model) VALUES(?,?,?,?)",
                       (key, parent, upstream, model))

    def settle_dispatch(self, receipt):
        with self.write() as db:
            if not db.execute("UPDATE dispatches SET receipt=? WHERE id=? AND receipt IS NULL",
                              (json.dumps(receipt), receipt["attempt_id"])).rowcount:
                raise RuntimeError("Invalid dispatch")

    def dispatches(self, parent):
        with closing(sqlite3.connect(self.path)) as db:
            return [json.loads(receipt) if receipt else
                    {"attempt_id": key, "upstream": upstream, "model": model, "billing": "pending"}
                    for key, upstream, model, receipt in db.execute(
                        "SELECT id,upstream,model,receipt FROM dispatches WHERE parent=? ORDER BY rowid",
                        (parent,),
                    )]

    @staticmethod
    def _check_grant(db, call):
        row = db.execute(
            "SELECT grant_hash,expires,step FROM inferences WHERE id=? AND run=?",
            (call.attempt_id, call.run_id),
        ).fetchone()
        now = time.time()
        if (not row or row["step"] >= MAX_CALLS
                or row["grant_hash"] != digest([call.toolset_revision, call.model_dump(include=set(ToolRequest.model_fields))])
                or not now < call.deadline <= row["expires"]):
            raise HTTPException(403)

    def approve(self, call):
        if call.name != NOTE:
            raise HTTPException(403)
        with self.write() as db:
            self._check_grant(db, call)
            if not db.execute(
                "INSERT OR IGNORE INTO approvals VALUES(?,?,?)",
                (call.approval_id, call.attempt_id, digest(call.model_dump())),
            ).rowcount:
                raise HTTPException(409)

    def claim(self, call, note_result=None):
        fingerprint = digest(call.model_dump())
        with self.write() as db:
            prior = self.replay(db, "actions", call.action_key, fingerprint)
            if prior:
                return prior
            self._check_grant(db, call)
            if call.name == NOTE and not db.execute(
                "SELECT 1 FROM approvals WHERE id=? AND parent=? AND fingerprint=?",
                (call.approval_id, call.attempt_id, fingerprint),
            ).fetchone():
                raise HTTPException(403)
            if not db.execute(
                """INSERT OR IGNORE INTO actions(id,parent,fingerprint,call_hash,operation_hash)
                   VALUES(?,?,?,?,?)""",
                (call.action_key, call.attempt_id, fingerprint,
                 digest([call.run_id, call.call_id]), digest([call.run_id, call.name, call.args])),
            ).rowcount:
                raise HTTPException(409)

            if call.name == NOTE:
                # This test tool is a single local transaction. It never dispatches to MCP.
                if note_result is None:
                    raise HTTPException(403)
                db.execute("INSERT INTO sandbox_notes VALUES(?,?)",
                           (call.action_key, call.args["text"]))
                self._finish(db, call, note_result.model_dump(exclude={"result"}), note_result.result)

    def finish(self, call, audit, result=None):
        with self.write() as db:
            self._finish(db, call, audit, result)

    @staticmethod
    def _finish(db, call, audit, result):
        last = {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.call_id, "content": result}
        ]}
        db.execute(
            "UPDATE actions SET receipt=?,result_hash=? WHERE id=? AND receipt IS NULL",
            (json.dumps(audit), digest(last) if result else None, call.action_key),
        )
