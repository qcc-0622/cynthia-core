"""One private conversation per SQLite file, with a durable event cursor."""

import json
import math
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from . import asks, context, controls, delivery, initiative, life, media, metrics, profile, quotes, tools, versions, voice
from .privacy import sensitive
from .tools import label as tools_label


class GatewayPrivacy(Exception):
    """The existing Gateway cannot guarantee per-request opt-out from its archive."""


class Conflict(Exception):
    """An idempotency key was reused with a different payload."""


class NotFound(Exception):
    pass


class StaleTurn(Exception):
    """The target version or live conversation state changed."""


class CursorExpired(Exception):
    pass


class InvalidCursor(Exception):
    pass


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE turns (
    ordinal INTEGER PRIMARY KEY,
    id TEXT UNIQUE NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'queued','running','completed','cancelled','interrupted','failed'
    )),
    attempt_id TEXT UNIQUE
);
CREATE INDEX queue ON turns(ordinal) WHERE state='queued';
CREATE UNIQUE INDEX single_running ON turns(state) WHERE state='running';

CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id)
);
CREATE TABLE messages (
    seq INTEGER PRIMARY KEY,
    id TEXT UNIQUE NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    role TEXT NOT NULL CHECK(role IN ('user','assistant')),
    content TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT,
    reply_to TEXT REFERENCES messages(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    -- Keep the original receipt even after the replay log has been pruned.
    event_id INTEGER UNIQUE NOT NULL,
    UNIQUE(source, external_id),
    UNIQUE(turn_id, role)
);
PRAGMA user_version=1;
COMMIT;
"""

_LEDGER_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE deployment (
    id INTEGER PRIMARY KEY CHECK(id=1),
    mode TEXT NOT NULL CHECK(mode IN ('mock','integration'))
);
CREATE TABLE usage (
    attempt_id TEXT PRIMARY KEY NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    model_ref TEXT NOT NULL,
    recall_state TEXT NOT NULL CHECK(recall_state IN ('ok','empty','unavailable')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','settled')),
    model TEXT, stop TEXT, unit TEXT,
    input INTEGER, cache_read INTEGER, cache_write INTEGER, output INTEGER,
    amount_micros INTEGER
);
CREATE INDEX usage_pending ON usage(state) WHERE state='pending';
CREATE INDEX usage_turn ON usage(turn_id);
CREATE TABLE memory_exports (
    id TEXT PRIMARY KEY NOT NULL,
    turn_id TEXT NOT NULL UNIQUE REFERENCES turns(id),
    due_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN (
        'pending','in_flight','delivered','skipped','unknown','failed'
    ))
);
CREATE INDEX exports_due ON memory_exports(due_at) WHERE state='pending';
-- Ombre may compare only the first 16 characters of a fingerprint.
CREATE UNIQUE INDEX export_prefix ON memory_exports(substr(id,1,16));
PRAGMA user_version=2;
"""

_TOOL_SCHEMA = """
BEGIN IMMEDIATE;
ALTER TABLE usage ADD COLUMN upstream TEXT;
CREATE TABLE tool_calls (
    action_key TEXT PRIMARY KEY NOT NULL,
    generation_id TEXT NOT NULL REFERENCES usage(attempt_id),
    attempt_id TEXT NOT NULL UNIQUE REFERENCES usage(attempt_id),
    next_attempt TEXT UNIQUE REFERENCES usage(attempt_id),
    name TEXT NOT NULL,
    audit_id TEXT,
    state TEXT NOT NULL CHECK(state IN ('in_flight','completed','failed','unknown')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX unresolved_tools ON tool_calls(state) WHERE state='unknown';
PRAGMA user_version=5;
COMMIT;
"""

_STEPS = [(profile.SCHEMA, profile.COLUMNS), (quotes.SCHEMA, quotes.COLUMNS),
          (tools.ACTIVITY_SCHEMA, tools.ACTIVITY_COLUMNS), (asks.SCHEMA, asks.COLUMNS),
          (voice.SCHEMA, [])]
UNSET = object()
LATEST = 17 + len(_STEPS)


def _migrate(db, version, schema, columns):
    db.execute("BEGIN IMMEDIATE")
    try:
        for table, column, ddl in columns:
            if column not in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        for statement in filter(str.strip, schema.split(";")):
            db.execute(statement)
        db.execute(f"PRAGMA user_version={int(version)}")
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise

_COUNTS = ("input", "cache_read", "cache_write", "output", "amount_micros")
_RECEIPT_FIELDS = ("model", "stop", "unit", *_COUNTS)

_MESSAGE = "id, seq, turn_id, role, content, source, reply_to, created_at, version"


class Store:
    def __init__(self, path: Path, event_retention: int = 1000):
        if event_retention < 1:
            raise ValueError("event_retention must be positive")
        self.path = Path(path)
        self.event_retention = event_retention
        self.life = life.Life(self)
        self.services = None
        self.ask_binding = None
        # Owner drill-down only. Never serialize raw tool data into SQLite, events or exports.
        self._tool_details = {}

    @contextmanager
    def _transaction(self, *, write=False):
        # The sqlite3 connection context manager commits or rolls back but does
        # not close the connection. No connection is shared between threads.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def initialize(self, *, mode: str | None = None):
        """Called once per startup under the service's exclusive instance lock."""
        if mode not in (None, "mock", "integration"):
            raise ValueError("Invalid deployment mode")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in range(LATEST + 1):
                raise RuntimeError(f"Unsupported database version: {version}")
            if mode is not None and version:
                stored = "mock" if version == 1 else db.execute(
                    "SELECT mode FROM deployment WHERE id=1"
                ).fetchone()[0]
                if mode != stored:
                    raise RuntimeError("Database mode mismatch")
            db.execute("PRAGMA journal_mode=WAL")
            if version == 0:
                db.executescript(_SCHEMA)
            if version < 2:
                db.executescript(_LEDGER_SCHEMA)
                db.execute("INSERT INTO deployment VALUES (1,?)", (mode or "mock",))
            if version < 3:
                db.executescript(versions.SCHEMA)
            if version < 4:
                db.executescript(context.SCHEMA)
            if version < 5:
                db.executescript(_TOOL_SCHEMA)
            if version < 6:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE usage ADD COLUMN charges TEXT;
                    PRAGMA user_version=6;
                    COMMIT;
                """)
            if version < 7:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    ALTER TABLE tool_calls ADD COLUMN decision TEXT
                        CHECK(decision IN ('approved','denied','expired'));
                    PRAGMA user_version=7;
                    COMMIT;
                """)
            if version < 8:
                db.executescript(life.SCHEMA)
            if version < 9:
                db.executescript(metrics.SCHEMA)
            if version < 10:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE INDEX IF NOT EXISTS usage_created_at ON usage(created_at);
                    PRAGMA user_version=10;
                    COMMIT;
                """)
            if version < 11:
                from .affect import SCHEMA
                db.executescript(SCHEMA)
            if version < 12:
                from . import outreach
                db.executescript(outreach.SCHEMA)
            if version < 13:
                db.executescript(initiative.SCHEMA)
            if version < 14:
                db.executescript(media.SCHEMA)
            if version < 15:
                db.executescript(controls.SCHEMA)
            if version < 16:
                db.executescript(delivery.SCHEMA)
            if version < 17 and db.execute("PRAGMA user_version").fetchone()[0] == 16:
                db.executescript(delivery.MULTI_SCHEMA)
            for step, (schema, columns) in enumerate(_STEPS, start=18):
                # Chain 0.9 steps only from the exact previous version. Each is idempotent.
                if db.execute("PRAGMA user_version").fetchone()[0] == step - 1:
                    _migrate(db, step, schema, columns)
        with self._transaction(write=True) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] >= 16:
                delivery.recover(db, self.life.routes)
            db.execute("UPDATE followups SET state='skipped',reason='interrupted' WHERE state='claimed'")
            db.execute("UPDATE contact_reviews SET action='wait',reason='interrupted' WHERE action='reviewing'")
            db.execute("UPDATE mood_jobs SET state='interrupted' WHERE state='running'")
            # The remote may have accepted the write before the crash.
            db.execute("UPDATE memory_exports SET state='unknown' WHERE state='in_flight'")
        self.interrupt_running()

    def interrupt_running(self):
        with self._transaction(write=True) as db:
            row = db.execute("SELECT id FROM turns WHERE state='running'").fetchone()
            if row:
                self._finish(db, row["id"], "interrupted")

    def _event(self, db, kind, turn_id, message_id=None, ref=None):
        event_id = db.execute(
            """INSERT INTO events(kind,turn_id,message_id,attempt_id)
               SELECT ?,id,?,attempt_id FROM turns WHERE id=?""", (kind, message_id, turn_id)
        ).lastrowid
        if ref is not None:
            db.execute("UPDATE events SET ref=? WHERE id=?", (ref, event_id))
        db.execute("DELETE FROM events WHERE id<=?", (event_id - self.event_retention,))
        return event_id

    def _emitter(self, db):
        return lambda kind, turn_id, ref=None: self._event(db, kind, turn_id, ref=ref)

    def _message(self, db, turn_id, role, content, reply_to, source, external_id=None):
        message_id = uuid4().hex
        # The event ID belongs to the original receipt even after old events expire.
        event_id = self._event(db, "message.created", turn_id)
        db.execute(
            """INSERT INTO messages
               (id,turn_id,role,content,reply_to,source,external_id,event_id)
               VALUES (?,?,?,?,?,?,?,?)""",
            (message_id, turn_id, role, content, reply_to, source, external_id, event_id),
        )
        db.execute("UPDATE events SET message_id=? WHERE id=?", (message_id, event_id))
        return message_id

    def _check_archive(self, db, *, blocked=False, reply_to=None):
        if not self.services or not self.services.gateway_managed:
            return
        if blocked or db.execute("SELECT memory_paused FROM deployment").fetchone()[0]:
            raise GatewayPrivacy
        if reply_to and db.execute("""SELECT 1 FROM turns t JOIN messages m ON m.turn_id=t.id
                                       WHERE m.id=? AND t.memory_disabled=1""", (reply_to,)).fetchone():
            raise GatewayPrivacy

    def gateway_history(self, turn_id):
        # BP2 indexes positions from the start. Never silently slide the first pair.
        with self._transaction() as db:
            result, size = [], 0
            for prompt, answer, seq in db.execute(
                """SELECT u.content,a.content,a.seq FROM turns t
                   JOIN messages u ON u.turn_id=t.id AND u.role='user'
                   JOIN messages a ON a.turn_id=t.id AND a.role='assistant'
                   WHERE t.ordinal<(SELECT ordinal FROM turns WHERE id=?) AND t.state='completed'
                     AND u.deleted=0 AND a.deleted=0 AND t.memory_disabled=0 ORDER BY t.ordinal""", (turn_id,)
            ):
                size += len(prompt.encode()) + len(answer.encode())
                if size > 4 * 1024 * 1024 or len(result) >= 4096:
                    raise context.ContextOverflow
                result.append(context.Pair(prompt, answer, seq))
            return result

    def submit(self, binding: str, client_message_id: str, content: str,
               reply_to: str | None = None, attachment=None, replace=None, telegram=None, channel_input=None,
               *, quote=UNSET, ask_answer=None) -> tuple[dict, bool]:
        """quote: a quotes.Quote, None to send or edit without one, UNSET to inherit on edit."""
        if quote is not UNSET and quote is not None and reply_to is None:
            reply_to = quote.source_message_id
        with self._transaction(write=True) as db:
            row = db.execute(
                """SELECT id,turn_id,content,reply_to,version FROM messages
                   WHERE source=? AND external_id=?""", (binding, client_message_id)
            ).fetchone()
            if row:
                kept = quotes.load(db, row["id"], row["version"])
                if reply_to is None and kept and row["reply_to"] == kept["source_message_id"]:
                    reply_to = row["reply_to"]  # Inherited on edit or derived from the quote.
                if (row["content"], row["reply_to"]) != (content, reply_to):
                    raise Conflict
                if quote is not UNSET and ((quote.source_message_id, quote.text) if quote else None) != (
                        (kept["source_message_id"], kept["text"]) if kept else None):
                    raise Conflict
                turn_id = row["turn_id"]
                old = db.execute("SELECT name,mime,data FROM attachments WHERE turn_id=?", (turn_id,)).fetchone()
                prior = db.execute("SELECT original,version FROM replacements WHERE turn_id=?", (turn_id,)).fetchone()
                if ((tuple(old) if old else None) != ((attachment.name, attachment.mime, attachment.raw()) if attachment else None)
                        or (tuple(prior) if prior else None) != ((replace.turn_id, replace.version) if replace else None)):
                    raise Conflict
            else:
                saved = None
                if replace:
                    latest = db.execute("""SELECT id,turn_id,version FROM messages WHERE role='user' AND deleted=0
                                           ORDER BY seq DESC LIMIT 1""").fetchone()
                    if not latest or latest[1] != replace.turn_id:
                        raise StaleTurn
                    if quote is UNSET:
                        saved = quotes.stored(quotes.load(db, latest[0], latest[2]))
                        if saved and reply_to is None:
                            reply_to = saved["source_message_id"]
                    self._erase(db, replace.turn_id, replace.version)
                if quote is not UNSET and quote is not None:
                    saved = quotes.validate(db, quote)
                elif saved and not db.execute("SELECT 1 FROM messages WHERE id=? AND deleted=0",
                                              (saved["source_message_id"],)).fetchone():
                    saved = None
                if reply_to is not None and not db.execute(
                    "SELECT 1 FROM messages WHERE id=? AND deleted=0", (reply_to,)
                ).fetchone():
                    raise NotFound
                self._check_archive(db, blocked=attachment is not None or sensitive(content), reply_to=reply_to)
                turn_id = uuid4().hex
                db.execute(
                    """INSERT INTO turns(id,state,memory_disabled)
                       SELECT ?,'queued',memory_paused OR ? FROM deployment""",
                    (turn_id, attachment is not None or sensitive(content)),
                )
                message_id = self._message(db, turn_id, "user", content, reply_to, binding, client_message_id)
                quotes.save(db, message_id, 1, saved)
                if ask_answer is not None:
                    asks.answer(db, self._emitter(db), ask_answer, turn_id)
                else:
                    asks.void(db, self._emitter(db))  # Typing past an open card voids it.
                if attachment:
                    db.execute("INSERT INTO attachments VALUES (?,?,?,?)",
                               (turn_id, attachment.name, attachment.mime, attachment.raw()))
                if replace:
                    db.execute("INSERT INTO replacements VALUES (?,?,?)",
                               (turn_id, replace.turn_id, replace.version))
                self.life.user_arrived(db)
            if channel_input and not row:
                db.execute("INSERT INTO channel_inputs VALUES (?,?,?,?)", (turn_id,*channel_input))
            if telegram:
                route, offset = telegram
                db.execute("INSERT OR IGNORE INTO telegram_inputs VALUES (?,?)", (turn_id,route))
                db.execute("""INSERT INTO telegram_offsets VALUES (?,?) ON CONFLICT(route)
                              DO UPDATE SET offset=MAX(offset,excluded.offset)""", (route,offset))
            receipt = dict(db.execute(
                """SELECT id AS message_id,seq,turn_id,'queued' AS state,event_id,version
                   FROM messages WHERE turn_id=? AND role='user'""", (turn_id,)
            ).fetchone())
            version = receipt.pop("version")
            receipt["quote"] = quotes.stored(kept) if row else saved
            return receipt, row is None

    def ask_allowed(self, turn_id) -> bool:
        """Only Lune turns get question cards. Private channels have no card UI."""
        with self._transaction() as db:
            if tools.ASK in controls.read(db)[1].disabled_tools:
                return False
            row = db.execute("SELECT source FROM messages WHERE turn_id=? AND role='user'", (turn_id,)).fetchone()
            if not row or (self.ask_binding is not None and row[0] != self.ask_binding):
                return False
            return not any(db.execute(f"SELECT 1 FROM {table} WHERE turn_id=?", (turn_id,)).fetchone()
                           for table in ("channel_inputs", "telegram_inputs"))

    def dismiss_ask(self, ask_id) -> dict:
        with self._transaction(write=True) as db:
            return asks.dismiss(db, self._emitter(db), ask_id)

    def profile(self) -> dict:
        with self._transaction() as db:
            return profile.view(db)

    def update_profile(self, body) -> dict:
        with self._transaction(write=True) as db:
            return profile.update(db, body)

    def set_avatar(self, role, jpeg=None, size=None):
        with self._transaction(write=True) as db:
            return profile.set_avatar(db, role, jpeg, size)

    def avatar(self, role):
        with self._transaction() as db:
            return profile.avatar(db, role)

    def attachment(self, turn_id):
        with self._transaction() as db:
            row = db.execute("SELECT * FROM attachments WHERE turn_id=?", (turn_id,)).fetchone()
            if not row:
                raise NotFound
            return dict(row)

    def search(self, query, before, limit):
        with self._transaction() as db:
            rows = db.execute(f"""SELECT {_MESSAGE} FROM messages WHERE deleted=0 AND seq<?
                                 AND instr(lower(content),lower(?))>0 ORDER BY seq DESC LIMIT ?""",
                              (before, query, limit + 1)).fetchall()
            return dict(messages=[media.decorate(db, dict(r)) for r in rows[:limit]], has_more=len(rows)>limit)

    def snapshot(self, before_seq: int | None = None, limit: int = 40) -> dict:
        with self._transaction() as db:
            latest = db.execute("SELECT COALESCE(MAX(seq),0) FROM messages").fetchone()[0]
            revision = latest + db.execute("SELECT edits FROM deployment").fetchone()[0]
            cursor = db.execute("SELECT COALESCE(MAX(id),0) FROM events").fetchone()[0]
            upper = latest if before_seq is None else before_seq - 1
            rows = db.execute(
                f"SELECT {_MESSAGE} FROM messages WHERE deleted=0 AND seq<=? ORDER BY seq DESC LIMIT ?",
                (upper, limit + 1),
            ).fetchall()
            result = dict(messages=[media.decorate(db, dict(row)) for row in reversed(rows[:limit])],
                          has_more=len(rows) > limit, cursor=cursor, revision=revision)
            if before_seq is None:
                result["profile"] = profile.view(db)
            result["open_ask"] = asks.open_card(db)
            return result

    @staticmethod
    def _turn(db, turn_id):
        row = db.execute(
            """SELECT t.id,t.state,t.attempt_id,u.id AS input_id,a.id AS message_id,
                      COALESCE(u.deleted,a.deleted) AS deleted,COALESCE(a.version,u.version) AS version,
                      r.state AS regeneration,t.memory_disabled,t.error_code
               FROM turns t LEFT JOIN messages u ON u.turn_id=t.id AND u.role='user'
               LEFT JOIN messages a ON a.turn_id=t.id AND a.role='assistant'
               LEFT JOIN regenerations r ON r.attempt_id=t.attempt_id
               WHERE t.id=?""", (turn_id,)
        ).fetchone()
        if not row:
            raise NotFound
        result = dict(row)
        result["memory_disabled"] = bool(result["memory_disabled"])
        if result.pop("deleted"):
            result["state"] = "deleted"
        input_id = result.pop("input_id")
        result["input_ids"] = [input_id] if input_id else []
        return result

    def turn(self, turn_id: str) -> dict:
        with self._transaction() as db:
            return self._turn(db, turn_id)

    def regenerate(self, turn_id: str, binding: str, request_id: str, version: int):
        """Reserve one new run for the latest exchange. Replays never incur a call."""
        with self._transaction(write=True) as db:
            turn = self._turn(db, turn_id)
            if turn["state"] == "deleted":
                raise NotFound
            if not turn["input_ids"]:
                raise StaleTurn
            prior = db.execute(
                """SELECT attempt_id,base_version FROM regenerations
                   WHERE turn_id=? AND binding=? AND request_id=?""", (turn_id, binding, request_id)
            ).fetchone()
            if prior:
                if prior["base_version"] != version:
                    raise Conflict
                return {"turn_id": turn_id, "attempt_id": prior["attempt_id"]}, False
            latest = db.execute(
                """SELECT t.id FROM turns t JOIN messages u ON u.turn_id=t.id
                   WHERE u.deleted=0 ORDER BY t.ordinal DESC LIMIT 1"""
            ).fetchone()
            if (turn["state"] != "completed" or turn["version"] != version
                    or latest["id"] != turn_id):
                raise StaleTurn
            self._check_archive(db, blocked=turn["memory_disabled"])
            attempt = uuid4().hex
            db.execute(
                """INSERT INTO regenerations(attempt_id,turn_id,binding,request_id,base_version,state)
                   VALUES (?,?,?,?,?,'queued')""", (attempt, turn_id, binding, request_id, version)
            )
            db.execute(
                """UPDATE turns SET state='queued',attempt_id=?,
                   memory_disabled=MAX(memory_disabled,(SELECT memory_paused FROM deployment))
                   WHERE id=?""", (attempt, turn_id)
            )
            self._event(db, "regeneration.queued", turn_id)
            return {"turn_id": turn_id, "attempt_id": attempt}, True

    def answers(self, turn_id: str):
        with self._transaction() as db:
            turn = self._turn(db, turn_id)
            if turn["state"] == "deleted" or not turn["message_id"]:
                raise NotFound
            rows = db.execute(
                """SELECT version,content FROM answer_history WHERE turn_id=?
                   UNION ALL SELECT version,content FROM messages
                   WHERE turn_id=? AND role='assistant' ORDER BY version""", (turn_id, turn_id)
            )
            return {"version": turn["version"], "answers": [dict(row) for row in rows]}

    @staticmethod
    def _check_change(db, turn, version):
        if turn["version"] != version or turn["state"] in ("queued", "running"):
            raise StaleTurn
        if turn["state"] == "completed" and db.execute(
            "SELECT 1 FROM turns WHERE state='running'"
        ).fetchone():
            raise StaleTurn  # A live inference may already have consumed this answer.

    def select_answer(self, turn_id: str, version: int, target: int, delay: float | None):
        with self._transaction(write=True) as db:
            turn = self._turn(db, turn_id)
            if turn["state"] == "deleted" or not turn["message_id"]:
                raise NotFound
            self._check_change(db, turn, version)
            if target == version:
                return turn
            row = db.execute(
                "SELECT content FROM answer_history WHERE turn_id=? AND version=?", (turn_id, target)
            ).fetchone()
            if not row:
                raise NotFound
            answer_id = versions.replace_answer(db, turn_id, row["content"], delay)
            metrics.reselect(db, turn_id, target)
            db.execute("""INSERT INTO answer_notes SELECT turn_id,?,note FROM answer_notes
                          WHERE turn_id=? AND version=?""", (version + 1, turn_id, target))
            db.execute("""INSERT INTO quotes SELECT message_id,?,source_message_id,text,start16,end16
                          FROM quotes WHERE message_id=? AND version=?""", (version + 1, answer_id, target))
            self._event(db, "message.updated", turn_id, answer_id)
            return self._turn(db, turn_id)

    def delete_turn(self, turn_id: str, version: int):
        with self._transaction(write=True) as db:
            return self._erase(db, turn_id, version)

    def _erase(self, db, turn_id, version):
        turn = self._turn(db, turn_id)
        if turn["state"] == "deleted":
            return turn
        self._check_change(db, turn, version)
        for key in list(self._tool_details):
            if key[0] == turn_id:
                del self._tool_details[key]
        db.execute("DELETE FROM attachments WHERE turn_id=?", (turn_id,))
        db.execute("DELETE FROM answer_notes WHERE turn_id=?", (turn_id,))
        initiative.invalidate(db, "deleted")
        db.execute("DELETE FROM mood_contacts WHERE ordinal=(SELECT ordinal FROM turns WHERE id=?)",
                   (turn_id,))
        db.execute("DELETE FROM answer_metrics WHERE turn_id=?", (turn_id,))
        db.execute("DELETE FROM quotes WHERE message_id IN (SELECT id FROM messages WHERE turn_id=?)", (turn_id,))
        asks.void(db, self._emitter(db), turn_id, erase=True)
        for row in versions.erase_turn(db, turn_id):
            self._event(db, "message.deleted", turn_id, row["id"])
        return self._turn(db, turn_id)

    def claim(self) -> dict | None:
        with self._transaction(write=True) as db:
            row = db.execute(
                """SELECT id,ordinal,attempt_id FROM turns WHERE state='queued'
                   AND NOT EXISTS (SELECT 1 FROM turns WHERE state='running')
                   ORDER BY ordinal LIMIT 1"""
            ).fetchone()
            if not row:
                return None
            turn_id, ordinal, regeneration = row
            attempt_id = regeneration or uuid4().hex
            if regeneration:
                db.execute("UPDATE regenerations SET state='running' WHERE attempt_id=?", (attempt_id,))
            db.execute("UPDATE turns SET state='running',error_code=NULL,attempt_id=? WHERE id=?",
                       (attempt_id, turn_id))
            self._event(db, "turn.started", turn_id)

        # Mutations affecting this history are locked out while a job is running.
        with self._transaction() as db:
            recent, older = context.history(db, ordinal)
            messages = [m for pair in recent for m in pair.messages()]
            prompt = db.execute(
                "SELECT role,content FROM messages WHERE turn_id=? AND role='user'", (turn_id,)
            ).fetchone()
            messages.append(dict(prompt))
            # After removing later turns, the last surviving reply can be regenerated.
            # Its previous text must not come back through a cached summary.
            cached = db.execute(
                """SELECT * FROM rolling_summary WHERE NOT EXISTS (
                       SELECT 1 FROM messages WHERE turn_id=? AND role='assistant'
                       AND seq<=rolling_summary.through_seq
                   )""", (turn_id,)
            ).fetchone()
            return dict(id=turn_id, attempt_id=attempt_id, run_id=regeneration or turn_id,
                        messages=messages, summary=context.excerpts(older), recent=recent, older=older,
                        extras=media.context_blocks(db, turn_id), cached=dict(cached) if cached else None,
                        quote_scope=quotes.scope(db, turn_id),
                        edits=db.execute("SELECT edits FROM deployment").fetchone()[0])

    def _finish(self, db, turn_id, state):
        for (key,) in db.execute(
            """UPDATE tool_calls SET state='unknown' WHERE state='in_flight'
               AND generation_id=(SELECT attempt_id FROM turns WHERE id=?) RETURNING action_key""", (turn_id,)
        ).fetchall():
            self._event(db, "tool.finished", turn_id, ref=key)
        regenerated = db.execute(
            """UPDATE regenerations SET state=?
               WHERE attempt_id=(SELECT attempt_id FROM turns WHERE id=?)
               AND state IN ('queued','running')""", (state, turn_id)
        ).rowcount
        if regenerated and state != "completed":
            # The earlier successful reply remains the selected answer.
            db.execute("UPDATE turns SET state='completed' WHERE id=?", (turn_id,))
            self._event(db, f"regeneration.{state}", turn_id)
            return
        db.execute("UPDATE turns SET state=? WHERE id=?", (state, turn_id))
        self._event(db, f"turn.{state}", turn_id)

    def cancel(self, turn_id: str, attempt_id: str | None = None) -> dict:
        with self._transaction(write=True) as db:
            turn = self._turn(db, turn_id)
            if turn["state"] in ("queued", "running"):
                if (attempt_id or turn["regeneration"]) and attempt_id != turn["attempt_id"]:
                    raise StaleTurn
                self._finish(db, turn_id, "cancelled")
                return self._turn(db, turn_id)
            return turn

    def _resolve(self, turn_id, attempt_id, content, export_delay=None, error_code=None, sample=None, quote=None,
                 ask=None):
        with self._transaction(write=True) as db:
            turn = self._turn(db, turn_id)
            if turn["state"] != "running" or turn["attempt_id"] != attempt_id:
                return False
            if error_code:
                db.execute("UPDATE turns SET error_code=? WHERE id=?", (error_code, turn_id))
            if content and sensitive(content):
                db.execute("UPDATE turns SET memory_disabled=1 WHERE id=?", (turn_id,))
                db.execute("UPDATE memory_exports SET state='skipped' WHERE turn_id=? AND state='pending'",
                           (turn_id,))
                export_delay = None
            if content is not None and turn["message_id"]:
                answer_id = versions.replace_answer(db, turn_id, content, export_delay)
                self._save_answer_quote(db, answer_id, quote)
                self._event(db, "message.updated", turn_id, answer_id)
                asks.void(db, self._emitter(db), turn_id)  # A new version replaces the old card.
            elif content is not None:
                answer_id = self._message(db, turn_id, "assistant", content, turn["input_ids"][0], "core")
                self._save_answer_quote(db, answer_id, quote)
                delivery.queue_reply(db, turn_id, self.life.clock())
                self.life.completed(db, turn_id)
                if export_delay is not None and not turn["memory_disabled"]:
                    db.execute(
                        "INSERT INTO memory_exports(id,turn_id,due_at) VALUES (?,?,?)",
                        (uuid4().hex, turn_id, time.time() + export_delay),
                    )
            if content is not None and ask:
                ask_id = asks.create(db, self._emitter(db), turn_id, answer_id, turn["attempt_id"],
                                     ask["question"], ask["options"])
                self._tool_finished(db, [r[0] for r in db.execute(
                    """UPDATE tool_calls SET state='completed',audit_id=?,
                       finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                       WHERE action_key=? AND state='in_flight' RETURNING action_key""",
                    (ask_id, ask["action_key"]))])
            if sample is not None:
                metrics.record(db, turn_id, sample)
                if sample.note and not sensitive(sample.note):
                    db.execute("""INSERT INTO answer_notes SELECT turn_id,version,? FROM messages
                                  WHERE turn_id=? AND role='assistant'""", (sample.note, turn_id))
            self._finish(db, turn_id, "completed" if content is not None else "failed")
            return True

    @staticmethod
    def _save_answer_quote(db, message_id, quote):
        # Only a still-visible user message may be quoted by the reply.
        if quote and db.execute("SELECT 1 FROM messages WHERE id=? AND role='user' AND deleted=0",
                                (quote["source_message_id"],)).fetchone():
            version = db.execute("SELECT version FROM messages WHERE id=?", (message_id,)).fetchone()[0]
            quotes.save(db, message_id, version, quote)

    def complete(self, turn_id: str, attempt_id: str, content: str, *,
                 export_delay: float | None = None, sample: metrics.Sample | None = None,
                 quote: dict | None = None, ask: dict | None = None) -> bool:
        if export_delay is not None and (not math.isfinite(export_delay) or export_delay < 0):
            raise ValueError("export_delay must be non-negative and finite")
        return self._resolve(turn_id, attempt_id, content, export_delay, sample=sample, quote=quote, ask=ask)

    def fail(self, turn_id: str, attempt_id: str, error_code=None) -> bool:
        return self._resolve(turn_id, attempt_id, None, error_code=error_code)

    def summary_batch(self, after, through, limit):
        with self._transaction() as db:
            return context.summary_batch(db, after, through, limit)

    @staticmethod
    def _summary_allowed(db, job):
        return db.execute(
            """SELECT 1 FROM turns t, deployment d WHERE t.id=? AND t.attempt_id=?
               AND t.state='running' AND t.memory_disabled=0 AND d.memory_paused=0 AND d.edits=?""",
            (job["id"], job["attempt_id"], job["edits"]),
        ).fetchone() is not None

    def reserve_summary(self, job, attempt_id, model_ref):
        with self._transaction(write=True) as db:
            if not self._summary_allowed(db, job):
                return False
            model_ref, cost = controls.authorize(db, self.services, "summary", model_ref)
            if not model_ref:
                return False
            # Never repeat an auxiliary call whose billing status is unknown.
            reserved = db.execute(
                """INSERT INTO usage(turn_id,attempt_id,model_ref,recall_state,purpose)
                   SELECT ?,?,?,'unavailable','summary' WHERE NOT EXISTS
                   (SELECT 1 FROM usage WHERE purpose='summary' AND state='pending')""",
                (job["id"], attempt_id, model_ref),
            ).rowcount == 1
            if reserved:
                controls.hold(db, attempt_id, cost)
            return reserved

    def save_summary(self, job, model_ref, through_seq, text):
        with self._transaction(write=True) as db:
            if not self._summary_allowed(db, job):
                return False
            db.execute(
                """INSERT OR REPLACE INTO rolling_summary(id,model_ref,through_seq,text)
                   VALUES(1,?,?,?)""", (model_ref, through_seq, text)
            )
            return True

    def begin_usage(self, turn_id: str, attempt_id: str, model_ref: str, *,
                    recall_state: str = "unavailable") -> bool:
        return self.reserve_inference(turn_id, attempt_id, model_ref, recall_state) is not None

    def reserve_inference(self, turn_id, attempt_id, model_ref, recall_state, *, require_archive=False) -> str | None:
        """Check for a pause mid-recall and reserve the inference in one write."""
        with self._transaction(write=True) as db:
            row = db.execute(
                """INSERT INTO usage(turn_id,attempt_id,model_ref,recall_state)
                   SELECT id,attempt_id,?,CASE WHEN memory_disabled THEN 'unavailable' ELSE ? END
                   FROM turns
                   WHERE id=? AND attempt_id=? AND state='running' AND (NOT ? OR memory_disabled=0)
                   ON CONFLICT(attempt_id) DO NOTHING RETURNING recall_state""",
                (model_ref, recall_state, turn_id, attempt_id, require_archive),
            ).fetchone()
            if not row:
                return None
            disabled = db.execute("SELECT memory_disabled FROM turns WHERE id=?", (turn_id,)).fetchone()
            return "disabled" if disabled[0] else row[0]

    def permitted_tools(self, names):
        with self._transaction() as db:
            disabled = controls.read(db)[1].disabled_tools
            return [name for name in names if name not in disabled]

    def reserve_tool(self, job, call, *, used_memory, decision=None):
        """Authorize only the live generation and a settled tool_use step in its chain."""
        with self._transaction(write=True) as db:
            if call.name in controls.read(db)[1].disabled_tools:
                return False
            reserved = bool(db.execute(
                """INSERT INTO tool_calls(action_key,generation_id,attempt_id,name,state,decision,seq,finished_at)
                   SELECT ?,t.attempt_id,u.attempt_id,?,?,?,
                          (SELECT COALESCE(MAX(seq),0)+1 FROM tool_calls),
                          CASE WHEN ? THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') END FROM turns t
                   JOIN usage u ON u.turn_id=t.id
                   WHERE t.id=? AND t.state='running' AND t.attempt_id=?
                     AND (NOT ? OR NOT t.memory_disabled)
                     AND u.attempt_id=? AND u.state='settled' AND u.stop='tool_use'
                     AND (u.attempt_id=t.attempt_id OR EXISTS (
                         SELECT 1 FROM tool_calls c WHERE c.generation_id=t.attempt_id
                           AND c.next_attempt=u.attempt_id))
                   ON CONFLICT DO NOTHING""",
                (call.action_key, call.name,
                 "failed" if decision in ("denied", "expired") else "in_flight", decision,
                 decision in ("denied", "expired"),
                 job["id"], job["attempt_id"], used_memory,
                 call.attempt_id),
            ).rowcount)
            if reserved:
                self._event(db, "tool.started", job["id"], ref=call.action_key)
                if decision in ("denied", "expired"):
                    self._event(db, "tool.finished", job["id"], ref=call.action_key)
            return reserved

    def _tool_finished(self, db, keys):
        for key in keys:
            row = db.execute("""SELECT u.turn_id FROM tool_calls c JOIN usage u ON u.attempt_id=c.attempt_id
                                WHERE c.action_key=?""", (key,)).fetchone()
            if row:
                self._event(db, "tool.finished", row[0], ref=key)

    def not_dispatched(self, key):
        with self._transaction(write=True) as db:
            self._tool_finished(db, [r[0] for r in db.execute(
                """UPDATE tool_calls SET state='failed',finished_at=strftime('%Y-%m-%dT%H:%M:%fZ','now')
                   WHERE action_key=? AND decision='approved'
                   AND state IN ('in_flight','unknown') AND audit_id IS NULL RETURNING action_key""", (key,),
            ).fetchall()])

    def settle_tool(self, audit, *, call=None):
        with self._transaction(write=True) as db:
            # A late receipt after an interruption has no reliable duration.
            keys = [r[0] for r in db.execute(
                """UPDATE tool_calls SET state=?,audit_id=?,
                   finished_at=CASE WHEN state='in_flight' THEN strftime('%Y-%m-%dT%H:%M:%fZ','now') END
                   WHERE action_key=? AND state IN ('in_flight','unknown') RETURNING action_key""",
                (audit.status, audit.audit_id, audit.action_key),
            ).fetchall()]
            self._tool_finished(db, keys)
            if (keys and self.ask_binding is not None and call is not None
                    and isinstance(audit, tools.Result) and audit.action_key == call.action_key
                    and not sensitive(json.dumps(call.args, ensure_ascii=False))):
                row = db.execute("""SELECT u.turn_id,c.seq FROM tool_calls c
                                    JOIN usage u ON u.attempt_id=c.attempt_id
                                    WHERE c.action_key=?""", (audit.action_key,)).fetchone()
                self._tool_details[(row["turn_id"], row["seq"])] = {
                    "args": call.args, "result": audit.result}
                if len(self._tool_details) > 128:
                    del self._tool_details[next(iter(self._tool_details))]
            return bool(keys)

    def tool_detail(self, turn_id: str, tool_id: int) -> dict:
        """A guessed ID cannot reveal a deleted turn or an unselected answer."""
        with self._transaction() as db:
            msg = db.execute("""SELECT id,version FROM messages WHERE turn_id=?
                                AND role='assistant' AND deleted=0""", (turn_id,)).fetchone()
            if not msg:
                raise NotFound
            entry = next((t for t in media.tool_activity(db, turn_id, msg["version"])
                          if t["tool_id"] == tool_id), None)
            if not entry:
                raise NotFound
            if entry["name"] == tools.ASK:
                card = asks.for_message(db, msg["id"], msg["version"])
                if card:
                    return {"args": {k: card[k] for k in ("question", "options")},
                            "result": "已生成提问卡片"}
            return self._tool_details.get((turn_id, tool_id), {"args": None, "result": None})

    def unknown_tools(self):
        with self._transaction() as db:
            return [r[0] for r in db.execute(
                "SELECT action_key FROM tool_calls WHERE state='unknown' ORDER BY rowid"
            )]

    def reserve_followup(self, job, action_key, attempt, *, used_memory):
        with self._transaction(write=True) as db:
            reserved = db.execute(
                """INSERT INTO usage(turn_id,attempt_id,model_ref,recall_state)
                   SELECT t.id,?,u.model_ref,u.recall_state FROM turns t
                   JOIN usage u ON u.attempt_id=t.attempt_id
                   JOIN tool_calls c ON c.generation_id=t.attempt_id
                   WHERE t.id=? AND t.attempt_id=? AND t.state='running'
                     AND c.action_key=? AND c.state='completed' AND c.next_attempt IS NULL
                     AND (NOT ? OR NOT t.memory_disabled)""",
                (attempt, job["id"], job["attempt_id"], action_key, used_memory),
            ).rowcount
            if reserved:
                db.execute("UPDATE tool_calls SET next_attempt=? WHERE action_key=?",
                           (attempt, action_key))
            return bool(reserved)

    def memory_status(self, paused: bool | None = None) -> dict:
        with self._transaction(write=paused is not None) as db:
            if paused is not None:
                db.execute("UPDATE deployment SET memory_paused=?", (paused,))
            if paused:
                self.life.stop_jobs(db)
                initiative.invalidate(db, "memory_paused")
                db.execute("UPDATE contact_reviews SET action='wait',reason='memory_paused' WHERE action='reviewing'")
                db.execute("UPDATE turns SET memory_disabled=1 WHERE state IN ('queued','running')")
                db.execute("UPDATE memory_exports SET state='skipped' WHERE state='pending'")
            return {
                "paused": bool(db.execute("SELECT memory_paused FROM deployment").fetchone()[0]),
                "in_flight": db.execute(
                    "SELECT COUNT(*) FROM memory_exports WHERE state='in_flight'"
                ).fetchone()[0],
            }

    def pending_usage(self, *, include_running=True) -> list[str]:
        with self._transaction() as db:
            return [r[0] for r in db.execute(
                """SELECT u.attempt_id FROM usage u JOIN turns t ON t.id=u.turn_id
                   WHERE u.state='pending' AND (? OR t.state!='running') ORDER BY u.rowid""",
                (include_running,)
            )]

    @staticmethod
    def _usage_row(row):
        item = dict(row)
        item["charges"] = json.loads(item["charges"]) if item["charges"] else []
        return item

    def selected_reply(self, turn_id):
        """Answer and receipt in a single snapshot, even during another turn."""
        with self._transaction() as db:
            turn = self._turn(db, turn_id)
            if turn["state"] != "completed":
                return turn["state"], None, None
            answer = db.execute("SELECT content FROM messages WHERE id=? AND deleted=0",
                                (turn["message_id"],)).fetchone()
            return "completed", answer["content"], metrics.selected(db, turn_id)

    def latest_usage(self):
        with self._transaction() as db:
            return metrics.latest(db)

    def usage(self) -> list[dict]:
        with self._transaction() as db:
            return [self._usage_row(r) for r in db.execute(
                "SELECT * FROM usage_details ORDER BY position"
            )]

    def settle_usage(self, receipt: dict, *, first_delta_ms: int | None = None) -> bool:
        """Reconcile independently of the turn, even after cancellation or restart."""
        charges = None
        if receipt.get("charges") is not None:
            from .gateway import Receipt
            receipt = Receipt.model_validate(receipt).model_dump(exclude_none=True)
            charges = json.dumps(receipt["charges"], sort_keys=True)
        if receipt.get("billing") != "settled":
            raise ValueError("Expected a settled usage receipt")
        for key in ("attempt_id", "model", "stop", "unit"):
            if not isinstance(receipt.get(key), str) or not receipt[key].strip():
                raise ValueError(f"Invalid receipt field: {key}")
        for key in _COUNTS:
            if type(receipt.get(key)) is not int or not 0 <= receipt[key] < 2**63:
                raise ValueError(f"Invalid receipt field: {key}")
        with self._transaction(write=True) as db:
            row = db.execute("SELECT * FROM usage WHERE attempt_id=?",
                             (receipt["attempt_id"],)).fetchone()
            if row is None:
                raise NotFound
            if row["state"] == "settled":
                if (any(row[k] != receipt[k] for k in _RECEIPT_FIELDS)
                        or row["upstream"] != receipt.get("upstream") or row["charges"] != charges):
                    raise Conflict
                return False
            db.execute(
                """UPDATE usage SET state='settled',model=:model,stop=:stop,unit=:unit,
                   input=:input,cache_read=:cache_read,cache_write=:cache_write,
                   output=:output,amount_micros=:amount_micros,first_delta_ms=:latency,upstream=:upstream,
                   charges=:charges
                   WHERE attempt_id=:attempt_id""",
                {"upstream": None, **receipt, "charges": charges, "latency": first_delta_ms},
            )
            return True

    def exports(self) -> list[dict]:
        with self._transaction() as db:
            return [dict(r) for r in db.execute(
                "SELECT s.* FROM export_status s JOIN memory_exports e ON s.id=e.id ORDER BY e.rowid"
            )]

    def review_exports(self, before_seq: int | None, limit: int) -> dict:
        """Resolve IDs for manual follow-up even after the chat no longer lists a turn."""
        with self._transaction() as db:
            rows = db.execute(
                """SELECT e.id,e.turn_id,e.state,e.version,a.seq,a.deleted
                   FROM messages a JOIN export_status e ON e.turn_id=a.turn_id
                   WHERE a.role='assistant' AND a.seq<=? AND (e.needs_review OR e.state='unknown')
                   ORDER BY a.seq DESC LIMIT ?""",
                (before_seq - 1 if before_seq is not None else 2**63 - 1, limit + 1),
            ).fetchall()
            return {"items": [dict(row) for row in rows[:limit]], "has_more": len(rows) > limit}

    def activity(self, turn_id: str) -> dict:
        """Read billing and export status together, without message bodies."""
        with self._transaction() as db:
            if not db.execute("SELECT 1 FROM turns WHERE id=?", (turn_id,)).fetchone():
                raise NotFound
            usage = db.execute(
                "SELECT * FROM usage_details WHERE turn_id=? ORDER BY position", (turn_id,)
            ).fetchall()
            export = db.execute(
                "SELECT * FROM export_status WHERE turn_id=?", (turn_id,)
            ).fetchone()
            tools = db.execute(
                """SELECT c.generation_id,c.attempt_id,c.next_attempt,c.name,c.state,
                          c.audit_id,c.created_at,c.decision,c.seq AS tool_id,c.finished_at,
                          (julianday(c.finished_at)-julianday(c.created_at))*86400000.0 AS duration_ms
                   FROM tool_calls c
                   JOIN usage u ON u.attempt_id=c.attempt_id
                   WHERE u.turn_id=? ORDER BY c.rowid""", (turn_id,)
            )
            rows = []
            for row in tools:
                item = dict(row)
                item["label"] = tools_label(item["name"])
                if item["duration_ms"] is not None:
                    item["duration_ms"] = max(0, round(item["duration_ms"]))
                rows.append(item)
            return {"usage": [self._usage_row(row) for row in usage], "tools": rows,
                    "memory": dict(export) if export else None}

    def skip_export(self, turn_id: str) -> bool:
        with self._transaction(write=True) as db:
            return db.execute(
                "UPDATE memory_exports SET state='skipped' WHERE turn_id=? AND state='pending'",
                (turn_id,),
            ).rowcount == 1

    def next_export_due(self) -> float | None:
        with self._transaction() as db:
            return db.execute(
                "SELECT MIN(due_at) FROM ready_exports"
            ).fetchone()[0]

    def claim_export(self) -> dict | None:
        """Build the payload from the accepted pair only. No history or system text."""
        with self._transaction(write=True) as db:
            row = db.execute(
                """SELECT e.id,e.turn_id,u.content AS prompt,a.content AS answer
                   FROM ready_exports e
                   JOIN messages u ON u.turn_id=e.turn_id AND u.role='user'
                   JOIN messages a ON a.turn_id=e.turn_id AND a.role='assistant'
                   WHERE e.due_at<=?
                   ORDER BY e.due_at,u.seq LIMIT 1""", (time.time(),)
            ).fetchone()
            if not row:
                return None
            if sensitive(row["prompt"]) or sensitive(row["answer"]):
                db.execute("UPDATE memory_exports SET state='skipped' WHERE id=?", (row["id"],))
                return None
            db.execute("UPDATE memory_exports SET state='in_flight' WHERE id=?", (row["id"],))
            return dict(id=row["id"], turn_id=row["turn_id"],
                        session_text=f"【用户】{row['prompt']}\n\n【助手】{row['answer']}")

    def finish_export(self, export_id: str, state: str) -> bool:
        if state not in ("delivered", "skipped", "unknown", "failed"):
            raise ValueError("Invalid terminal export state")
        with self._transaction(write=True) as db:
            return db.execute(
                "UPDATE memory_exports SET state=? WHERE id=? AND state='in_flight'",
                (state, export_id),
            ).rowcount == 1

    def unknown_exports(self) -> list[str]:
        with self._transaction() as db:
            return [r[0] for r in db.execute(
                """SELECT id FROM memory_exports WHERE state='unknown'
                   AND NOT (SELECT memory_paused FROM deployment) ORDER BY rowid"""
            )]

    def reconcile_export(self, export_id: str, state: str) -> bool:
        if state not in ("delivered", "skipped", "failed"):
            raise ValueError("Invalid receipt state")
        with self._transaction(write=True) as db:
            return db.execute(
                "UPDATE memory_exports SET state=? WHERE id=? AND state='unknown'",
                (state, export_id),
            ).rowcount == 1

    def events(self, after: int) -> list[dict]:
        return self.event_page(after)[0]

    def event_page(self, after: int) -> tuple[list[dict], str | None]:
        """Pair the cursor with the live attempt at the same SQLite snapshot."""
        with self._transaction() as db:
            low = db.execute("SELECT MIN(id) FROM events").fetchone()[0] or 1
            high = db.execute("SELECT MAX(id) FROM events").fetchone()[0] or 0
            if after < 0 or after > high:
                raise InvalidCursor
            if after < low - 1:
                raise CursorExpired
            result = []
            for event in db.execute(
                """SELECT id,kind,turn_id,message_id,attempt_id,ref FROM events
                   WHERE id>? ORDER BY id LIMIT 100""", (after,)
            ):
                event_id, kind, turn_id, message_id, attempt_id, ref = event
                if message_id:
                    data = dict(db.execute(
                        f"SELECT {_MESSAGE},deleted FROM messages WHERE id=?", (message_id,)
                    ).fetchone())
                    if data.pop("deleted"):
                        kind = "message.deleted"
                        data = {key: data[key] for key in ("id", "seq", "turn_id", "version")}
                    else:
                        media.decorate(db, data)
                elif ref and kind in ("ask", "ask.updated"):
                    data = asks.view(asks.get(db, ref))
                elif ref and kind in ("tool.started", "tool.finished"):
                    row = db.execute(tools.ACTIVITY_SELECT + " WHERE c.action_key=?", (ref,)).fetchone()
                    data = {"turn_id": turn_id, "attempt_id": row["generation_id"],
                            **tools.activity_row(row, started=kind == "tool.started")}
                else:
                    data = {"turn_id": turn_id, "attempt_id": attempt_id}
                    if kind == "turn.completed":
                        data["message_id"] = self._turn(db, turn_id)["message_id"]
                result.append({"id": event_id, "event": kind, "data": data})
            running = db.execute("SELECT attempt_id FROM turns WHERE state='running'").fetchone()
            return result, running[0] if running else None
