"""Versioned replies and per-turn erasure. Called inside Store transactions."""

import time
from uuid import uuid4

from . import initiative


SCHEMA = """
BEGIN IMMEDIATE;
ALTER TABLE deployment ADD COLUMN edits INTEGER NOT NULL DEFAULT 0;
ALTER TABLE deployment ADD COLUMN memory_paused INTEGER NOT NULL DEFAULT 0;
ALTER TABLE turns ADD COLUMN memory_disabled INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE messages ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0;
ALTER TABLE events ADD COLUMN message_id TEXT REFERENCES messages(id);
ALTER TABLE events ADD COLUMN attempt_id TEXT;
UPDATE events SET message_id=(SELECT id FROM messages WHERE event_id=events.id)
    WHERE kind='message.created';
UPDATE events SET attempt_id=(SELECT attempt_id FROM turns WHERE id=events.turn_id)
    WHERE kind LIKE 'turn.%';
CREATE TABLE answer_history (
    turn_id TEXT NOT NULL REFERENCES turns(id),
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    PRIMARY KEY (turn_id,version)
);
CREATE TABLE regenerations (
    attempt_id TEXT PRIMARY KEY NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    binding TEXT NOT NULL,
    request_id TEXT NOT NULL,
    base_version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'queued','running','completed','cancelled','interrupted','failed'
    )),
    UNIQUE(turn_id,binding,request_id)
);
ALTER TABLE memory_exports ADD COLUMN answer_version INTEGER NOT NULL DEFAULT 1;
CREATE INDEX exports_in_flight ON memory_exports(id) WHERE state='in_flight';
CREATE VIEW export_status AS
    SELECT e.id,e.turn_id,e.due_at,e.state,e.answer_version AS version,
        (e.state IN ('delivered','unknown','in_flight')
         AND (a.deleted OR e.answer_version != a.version)) AS needs_review
    FROM memory_exports e JOIN messages a ON a.turn_id=e.turn_id AND a.role='assistant';
CREATE VIEW ready_exports AS
    SELECT e.* FROM memory_exports e JOIN turns t ON e.turn_id=t.id
    JOIN messages a ON a.turn_id=t.id AND a.role='assistant'
    WHERE e.state='pending' AND t.state='completed' AND t.memory_disabled=0
        AND a.deleted=0 AND a.version=e.answer_version;
PRAGMA user_version=3;
COMMIT;
"""


def replace_answer(db, turn_id, content, delay):
    """Copy the previous reply, advance the same bubble, rotate unsent intent."""
    db.execute(
        """INSERT INTO answer_history(turn_id,version,content)
           SELECT turn_id,version,content FROM messages
           WHERE turn_id=? AND role='assistant' AND deleted=0""", (turn_id,)
    )
    answer = db.execute(
        """UPDATE messages SET content=?,version=version+1
           WHERE turn_id=? AND role='assistant' AND deleted=0 RETURNING id,version""",
        (content, turn_id),
    ).fetchone()
    db.execute("UPDATE deployment SET edits=edits+1")
    initiative.invalidate(db, "edited")
    # Never revive a withdrawn intent, or re-submit a pair already sent to Ombre.
    db.execute(
        """UPDATE memory_exports SET id=?,answer_version=?,due_at=COALESCE(?,due_at)
           WHERE turn_id=? AND state='pending'""",
        (uuid4().hex, answer["version"], None if delay is None else time.time() + delay, turn_id),
    )
    return answer["id"]


def erase_turn(db, turn_id):
    # Keep IDs for quotes, idempotency, billing and cursor replay. Drop all texts.
    db.execute("DELETE FROM answer_history WHERE turn_id=?", (turn_id,))
    db.execute(
        """UPDATE messages SET content='',deleted=1,version=version+1
           WHERE turn_id=?""", (turn_id,)
    )
    db.execute("UPDATE deployment SET edits=edits+1")
    db.execute(
        "UPDATE memory_exports SET state='skipped' WHERE turn_id=? AND state='pending'",
        (turn_id,),
    )
    return db.execute(
        "SELECT id,seq,version FROM messages WHERE turn_id=? ORDER BY seq", (turn_id,)
    ).fetchall()
