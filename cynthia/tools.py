"""Closed, versioned contract for isolated tools."""

from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .privacy import sensitive

REVISION = "read-v1"
WRITE_REVISION = "sandbox-note-v1"
WEATHER = "mcp.weather.forecast"
CALENDAR = "mcp.calendar.list"
NAMES = (CALENDAR, WEATHER)
NOTE = "lab.notes.create"
ASK = "core.ask_user"  # Handled inside Core: never in the Gateway catalog, never dispatched.
ASK_REVISION = "+ask-v1"
MAX_CALLS = 2
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,128}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Forecast(Strict):
    city: str = Field(pattern=r"^[\p{Han}a-zA-Z][\p{Han}a-zA-Z -]{0,39}$")


class Calendar(Strict):
    day: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

    @model_validator(mode="after")
    def valid_day(self):
        date.fromisoformat(self.day)
        return self


class Note(Strict):
    notebook: Literal["sandbox"]
    text: str = Field(min_length=1, max_length=300, pattern=r"\S")

    @model_validator(mode="after")
    def visible_text(self):
        if not self.text.isprintable() or sensitive(self.text):
            raise ValueError("Invalid sandbox note")
        return self


class Ask(Strict):
    question: str = Field(min_length=1, max_length=200)
    options: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(min_length=2, max_length=4)

    @model_validator(mode="after")
    def visible(self):
        options = [o.strip() for o in self.options]
        if (not self.question.strip() or not all(options) or len(set(options)) != len(options)
                or any(sensitive(t) for t in (self.question, *options))):
            raise ValueError("Invalid question card")
        return self


SCHEMAS = {WEATHER: Forecast, CALENDAR: Calendar, NOTE: Note, ASK: Ask}


def revision(names):
    rest = [n for n in names if n != ASK]
    base = WRITE_REVISION if NOTE in rest else REVISION if rest else "none-v1"
    return base + ASK_REVISION if ASK in names else base


LABELS = {WEATHER: "查天气", CALENDAR: "看日程", NOTE: "写便签", "core.ask_user": "提问"}

ACTIVITY_SCHEMA = """
CREATE UNIQUE INDEX IF NOT EXISTS tool_seq ON tool_calls(seq);
UPDATE tool_calls SET seq=rowid WHERE seq IS NULL
"""
ACTIVITY_COLUMNS = [("events", "ref", "TEXT"), ("tool_calls", "finished_at", "TEXT"),
                    ("tool_calls", "seq", "INTEGER")]
_STATUS = {"in_flight": "started", "completed": "succeeded", "failed": "failed", "unknown": "unknown"}


def label(name):
    return LABELS.get(name, "使用工具")


def activity_row(row, *, started=False):
    """Public view of one call: no arguments, results, audit or action keys."""
    duration = row["duration_ms"]
    return {"tool_id": row["seq"], "name": row["name"], "label": label(row["name"]),
            "status": "started" if started else _STATUS[row["state"]],
            "started_at": row["created_at"],
            "duration_ms": None if started or duration is None else max(0, round(duration))}


ACTIVITY_SELECT = """SELECT c.seq,c.name,c.state,c.created_at,c.finished_at,c.generation_id,c.action_key,
    (julianday(c.finished_at)-julianday(c.created_at))*86400000.0 AS duration_ms FROM tool_calls c"""


def risk(name):
    return "write" if name == NOTE else "local" if name == ASK else "readonly"


class ToolRequest(Strict):
    attempt_id: Identifier
    call_id: Identifier
    name: str
    args: dict[str, str | list[str]]

    @model_validator(mode="after")
    def valid_args(self):
        if self.name not in SCHEMAS:
            raise ValueError("Tool disabled")
        SCHEMAS[self.name].model_validate(self.args)
        return self


class ToolCall(ToolRequest):
    run_id: Identifier
    action_key: Identifier
    toolset_revision: Literal["read-v1", "sandbox-note-v1", "read-v1+ask-v1", "sandbox-note-v1+ask-v1"]
    deadline: int
    approval_id: Identifier | None = None

    @model_validator(mode="after")
    def approval_required(self):
        if self.name == ASK:
            raise ValueError("Core answers questions locally")
        if (self.name == NOTE) != (self.approval_id is not None):
            raise ValueError("Invalid approval binding")
        return self


class Audit(Strict):
    action_key: Identifier
    audit_id: Identifier
    status: Literal["completed", "failed"]


class Result(Audit):
    status: Literal["completed"]
    result: str = Field(min_length=1, max_length=4096, pattern=r"\S")

    @model_validator(mode="after")
    def safe(self):
        if sensitive(self.result):
            raise ValueError("Sensitive tool result")
        return self


def continuation(payload: dict, text: str, tool: ToolRequest, result: str, attempt: str):
    """Keep the frozen prefix and complete tool pair out of public chat history."""
    blocks = [{"type": "text", "text": text}] if text else []
    blocks.append({"type": "tool_use", "id": tool.call_id, "name": tool.name, "input": tool.args})
    messages = [*payload["messages"], {"role": "assistant", "content": blocks},
                {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": tool.call_id, "content": result}
                ]}]
    return {**payload, "attempt_id": attempt, "messages": messages}
