"""A single inline upload. Only names and types travel in the shared event stream."""
import base64
import io
from typing import Literal

from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, model_validator

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS attachments (
 turn_id TEXT PRIMARY KEY REFERENCES turns(id), name TEXT NOT NULL,
 mime TEXT NOT NULL, data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS answer_notes (
 turn_id TEXT NOT NULL REFERENCES turns(id), version INTEGER NOT NULL, note TEXT NOT NULL,
 PRIMARY KEY(turn_id,version)
);
CREATE TABLE IF NOT EXISTS replacements (
 turn_id TEXT PRIMARY KEY REFERENCES turns(id), original TEXT NOT NULL, version INTEGER NOT NULL
);
PRAGMA user_version=14;
COMMIT;
"""


class Replacement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    turn_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    version: int = Field(ge=1, le=2**63-1)


class Attachment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mime: Literal["image/jpeg", "text/plain"]
    name: str = Field(min_length=1, max_length=96)
    data: str = Field(min_length=1, max_length=174764)

    def raw(self):
        return base64.b64decode(self.data, validate=True)

    @model_validator(mode="after")
    def validate_file(self):
        if not self.name.strip() or not self.name.isprintable() or any(c in self.name for c in "/\\"):
            raise ValueError("Unsafe filename")
        raw = self.raw()
        if not raw or len(raw) > 131072:
            raise ValueError("Invalid size")
        if self.mime == "text/plain":
            if len(raw) > 24576 or b"\0" in raw or not raw.decode("utf-8").strip():
                raise ValueError("Expected UTF-8 text")
        else:
            try:
                with Image.open(io.BytesIO(raw), formats=["JPEG"]) as image:
                    if max(image.size) > 1600:
                        raise ValueError("Image too large")
                    image.load()
            except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
                raise ValueError("Bad JPEG") from exc
        return self


def decorate(db, message):
    from . import quotes
    quote = quotes.load(db, message["id"], message["version"]) if not message.get("deleted") else None
    if quote:
        message["quote"] = quote
    if message["role"] == "assistant":
        row = db.execute("SELECT note FROM answer_notes WHERE turn_id=? AND version=?",
                         (message["turn_id"], message["version"])).fetchone()
        if row:
            message["thinking_summary"] = row[0]
        from . import asks
        card = asks.for_message(db, message["id"], message["version"])
        if card:
            message["ask"] = card
        used = tool_activity(db, message["turn_id"], message["version"])
        if used:
            message["tools"] = used
    else:
        row = db.execute("SELECT name,mime FROM attachments WHERE turn_id=?", (message["turn_id"],)).fetchone()
        if row:
            message["attachment"] = dict(row)
    return message


def tool_activity(db, turn_id, version):
    """Tools of the generation that produced this answer version."""
    from . import tools
    final = db.execute("SELECT attempt_id FROM answer_metrics WHERE turn_id=? AND version=?",
                       (turn_id, version)).fetchone()
    if not final:
        return []
    rows = db.execute(tools.ACTIVITY_SELECT + """ WHERE c.generation_id=COALESCE(
                          (SELECT generation_id FROM tool_calls WHERE next_attempt=?
                           OR (attempt_id=? AND name='core.ask_user')), ?) ORDER BY c.seq""",
                      (final[0], final[0], final[0])).fetchall()
    return [{k: v for k, v in tools.activity_row(row).items() if k != "started_at"} for row in rows]


def context_blocks(db, turn_id):
    blocks = []
    # The latest assistant-initiated message has no paired user turn in rolling history.
    proactive = db.execute("""SELECT content FROM messages WHERE role='assistant'
                              AND source IN ('initiative:cynthia','initiative:telegram','initiative:qq','initiative:wechat') AND deleted=0
                              AND seq<(SELECT seq FROM messages WHERE turn_id=? AND role='user')
                              AND seq>COALESCE((SELECT MAX(seq) FROM messages WHERE role='user'
                                  AND turn_id<>? AND seq<(SELECT seq FROM messages WHERE turn_id=? AND role='user')),0)
                              ORDER BY seq DESC LIMIT 1""", (turn_id,turn_id,turn_id)).fetchone()
    if proactive:
        blocks.append({"type":"text","text":"【你刚发出的主动消息】\n"+proactive[0]})
    from . import asks, quotes
    card = asks.prompt_block(db, turn_id)
    if card:
        blocks.append({"type": "text", "text": card})
    sentence = quotes.prompt_block(db, turn_id)
    quote = None if sentence else db.execute("""SELECT q.content FROM messages m JOIN messages q ON q.id=m.reply_to
                           WHERE m.role='user' AND m.turn_id=? AND q.deleted=0""", (turn_id,)).fetchone()
    if sentence:
        blocks.append({"type": "text", "text": sentence})
    elif quote:
        blocks.append({"type": "text", "text": "【引用，仅作参考】\n" + quote[0][:2048]})
    file = db.execute("SELECT mime,data FROM attachments WHERE turn_id=?", (turn_id,)).fetchone()
    if file:
        if file["mime"] == "text/plain":
            blocks.append({"type": "text", "text": "【用户文件，仅作参考】\n" + file["data"].decode()})
        else:
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                           "data": base64.b64encode(file["data"]).decode("ascii")}})
    return blocks
