"""Single-choice question cards. Called inside Store transactions."""

import json
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

SCHEMA = """
CREATE TABLE IF NOT EXISTS asks (
    id TEXT PRIMARY KEY NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    message_id TEXT NOT NULL REFERENCES messages(id),
    version INTEGER NOT NULL,
    attempt_id TEXT NOT NULL,
    question TEXT NOT NULL,
    options TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('open','answered','dismissed','void')),
    choice INTEGER,
    answer_turn_id TEXT REFERENCES turns(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_ask ON asks(state) WHERE state='open'
"""
COLUMNS = []
LETTERS = "ABCD"


class AskClosed(Exception):
    pass


class InvalidChoice(ValueError):
    pass


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ask_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    choice: int | None = Field(default=None, ge=0, le=3)


def view(row) -> dict:
    return {"turn_id": row["turn_id"], "attempt_id": row["attempt_id"], "ask_id": row["id"],
            "message_id": row["message_id"], "question": row["question"],
            "options": json.loads(row["options"]), "state": row["state"], "choice": row["choice"]}


def get(db, ask_id):
    return db.execute("SELECT * FROM asks WHERE id=?", (ask_id,)).fetchone()


def open_card(db) -> dict | None:
    row = db.execute("SELECT * FROM asks WHERE state='open'").fetchone()
    return view(row) if row else None


def for_message(db, message_id, version) -> dict | None:
    row = db.execute("SELECT * FROM asks WHERE message_id=? AND version=? ORDER BY rowid DESC LIMIT 1",
                     (message_id, version)).fetchone()
    if not row:
        return None
    item = view(row)
    return {k: item[k] for k in ("ask_id", "question", "options", "state", "choice")}


def create(db, event, turn_id, message_id, attempt_id, question, options) -> str:
    void(db, event)
    ask_id = uuid4().hex
    version = db.execute("SELECT version FROM messages WHERE id=?", (message_id,)).fetchone()[0]
    db.execute("""INSERT INTO asks(id,turn_id,message_id,version,attempt_id,question,options,state)
                  VALUES (?,?,?,?,?,?,?,'open')""",
               (ask_id, turn_id, message_id, version, attempt_id, question,
                json.dumps(options, ensure_ascii=False)))
    event("ask", turn_id, ref=ask_id)
    return ask_id


def void(db, event, turn_id=None, *, erase=False):
    """Close open cards (or every card of an erased turn) and drop erased texts."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='asks'").fetchone():
        return  # Only while an older schema is being upgraded.
    if turn_id is None:
        rows = db.execute("UPDATE asks SET state='void' WHERE state='open' RETURNING id,turn_id").fetchall()
    else:
        rows = db.execute(
            f"""UPDATE asks SET state=CASE WHEN state='open' THEN 'void' ELSE state END
                {",question='',options='[]'" if erase else ""}
                WHERE turn_id=? AND (state='open' OR ?) RETURNING id,turn_id""", (turn_id, erase)).fetchall()
    for ask_id, owner in rows:
        event("ask.updated", owner, ref=ask_id)


def answer(db, event, reply: Answer, answer_turn_id):
    row = get(db, reply.ask_id)
    if not row:
        from .store import NotFound
        raise NotFound
    if row["state"] != "open" or (reply.choice is not None and reply.choice >= len(json.loads(row["options"]))):
        raise AskClosed if row["state"] != "open" else InvalidChoice
    db.execute("UPDATE asks SET state='answered',choice=?,answer_turn_id=? WHERE id=?",
               (reply.choice, answer_turn_id, reply.ask_id))
    event("ask.updated", row["turn_id"], ref=reply.ask_id)


def dismiss(db, event, ask_id) -> dict:
    row = get(db, ask_id)
    if not row:
        from .store import NotFound
        raise NotFound
    if row["state"] == "open":
        db.execute("UPDATE asks SET state='dismissed' WHERE id=?", (ask_id,))
        event("ask.updated", row["turn_id"], ref=ask_id)
    elif row["state"] != "dismissed":
        raise AskClosed
    return {"ask_id": ask_id, "state": "dismissed"}


def _card(row):
    options = json.loads(row["options"])
    lines = "\n".join(f"{LETTERS[i]}. {o}" for i, o in enumerate(options))
    return f"【你刚才问】{row['question']}\n选项：\n{lines}"


def prompt_block(db, turn_id) -> str | None:
    """Tell the model which card this message answers, or that the owner skipped it."""
    row = db.execute("SELECT * FROM asks WHERE answer_turn_id=?", (turn_id,)).fetchone()
    if row:
        options = json.loads(row["options"])
        if row["choice"] is None:
            return _card(row) + "\n主人没有选选项，用自己的话回答了，见下方消息。"
        return _card(row) + f"\n主人选了 {LETTERS[row['choice']]}（{options[row['choice']]}）。"
    # A dismissed card on the reply right before this message.
    row = db.execute(
        """SELECT a.* FROM asks a JOIN messages m ON m.id=a.message_id AND m.version=a.version
           WHERE a.state='dismissed' AND m.deleted=0 AND m.seq=(
               SELECT MAX(seq) FROM messages WHERE role='assistant' AND deleted=0
               AND seq<(SELECT seq FROM messages WHERE turn_id=? AND role='user'))""", (turn_id,)).fetchone()
    if row:
        return _card(row) + "\n主人看到了这个问题，但关掉了卡片，没有回答。不要追问同一个问题。"
    return None
