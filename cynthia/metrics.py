"""Per-answer provenance for the chat header. No historical usage aggregation."""

import json
from dataclasses import dataclass


SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE answer_metrics (
    turn_id TEXT NOT NULL REFERENCES turns(id),
    version INTEGER NOT NULL,
    attempt_id TEXT NOT NULL REFERENCES usage(attempt_id),
    elapsed_ms REAL NOT NULL CHECK(elapsed_ms>=0),
    window_limit INTEGER NOT NULL,
    PRIMARY KEY (turn_id,version)
);
CREATE INDEX latest_reply ON messages(seq DESC) WHERE role='assistant' AND deleted=0;
PRAGMA user_version=9;
COMMIT;
"""


@dataclass(frozen=True)
class Sample:
    attempt_id: str
    elapsed_ms: float
    window_limit: int
    note: str = ""


def record(db, turn_id, sample):
    """The reply, its version, and its final inference commit together."""
    result = db.execute(
        """INSERT INTO answer_metrics
           SELECT m.turn_id,m.version,u.attempt_id,?,? FROM messages m
           JOIN usage u ON u.turn_id=m.turn_id AND u.attempt_id=?
           WHERE m.turn_id=? AND m.role='assistant' AND m.deleted=0
           AND u.purpose='chat' AND u.state='settled' AND (u.stop='end_turn' OR (u.stop='tool_use'
               AND EXISTS (SELECT 1 FROM tool_calls c WHERE c.attempt_id=u.attempt_id AND c.name='core.ask_user')))""",
        (sample.elapsed_ms, sample.window_limit, sample.attempt_id, turn_id))
    if result.rowcount != 1:
        raise ValueError("Missing final chat receipt")


def reselect(db, turn_id, target):
    db.execute(
        """INSERT INTO answer_metrics
           SELECT a.turn_id,m.version,a.attempt_id,a.elapsed_ms,a.window_limit
           FROM answer_metrics a JOIN messages m ON m.turn_id=a.turn_id AND m.role='assistant'
           WHERE a.turn_id=? AND a.version=?""", (turn_id, target))


def latest(db):
    # Find the bubble BEFORE joining the ledger. Never put an earlier bill under
    # a newer answer with unknown provenance (e.g. imported or pre-v9 history).
    last = db.execute("""SELECT turn_id FROM messages WHERE role='assistant' AND deleted=0
                         AND source NOT IN ('initiative:cynthia','initiative:telegram','initiative:qq','initiative:wechat')
                         ORDER BY seq DESC LIMIT 1""").fetchone()
    return selected(db, last["turn_id"]) if last else None


def selected(db, turn_id):
    row = db.execute(
        """SELECT m.id AS message_id,m.version,a.elapsed_ms,a.window_limit,u.*
           FROM messages m JOIN answer_metrics a USING(turn_id,version)
           JOIN usage u ON u.attempt_id=a.attempt_id
           WHERE m.turn_id=? AND m.role='assistant' AND m.deleted=0""", (turn_id,)
    ).fetchone()
    if not row:
        return None
    # A pooled receipt sums retries for billing. Only its last upstream
    # request contributed the selected answer's context.
    charges = json.loads(row["charges"]) if row["charges"] else []
    final = charges[-1] if charges else row
    total = final["input"] + final["cache_read"] + final["cache_write"]
    elapsed = row["elapsed_ms"]
    return {
        "message_id": row["message_id"], "turn_id": row["turn_id"], "version": row["version"],
        "attempt_id": row["attempt_id"], "model": row["model"], "upstream": row["upstream"],
        "input": total, "uncached_input": final["input"], "output": final["output"],
        "cache_read": final["cache_read"], "cache_write": final["cache_write"],
        "cache_ratio": final["cache_read"] / total if total else None,
        "window_limit": row["window_limit"], "context_ratio": total / row["window_limit"],
        "first_delta_ms": row["first_delta_ms"], "elapsed_ms": round(elapsed, 3),
        "input_tok_s": None, "output_tok_s": round(final["output"] * 1000 / elapsed, 2) if elapsed else None,
        "unit": final["unit"], "amount_micros": final["amount_micros"],
    }
