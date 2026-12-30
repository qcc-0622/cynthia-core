"""Bounded history and model budgets. All model inputs preserve the current message."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import NamedTuple

from .privacy import sensitive

RECENT_PAIRS = 12
RECENT_CHARS = 24000
EXCERPT_PAIRS = 8


class ContextOverflow(ValueError):
    """The current message and fixed instructions cannot fit even without history."""


def estimate(text: str) -> int:
    # Offline fallback for byte-based tokenizers. Actual provider accounting is separate.
    return len(text.encode("utf-8"))


@dataclass(frozen=True)
class Window:
    limit: int = 131072
    output: int = 2048
    count: Callable[[str], int] = estimate

    def __post_init__(self):
        if (type(self.output) is not int or type(self.limit) is not int
                or not 0 < self.output < self.limit or not callable(self.count)):
            raise ValueError("Invalid context or output allowance")

    def remaining(self, payload: dict) -> int:
        body = {k: payload[k] for k in ("system", "messages")}
        # Estimate decoded image cost independently from base64 transport bytes.
        images = 0
        def measure(m):
            nonlocal images
            if not isinstance(m.get("content"), list):
                return m
            text = [b for b in m["content"] if b.get("type") != "image"]
            images += len(m["content"]) - len(text)
            return dict(m, content=text)
        body["messages"] = [measure(m) for m in body["messages"]]
        size = self.count(json.dumps(body, ensure_ascii=False, separators=(",", ":")))
        if type(size) is not int or size < 1:
            raise ValueError("Invalid input estimate")
        return self.limit - self.output - size - images * 4096


class Pair(NamedTuple):
    prompt: str
    answer: str
    seq: int

    def messages(self):
        return [{"role": "user", "content": self.prompt},
                {"role": "assistant", "content": self.answer}]


def snippet(text):
    return text if len(text) <= 96 else text[:64] + "…" + text[-31:]


def excerpts(pairs):
    if not pairs:
        return None
    lines = [f"用户：{snippet(p.prompt)}\n助手：{snippet(p.answer)}"
             for p in pairs[-EXCERPT_PAIRS:]]
    return {"through_seq": pairs[-1].seq, "text": "\n".join(lines)}


def history(db, ordinal):
    """Read a bounded tail. Assistant seq follows execution order even for queued inputs."""
    rows = db.execute(
        """SELECT u.content,a.content,a.seq FROM turns t
           JOIN messages u ON u.turn_id=t.id AND u.role='user'
           JOIN messages a ON a.turn_id=t.id AND a.role='assistant'
           WHERE t.ordinal<? AND t.state='completed' AND u.deleted=0 AND a.deleted=0
           ORDER BY t.ordinal DESC LIMIT ?""", (ordinal, RECENT_PAIRS + EXCERPT_PAIRS),
    )
    recent, older = [], []
    remaining = RECENT_CHARS
    for pair in map(Pair._make, rows):
        size = len(pair.prompt) + len(pair.answer)
        if not older and len(recent) < RECENT_PAIRS and size <= remaining:
            recent.append(pair)
            remaining -= size
        else:
            older.append(pair)
            if len(older) == EXCERPT_PAIRS:
                break
    return recent[::-1], older[::-1]


def summary_batch(db, after, through, limit):
    """Fold only whole selected exchanges. Bound both reads and work after invalidation."""
    rows = db.execute(
        """SELECT u.content,a.content,a.seq FROM messages a
           JOIN turns t ON t.id=a.turn_id
           JOIN messages u ON u.turn_id=t.id AND u.role='user'
           WHERE a.seq>? AND a.seq<=? AND a.role='assistant' AND a.deleted=0
           AND u.deleted=0 AND t.state='completed' AND t.memory_disabled=0 ORDER BY a.seq LIMIT ?""",
        (after, through, limit),
    )
    return [Pair(prompt, answer, seq) for prompt, answer, seq in rows
            if not sensitive(prompt) and not sensitive(answer)]


SCHEMA = """
BEGIN IMMEDIATE;
ALTER TABLE turns ADD COLUMN error_code TEXT;
ALTER TABLE usage ADD COLUMN purpose TEXT NOT NULL DEFAULT 'chat'
    CHECK(purpose IN ('chat','summary'));
ALTER TABLE usage ADD COLUMN first_delta_ms INTEGER;
CREATE VIEW usage_details AS
    SELECT rowid AS position,*,state AS billing,
           1.0 * cache_read / NULLIF(input + cache_write + cache_read, 0) AS cache_ratio
    FROM usage;
CREATE TABLE rolling_summary (
    id INTEGER PRIMARY KEY CHECK(id=1),
    model_ref TEXT NOT NULL,
    through_seq INTEGER NOT NULL REFERENCES messages(seq),
    text TEXT NOT NULL
);
CREATE TRIGGER invalidate_summary AFTER UPDATE OF version ON messages
WHEN OLD.role='assistant' AND NEW.version!=OLD.version
BEGIN
    DELETE FROM rolling_summary WHERE through_seq>=OLD.seq;
END;
PRAGMA user_version=4;
COMMIT;
"""
