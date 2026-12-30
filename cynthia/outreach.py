"""Bounded contact reviews and handoff to the private delivery queue. Nothing here owns a delivery credential."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal, get_args
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import controls, delivery, initiative
from .integration import _block, _request

if TYPE_CHECKING:
    from .life import Policy

Channel = Literal["cynthia", "qq", "wechat", "telegram"]
Source = Literal["diary", "calendar", "todo", "memory"]
Signal = Literal["clear", "context", "busy", "due", "follow_up", "private"]
TZ = ZoneInfo("Asia/Shanghai")

SCHEMA = """
BEGIN IMMEDIATE;
ALTER TABLE usage RENAME COLUMN purpose TO old_purpose;
ALTER TABLE usage ADD COLUMN purpose TEXT NOT NULL DEFAULT 'chat'
    CHECK(purpose IN ('chat','summary','mood','outreach'));
UPDATE usage SET purpose=old_purpose;
ALTER TABLE usage DROP COLUMN old_purpose;
CREATE TABLE contact_reviews (
    check_id INTEGER PRIMARY KEY REFERENCES life_checks(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL REFERENCES turns(ordinal),
    action TEXT NOT NULL CHECK(action IN ('reviewing','wait','contact')),
    reason TEXT NOT NULL,
    channel TEXT CHECK(channel IN ('cynthia','qq','wechat','telegram')),
    signals TEXT NOT NULL DEFAULT '{}',
    attempt_id TEXT UNIQUE REFERENCES usage(attempt_id),
    CHECK((channel IS NOT NULL) = (action='contact'))
);
CREATE INDEX contact_proposals ON contact_reviews(check_id) WHERE action='contact';
PRAGMA user_version=12;
COMMIT;
"""


@dataclass(frozen=True)
class Endpoint:
    binding: str
    # Local readiness only. Never perform network I/O or send a test message.
    ready: Callable[[], bool]


class Options(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    deliver: list[Literal["cynthia","telegram"]] = Field(default_factory=list, max_length=2)
    channels: list[Channel] = Field(default_factory=list, max_length=4)
    private_channels: list[Channel] = Field(default_factory=lambda: ["cynthia"], max_length=4)
    sources: list[Source] = Field(default_factory=list, max_length=4)
    model: str | None = Field(default=None, min_length=1, max_length=128)
    planning: bool = False
    draft_model: str | None = Field(default=None, min_length=1, max_length=128)
    model_daily_cap: int = Field(default=6, ge=0, le=48)

    @model_validator(mode="after")
    def validate_choices(self):
        if self.deliver and (not self.draft_model or not set(self.deliver) <= set(self.channels)
                             or len(set(self.deliver)) != len(self.deliver)):
            raise ValueError("Delivery requires an allowed channel and draft model")
        if (len(set(self.channels)) != len(self.channels) or len(set(self.sources)) != len(self.sources)
                or len(set(self.private_channels)) != len(self.private_channels)
                or (self.channels and not self.model)):
            raise ValueError("Select a model and distinct channels and sources")
        return self


class Choice(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    channel: Channel | None
    plan: initiative.Plan | None = None
    basis: Literal["recent", "timing", "preference", "care", "privacy", "no_need"] | None = None


class Adapters:
    def __init__(self, endpoints: dict[Channel, Endpoint], *,
                 readers: dict[Source, Callable[[float], Awaitable[Signal]]] | None = None):
        self.endpoints = dict(endpoints)
        self.readers = dict(readers or {})
        if (not self.endpoints.keys() <= set(get_args(Channel))
                or not self.readers.keys() <= set(get_args(Source))
                or any(not callable(r) for r in self.readers.values())
                or any(not isinstance(e, Endpoint) or not callable(e.ready) for e in self.endpoints.values())
                or len({e.binding for e in self.endpoints.values()}) != len(self.endpoints)):
            raise ValueError("Invalid contact adapters")

    def validate(self, bindings, owner):
        for name, endpoint in self.endpoints.items():
            if (not owner or list(bindings.values()).count(endpoint.binding) != 1
                    or (name == "cynthia") != (endpoint.binding == owner)):
                raise ValueError("Each channel must identify one distinct bound private device")

    def available(self):
        result = []
        for name, endpoint in self.endpoints.items():
            try:
                if endpoint.ready() is True:
                    result.append(name)
            except Exception:
                continue
        return result

    async def observe(self, names, now):
        async def read(name):
            try:
                async with asyncio.timeout(2):
                    value = await self.readers[name](now)
                if type(value) is str and value in get_args(Signal):
                    return value
            except Exception:
                pass
            return "unavailable"

        return dict(zip(names, await asyncio.gather(*(read(n) for n in names))))


@dataclass(frozen=True)
class Review:
    check_id: int
    at: float
    revision: int
    edits: int
    ordinal: int
    turn_id: str
    source: str
    minutes_since: int
    recent_sources: tuple[str, ...]
    kind: str
    drive: str | None
    worry: str | None
    label: str | None
    options: Options
    policy: "Policy"
    plan_id: int | None = None
    task: str | None = None


def guard(db, cfg, now):
    db.execute("""UPDATE contact_reviews SET action='wait',reason='expired' WHERE action='reviewing'
                  AND check_id IN (SELECT id FROM life_checks WHERE at<=?)""", (now - 300,))
    if db.execute("SELECT memory_paused FROM deployment").fetchone()[0]:
        return "memory_paused"
    row = db.execute("""SELECT t.ordinal,t.memory_disabled,t.state,u.deleted
                        FROM turns t JOIN messages u ON t.id=u.turn_id AND u.role='user'
                        ORDER BY t.ordinal DESC LIMIT 1""").fetchone()
    if not row or row["deleted"] or row["memory_disabled"] or row["state"] != "completed":
        return "no_eligible_contact"
    last = db.execute("""SELECT r.ordinal,c.at,r.action FROM contact_reviews r
                         JOIN life_checks c ON c.id=r.check_id
                         WHERE r.action IN ('contact','reviewing') ORDER BY r.check_id DESC LIMIT 1""").fetchone()
    if last:
        if last["action"] == "reviewing":
            return "review_pending"
        if now - last["at"] < cfg.gap_minutes * 60:
            return "cooldown"
        if last["ordinal"] >= row["ordinal"]:
            return "awaiting_contact"
    day = datetime.fromtimestamp(now, TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    count = db.execute("""SELECT COUNT(*) FROM contact_reviews r JOIN life_checks c ON c.id=r.check_id
                          WHERE action='contact' AND at>=?""", (day.timestamp(),)).fetchone()[0]
    if count >= cfg.daily_cap:
        return "daily_cap"


def begin(db, check_id, row, cfg, now, kind, drive, mood, plan=None):
    item = db.execute("""SELECT t.ordinal,t.id,u.source,d.edits FROM turns t JOIN messages u
                         ON t.id=u.turn_id AND u.role='user' CROSS JOIN deployment d
                         ORDER BY t.ordinal DESC LIMIT 1""").fetchone()
    db.execute("""INSERT INTO contact_reviews(check_id,ordinal,action,reason)
                  VALUES (?,?,'reviewing','pending')""", (check_id, item["ordinal"]))
    recent = db.execute("""SELECT u.source FROM messages u JOIN turns t ON t.id=u.turn_id
                           WHERE u.role='user' AND u.deleted=0 AND t.state='completed'
                           AND t.memory_disabled=0 ORDER BY u.seq DESC LIMIT 8""").fetchall()
    return Review(check_id, now, row["revision"], item["edits"], item["ordinal"], item["id"],
                  item["source"], int((now - row["last_contact"]) // 60),
                  tuple(r["source"] for r in recent), kind, drive,
                  mood.worry if mood else None, mood.label if mood else None, cfg.outreach, cfg,
                  plan["id"] if plan else None, plan["task"] if plan else None)


def invalid_reason(db, job, now):
    row = db.execute("""SELECT revision,edits,memory_paused,(SELECT MAX(ordinal) FROM turns) AS latest
                        FROM life CROSS JOIN deployment""").fetchone()
    if row["revision"] != job.revision or row["memory_paused"]:
        return "settings_changed"
    if (row["latest"] != job.ordinal or row["edits"] != job.edits
            or db.execute("SELECT 1 FROM turns WHERE state IN ('queued','running')").fetchone()):
        return "conversation_changed"
    if job.plan_id and not db.execute("SELECT 1 FROM followups WHERE id=? AND state='claimed'",
                                      (job.plan_id,)).fetchone():
        return "cancelled"
    if job.policy.quiet(datetime.fromtimestamp(now, TZ)):
        return "quiet_hours"
    if not 0 <= now - job.at < 300:
        return "expired"


def _request_choice(job, signals, channels, attempt, endpoints):
    by_binding = {endpoints[c].binding: c for c in channels}
    recent = [by_binding[b] for b in job.recent_sources if b in by_binding]
    body = {"trigger": job.kind, "drive": job.drive, "mood": job.label, "concern": bool(job.worry),
            "signals": signals, "channels": channels,
            "last_channel": by_binding.get(job.source), "recent_channels_newest_first": recent,
            "minutes_since_contact": job.minutes_since,
            "local_time": datetime.fromtimestamp(job.at, TZ).strftime("%a %H:%M")}
    prompt = ('你是陪伴者。结合心情、时间、事项和最近互动，自己判断此刻适不适合联系主人、选哪个渠道。'
              '渠道按主人偏好排列，最近渠道和顺序只作参考，可以选其他可用渠道。依据不足时等待。'
              'cynthia 是私人应用，wechat 是微信。due 是临近事项，follow_up 是待跟进，context 只作背景。'
              '临近事项和仍待跟进的信号同时出现时，评估现在提醒是否有帮助。只可选择列表中的一个渠道或等待。仅输出 JSON，格式为 {"channel":null} '
              '或 {"channel":"列表中的渠道名"}。可选 basis 字段仅限 recent、timing、preference、'
              'care、privacy、no_need。不要输出消息正文、推理过程或其他字段。')
    if job.task:
        body["scheduled_review"] = job.task
    elif job.options.planning:
        body["allowed_tasks"] = ["review", *job.options.sources]
        prompt += ('如果现在应等待，但稍后适合再评估，可改为输出'
                   '{"channel":null,"plan":{"task":"review","after_minutes":60}}。'
                   'task 从 allowed_tasks 选择，review 为重新判断，其他表示重点查看该来源。'
                   'after_minutes 为 15 到 1440 的整数。不要同时选择联系和计划。')
    return _request(attempt, attempt, "outreach", job.options.model, [prompt],
                    [{"role": "user", "content": [_block(json.dumps(body, ensure_ascii=False))]}], 160 if job.options.planning else 96)


def reserve(life, job):
    with life.store._transaction(write=True) as db:
        now = life.clock()
        row = db.execute("SELECT action,attempt_id FROM contact_reviews WHERE check_id=?",
                         (job.check_id,)).fetchone()
        if not row or row["action"] != "reviewing" or row["attempt_id"] or invalid_reason(db, job, now):
            return None
        start = datetime.fromtimestamp(job.at, TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        count = db.execute("""SELECT COUNT(*) FROM contact_reviews r JOIN life_checks c ON c.id=r.check_id
                              WHERE attempt_id IS NOT NULL AND at>=?""", (start.timestamp(),)).fetchone()[0]
        if count >= job.options.model_daily_cap:
            return None
        attempt = uuid4().hex
        model, cost = controls.authorize(db, life.store.services, "outreach", job.options.model)
        if not model:
            return "budget_blocked"
        db.execute("""INSERT INTO usage(attempt_id,turn_id,model_ref,recall_state,purpose)
                      VALUES (?,?,?,'empty','outreach')""", (attempt, job.turn_id, model))
        controls.hold(db, attempt, cost)
        db.execute("UPDATE contact_reviews SET attempt_id=? WHERE check_id=?", (attempt, job.check_id))
        return attempt, model


TIMEOUT = 12


async def decide(life, runtime, job, signals):
    if "unavailable" in signals.values():
        return None, "source_unavailable"
    if "busy" in signals.values():
        return None, "busy_schedule"
    private = (job.worry is not None or "private" in signals.values()
               or any(signals.get(key) in ("due", "follow_up") for key in ("diary", "memory")))
    available = life.adapters.available()
    channels = [c for c in job.options.channels
                if c in available and (not private or c in job.options.private_channels)]
    if not channels:
        return None, "private_unavailable" if private else "no_available_channel"
    if job.options.model not in life.review_models:
        return None, "model_unavailable"
    admission = await runtime.write(reserve, life, job)
    if admission == "budget_blocked":
        return None, "budget_blocked"
    if not admission:
        return None, "model_daily_cap"
    attempt, model = admission
    parts = []
    payload = _request_choice(job, signals, channels, attempt, life.adapters.endpoints)
    payload["model_ref"] = model
    async with asyncio.timeout(TIMEOUT):
        await runtime._stream_inference(runtime.services, payload, parts.append)
    choice = Choice.model_validate_json("".join(parts))
    if choice.plan:
        if choice.channel is not None:
            return None, "plan_rejected"
        return None, choice.plan
    if choice.channel is None:
        return None, "model_wait"
    if choice.channel not in channels or choice.basis == "no_need":
        return None, "channel_rejected"
    return choice.channel, "model_" + (choice.basis or "choice")


def finish(life, job, signals, channel, reason, draft):
    if channel and channel not in life.adapters.available():
        channel, reason = None, "channel_unavailable"
    with life.store._transaction(write=True) as db:
        invalid = invalid_reason(db, job, life.clock())
        if invalid:
            channel, reason, signals = None, invalid, {}
        if not db.execute("SELECT 1 FROM contact_reviews WHERE check_id=? AND action='reviewing'",
                          (job.check_id,)).fetchone():
            return
        if isinstance(reason, initiative.Plan):
            reason = initiative.schedule(db, job, reason)
        if channel and draft:
            db.execute("UPDATE contact_drafts SET body=? WHERE check_id=?", (draft, job.check_id))
            delivery.enqueue(life, db, job, channel, draft)
        if job.plan_id:
            db.execute("UPDATE followups SET state='completed',reason=? WHERE id=? AND state='claimed'",
                       (reason, job.plan_id))
        db.execute("""UPDATE contact_reviews SET action=?,channel=?,reason=?,signals=?
                      WHERE check_id=? AND action='reviewing'""",
                   ("contact" if channel else "wait", channel, reason, json.dumps(signals), job.check_id))


async def evaluate(life, runtime, job):
    signals = {}
    draft = None
    try:
        if not set(job.options.channels).intersection(life.adapters.available()):
            channel, reason = None, "no_available_channel"
        else:
            signals = await life.adapters.observe(job.options.sources, job.at)
            channel, reason = await decide(life, runtime, job, signals)
            if channel and job.options.draft_model:
                draft = await initiative.compose(life, runtime, job, channel, signals)
                if draft is None:
                    channel, reason = None, "draft_withheld"
    except Exception as exc:
        logging.getLogger(__name__).warning("Contact review unavailable (%s)", type(exc).__name__)
        channel, reason = None, "review_failed"
    await runtime.write(finish, life, job, signals, channel, reason, draft)
    if channel and draft and channel in job.options.deliver:
        runtime.notify()
        runtime.delivery_ready.set()
