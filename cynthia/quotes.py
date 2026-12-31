"""Sentence quotes. Offsets are UTF-16 code units, the native String index on Android."""

import re
import time
import unicodedata
from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    message_id TEXT NOT NULL REFERENCES messages(id),
    version INTEGER NOT NULL,
    source_message_id TEXT NOT NULL REFERENCES messages(id),
    text TEXT NOT NULL,
    start16 INTEGER NOT NULL CHECK(start16>=0),
    end16 INTEGER NOT NULL CHECK(end16>start16),
    PRIMARY KEY(message_id,version)
)
"""
COLUMNS = []

PROMPT_CHARS = 300
SCOPE = 10
BUFFER_CHARS = 200
BUFFER_SECONDS = 1.5
OPEN, CLOSE = "<quote>", "</quote>"
GUIDANCE = ("【回复格式提示】若只回应这条长消息里的某一句，可在回复开头写一次 <quote>逐字照抄的原句</quote>，"
            "再换行写正文。其他情况不用。")
GUIDE_FROM = 40  # Shorter inputs never need a sentence quote.
_TAG = re.compile(r"</?quote>")


class QuoteMismatch(ValueError):
    pass


class Quote(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_message_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    text: str = Field(min_length=1, max_length=4096)
    start: int = Field(ge=0, le=2**31)
    end: int = Field(ge=1, le=2**31)

    @field_validator("text")
    @classmethod
    def visible(cls, value):
        if not value.strip():
            raise ValueError("Empty quote")
        value.encode("utf-8")
        return value

    @model_validator(mode="after")
    def ordered(self):
        if self.end <= self.start:
            raise ValueError("Empty range")
        return self


def u16(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def slice16(text: str, start: int, end: int) -> str | None:
    raw = text.encode("utf-16-le")
    if end * 2 > len(raw):
        return None
    try:
        return raw[start * 2:end * 2].decode("utf-16-le")
    except UnicodeDecodeError:
        return None  # The range splits a surrogate pair.


def occurrences(content: str, text: str):
    index = content.find(text)
    while index >= 0:
        yield index
        index = content.find(text, index + 1)


def validate(db, quote: Quote) -> dict:
    """Keep exact offsets, correct them to the nearest real occurrence, or reject."""
    row = db.execute("SELECT content FROM messages WHERE id=? AND deleted=0",
                     (quote.source_message_id,)).fetchone()
    if not row:
        from .store import NotFound
        raise NotFound
    content = row[0]
    start, end = quote.start, quote.end
    if slice16(content, start, end) != quote.text:
        found = [u16(content[:i]) for i in occurrences(content, quote.text)]
        if not found:
            raise QuoteMismatch
        start = min(found, key=lambda offset: (abs(offset - quote.start), offset))
        end = start + u16(quote.text)
    return {"source_message_id": quote.source_message_id, "text": quote.text, "start": start, "end": end}


def save(db, message_id, version, quote):
    if quote:
        db.execute("INSERT OR REPLACE INTO quotes VALUES (?,?,?,?,?,?)",
                   (message_id, version, quote["source_message_id"], quote["text"],
                    quote["start"], quote["end"]))


def load(db, message_id, version) -> dict | None:
    row = db.execute(
        """SELECT q.source_message_id,q.text,q.start16 AS start,q.end16 AS "end",
                  s.role AS source_role,s.deleted AS source_deleted
           FROM quotes q JOIN messages s ON s.id=q.source_message_id
           WHERE q.message_id=? AND q.version=?""", (message_id, version)).fetchone()
    if not row:
        return None
    result = dict(row)
    result["source_deleted"] = bool(result["source_deleted"])
    return result


def stored(quote: dict | None) -> dict | None:
    return {k: quote[k] for k in ("source_message_id", "text", "start", "end")} if quote else None


def prompt_block(db, turn_id) -> str | None:
    row = db.execute(
        """SELECT q.text,s.role FROM messages m JOIN quotes q ON q.message_id=m.id AND q.version=m.version
           JOIN messages s ON s.id=q.source_message_id
           WHERE m.turn_id=? AND m.role='user'""", (turn_id,)).fetchone()
    if not row:
        return None
    text = row[0] if len(row[0]) <= PROMPT_CHARS else row[0][:PROMPT_CHARS] + "…"
    who = "你" if row[1] == "assistant" else "用户自己"
    return f"【用户引用了{who}之前说的一段话，仅作参考】\n「{text}」"


def scope(db, turn_id) -> list[tuple[str, str]]:
    """Newest first: the current input and earlier user messages after the rolling summary."""
    return [tuple(row) for row in db.execute(
        """SELECT id,content FROM messages WHERE role='user' AND deleted=0
           AND seq<=(SELECT seq FROM messages WHERE turn_id=? AND role='user')
           AND seq>COALESCE((SELECT through_seq FROM rolling_summary),0)
           ORDER BY seq DESC LIMIT ?""", (turn_id, SCOPE))]


def strip_tags(text: str) -> str:
    return _TAG.sub("", text)


def _normalized(text: str):
    chars, positions = [], []
    for index, char in enumerate(text):
        for folded in unicodedata.normalize("NFKC", char).casefold():
            category = unicodedata.category(folded)
            if folded.isspace() or category[0] in ("P", "Z", "C"):
                continue
            chars.append(folded)
            positions.append(index)
    return "".join(chars), positions


def match(candidates: list[tuple[str, str]], claimed: str) -> dict | None:
    """Verify model text against real user messages; return the real substring."""
    claimed = claimed.strip()
    needle, _ = _normalized(claimed)
    if len(needle) < 2:
        return None
    for message_id, content in candidates:
        index = content.find(claimed)
        if index >= 0:
            start, end = index, index + len(claimed)
            break
        haystack, positions = _normalized(content)
        index = haystack.find(needle)
        if index >= 0:
            start, end = positions[index], positions[index + len(needle) - 1] + 1
            break
    else:
        return None
    text = content[start:end]
    return {"source_message_id": message_id, "text": text,
            "start": u16(content[:start]), "end": u16(content[:start]) + u16(text)}


class QuoteFilter:
    """Hold back only the opening of a reply that looks like a quote tag."""

    def __init__(self, candidates, emit: Callable[[str], None], found: Callable[[dict], None],
                 clock=time.monotonic):
        self.candidates, self.emit, self.found, self.clock = candidates, emit, found, clock
        self.buffer, self.state, self.since = "", "start", None
        self.newline = False  # Drop one line break after a closed tag, even in the next chunk.

    def feed(self, chunk: str):
        if not chunk:
            return
        if self.state == "pass":
            if self.newline:
                chunk = chunk.removeprefix("\r\n").removeprefix("\n")
                self.newline = False
            if chunk:
                self.emit(chunk)
            return
        if self.since is None:
            self.since = self.clock()
        self.buffer += chunk
        head = self.buffer.lstrip()
        if self.state == "start":
            if head.startswith(OPEN):
                self.state = "tag"
            elif not OPEN.startswith(head):
                return self._release(self.buffer)
        if self.state == "tag":
            close = head.find(CLOSE)
            if close >= 0:
                quote = match(self.candidates, head[len(OPEN):close])
                if quote:
                    self.found(quote)
                rest = head[close + len(CLOSE):]
                self.state, self.buffer, self.newline = "pass", "", True
                return self.feed(rest)
        if len(self.buffer) > BUFFER_CHARS or self.clock() - self.since > BUFFER_SECONDS:
            self.close()

    def close(self):
        if self.state == "pass":
            return
        head = self.buffer.lstrip()
        self._release(head[len(OPEN):] if head.startswith(OPEN) else self.buffer)

    def _release(self, text):
        self.state, self.buffer = "pass", ""
        if text:
            self.emit(text)
