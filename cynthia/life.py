"""Single-owner, server-side life settings, contact history and dry-run clock."""

import asyncio
import json
import logging
import random
import time
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import affect, controls, initiative, outreach
from .outreach import Options
from .mood import project, recognize
from .privacy import sensitive

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE life (
    id INTEGER PRIMARY KEY CHECK(id=1),
    revision INTEGER NOT NULL DEFAULT 0,
    config TEXT,
    start_ordinal INTEGER NOT NULL DEFAULT 0,
    last_contact REAL,
    mood_due REAL,
    keepalive_due REAL
);
INSERT INTO life(id) VALUES (1);
CREATE TABLE mood_contacts (
    ordinal INTEGER PRIMARY KEY REFERENCES turns(ordinal),
    message_id TEXT NOT NULL UNIQUE REFERENCES messages(id),
    at REAL NOT NULL,
    signal TEXT NOT NULL,
    note_threshold REAL
);
CREATE TABLE life_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at REAL NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('mood','keepalive')),
    outcome TEXT NOT NULL CHECK(outcome IN ('skipped','proposed')),
    reason TEXT NOT NULL,
    drive TEXT,
    contact_ordinal INTEGER,
    settings_revision INTEGER NOT NULL
);
CREATE INDEX life_recent ON life_checks(at);
CREATE INDEX life_proposals ON life_checks(kind, id) WHERE outcome='proposed';
PRAGMA user_version=8;
COMMIT;
"""

TZ = ZoneInfo("Asia/Shanghai")
MAX_CONTACTS = 200
log = logging.getLogger(__name__)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    mood_enabled: bool = False
    mood_model: str | None = Field(default=None, min_length=1, max_length=128)
    show_notes: bool = True
    note_threshold: float = Field(default=0.25, ge=0.05, le=1.)
    wake_enabled: bool = False
    drive_threshold: float = Field(default=0.7, ge=0.3, le=0.95)
    check_minutes: int = Field(default=30, ge=5, le=240)
    gap_minutes: int = Field(default=120, ge=15, le=1440)
    daily_cap: int = Field(default=4, ge=0, le=24)
    keepalive_enabled: bool = False
    min_minutes: int = Field(default=30, ge=15, le=1440)
    max_minutes: int = Field(default=90, ge=15, le=1440)
    after_chat_minutes: int = Field(default=30, ge=5, le=720)
    quiet_start: int = Field(default=60, ge=0, lt=1440)
    quiet_end: int = Field(default=480, ge=0, lt=1440)
    paused: bool = False
    outreach: Options = Field(default_factory=Options)

    @model_validator(mode="after")
    def validate_intervals(self):
        if self.min_minutes > self.max_minutes:
            raise ValueError("Invalid keepalive interval")
        if self.wake_enabled and not self.mood_enabled:
            raise ValueError("Wake requires mood")
        return self

    def quiet(self, local):
        minute = local.hour * 60 + local.minute
        return (minute - self.quiet_start) % 1440 < (self.quiet_end - self.quiet_start) % 1440


class SettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0, lt=2**63 - 1)
    settings: Policy


class InvalidOutreach(Exception):
    pass


class UnknownModel(Exception):
    pass


class SettingsChanged(Exception):
    pass


def _read(db):
    row = db.execute("SELECT * FROM life").fetchone()
    policy = Policy.model_validate_json(row["config"]) if row["config"] else Policy()
    return row, policy


def _project(db, now, history=None, before=2**63-1):
    rows = db.execute("""SELECT c.*,j.state,j.model_ref,j.change_json FROM mood_contacts c
                         LEFT JOIN mood_jobs j USING(ordinal)
                         WHERE c.ordinal<? ORDER BY c.ordinal""", (before,))
    return project([dict(row) for row in rows], now, history)


def _next(kind, cfg, now):
    if cfg.paused:
        return None
    if kind == "mood":
        return now + cfg.check_minutes * 60 if cfg.wake_enabled else None
    if cfg.keepalive_enabled:
        return now + random.randint(cfg.min_minutes, cfg.max_minutes) * 60
    return None


def _settings(row, cfg, models):
    return {"revision": row["revision"], "settings": cfg.model_dump(), "timezone": TZ.key,
            "mood_calls_enabled": cfg.mood_enabled and cfg.mood_model in models,
            "dry_run": not cfg.outreach.deliver, "mood_due": row["mood_due"], "keepalive_due": row["keepalive_due"]}


def _decision(db, row, cfg, kind, now, mood):
    local = datetime.fromtimestamp(now, TZ)
    if db.execute("""SELECT EXISTS(SELECT 1 FROM turns WHERE state='queued')
                            OR EXISTS(SELECT 1 FROM turns WHERE state='running')""").fetchone()[0]:
        return "busy", None
    if row["last_contact"] is None:
        return "no_contact", None
    if cfg.quiet(local):
        return "quiet_hours", None
    delay = cfg.gap_minutes if kind == "mood" else cfg.after_chat_minutes
    if now - row["last_contact"] < delay * 60:
        return "recent_chat", None
    if db.execute("SELECT 1 FROM mood_jobs WHERE state IN ('queued','running')").fetchone():
        return "analysis_pending", None
    if mood and mood.space_until is not None:
        return "requested_space", None
    if cfg.outreach.channels:
        blocked = outreach.guard(db, cfg, now)
        if blocked:
            return blocked, None
    if kind == "keepalive":
        return "review_tasks", None
    if not mood:
        return "no_mood", None
    drive = max(mood.drives, key=mood.drives.get)
    if mood.drives[drive] < cfg.drive_threshold:
        return "below_threshold", drive
    if cfg.outreach.channels:
        return "consider_contact", drive
    last = db.execute("""SELECT at,contact_ordinal FROM life_checks
                         WHERE kind='mood' AND outcome='proposed' ORDER BY id DESC LIMIT 1""").fetchone()
    if last and now - last["at"] < cfg.gap_minutes * 60:
        return "cooldown", drive
    today = local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    count = db.execute("""SELECT COUNT(*) FROM life_checks WHERE kind='mood'
                          AND outcome='proposed' AND at>=?""", (today,)).fetchone()[0]
    if count >= cfg.daily_cap:
        return "daily_cap", drive
    if last and last["contact_ordinal"] >= db.execute(
            "SELECT MAX(ordinal) FROM mood_contacts").fetchone()[0]:
        return "awaiting_contact", drive
    return "consider_contact", drive


class Life:
    """The clock asks outreach to evaluate eligible checks after its transaction."""

    def __init__(self, store, clock=time.time):
        self.store = store
        self.clock = clock
        self.capture = True
        self.models = ()
        self.review_models = ()
        self.draft_models = ()
        self.adapters = outreach.Adapters({})
        self.routes = {}

    def settings(self, update=None):
        with self.store._transaction(write=update is not None) as db:
            row, previous = _read(db)
            if update is None:
                return _settings(row, previous, self.models)
            if update.revision != row["revision"]:
                raise SettingsChanged
            cfg = update.settings
            if cfg.mood_enabled and cfg.mood_model is not None and cfg.mood_model not in self.models:
                raise UnknownModel
            plan = cfg.outreach
            if not set(plan.deliver) <= self.routes.keys():
                raise InvalidOutreach
            if plan.channels and (not set(plan.channels) <= self.adapters.endpoints.keys()
                                  or not set(plan.sources) <= self.adapters.readers.keys()
                                  or plan.model not in self.review_models
                                  or (plan.draft_model and plan.draft_model not in self.draft_models)):
                raise InvalidOutreach
            if cfg == previous:
                return _settings(row, previous, self.models)
            now = self.clock()
            initiative.invalidate(db, "settings_changed")
            db.execute("UPDATE contact_reviews SET action='wait',reason='settings_changed' WHERE action='reviewing'")
            # Never analyze messages submitted before opt-in, including queued inputs.
            start = row["start_ordinal"]
            if cfg.mood_model != previous.mood_model:
                self.stop_jobs(db)
            if cfg.mood_enabled and (not previous.mood_enabled or cfg.mood_model != previous.mood_model):
                start = db.execute("SELECT COALESCE(MAX(ordinal),0) FROM turns").fetchone()[0]
            if not cfg.mood_enabled:
                db.execute("DELETE FROM mood_contacts")
            # A display-only change should not keep postponing the next check.
            mood_due, keep_due = row["mood_due"], row["keepalive_due"]
            if any(getattr(cfg, f) != getattr(previous, f)
                   for f in ("paused", "wake_enabled", "check_minutes")):
                mood_due = _next("mood", cfg, now)
            if any(getattr(cfg, f) != getattr(previous, f)
                   for f in ("paused", "keepalive_enabled", "min_minutes", "max_minutes")):
                keep_due = _next("keepalive", cfg, now)
            db.execute("""UPDATE life SET config=?,revision=revision+1,start_ordinal=?,
                          mood_due=?,keepalive_due=?""",
                       (cfg.model_dump_json(), start, mood_due, keep_due))
            return _settings(*_read(db), self.models)

    def user_arrived(self, db):
        initiative.invalidate(db, "new_message")
        # Every fresh user input blocks proactive work, even if later cancelled.
        if self.capture:
            _, cfg = _read(db)
            if cfg.mood_enabled or cfg.keepalive_enabled:
                db.execute("UPDATE life SET last_contact=?", (self.clock(),))

    def completed(self, db, turn_id):
        """Called once inside the first successful reply transaction, never on an edit."""
        if not self.capture:
            return
        row, cfg = _read(db)
        if not cfg.mood_enabled:
            return
        source = db.execute(
            """SELECT t.ordinal,u.content,a.id FROM turns t
               JOIN messages u ON u.turn_id=t.id AND u.role='user'
               JOIN messages a ON a.turn_id=t.id AND a.role='assistant'
               WHERE t.id=? AND t.ordinal>? AND t.memory_disabled=0""",
            (turn_id, row["start_ordinal"])).fetchone()
        if source:
            db.execute("INSERT INTO mood_contacts VALUES (?,?,?,?,?)",
                       (source["ordinal"], source["id"], self.clock(),
                        "contact" if cfg.mood_model else recognize(source["content"]),
                        cfg.note_threshold if cfg.show_notes else None))
            if cfg.mood_model:
                state = "queued" if cfg.mood_model in self.models else "skipped"
                db.execute("INSERT INTO mood_jobs(ordinal,model_ref,state) VALUES (?,?,?)",
                           (source["ordinal"], cfg.mood_model, state))
            db.execute("""DELETE FROM mood_contacts WHERE ordinal<=(
                          SELECT ordinal FROM mood_contacts ORDER BY ordinal DESC LIMIT 1 OFFSET ?)""",
                       (MAX_CONTACTS,))

    @staticmethod
    def stop_jobs(db):
        db.execute("UPDATE mood_jobs SET state='skipped' WHERE state IN ('queued','running')")

    def claim_analysis(self):
        """Reserve the charge before dispatch. Never retry a dispatched attempt."""
        with self.store._transaction(write=True) as db:
            _, cfg = _read(db)
            if not self.capture or not cfg.mood_enabled or cfg.mood_model not in self.models:
                self.stop_jobs(db)
                return None
            if db.execute("SELECT 1 FROM mood_jobs WHERE state='running'").fetchone():
                return None
            while True:
                row = db.execute("""
                    SELECT j.ordinal,j.model_ref,c.at,t.id,u.content AS prompt,
                           CASE WHEN a.version=1 THEN a.content ELSE h.content END AS answer,
                           t.memory_disabled
                    FROM mood_jobs j JOIN mood_contacts c USING(ordinal) JOIN turns t USING(ordinal)
                    JOIN messages u ON u.turn_id=t.id AND u.role='user'
                    JOIN messages a ON a.id=c.message_id
                    LEFT JOIN answer_history h ON h.turn_id=t.id AND h.version=1
                    WHERE j.state='queued' ORDER BY j.ordinal LIMIT 1""").fetchone()
                if not row:
                    return None
                if (row["model_ref"] != cfg.mood_model or row["memory_disabled"]
                        or not row["answer"] or sensitive(row["prompt"]) or sensitive(row["answer"])):
                    db.execute("UPDATE mood_jobs SET state='skipped' WHERE ordinal=?", (row["ordinal"],))
                    continue
                mood, _ = _project(db, row["at"], before=row["ordinal"])
                attempt = uuid4().hex
                model, cost = controls.authorize(db, self.store.services, "mood", row["model_ref"])
                if not model:
                    db.execute("UPDATE mood_jobs SET state='skipped' WHERE ordinal=?", (row["ordinal"],))
                    continue
                db.execute("""INSERT INTO usage(attempt_id,turn_id,model_ref,recall_state,purpose)
                              VALUES (?,?,?,'empty','mood')""", (attempt, row["id"], model))
                controls.hold(db, attempt, cost)
                db.execute("UPDATE mood_jobs SET state='running',attempt_id=? WHERE ordinal=?",
                           (attempt, row["ordinal"]))
                return dict(row) | {"attempt_id": attempt, "model_ref": model, "before": mood.view() if mood else None}

    def finish_analysis(self, attempt, change):
        with self.store._transaction(write=True) as db:
            if change is None:
                db.execute("UPDATE mood_jobs SET state='failed' WHERE attempt_id=? AND state='running'",
                           (attempt,))
            else:
                db.execute("""UPDATE mood_jobs SET state='applied',change_json=?
                              WHERE attempt_id=? AND state='running' AND EXISTS
                              (SELECT 1 FROM usage WHERE attempt_id=? AND purpose='mood'
                               AND state='settled' AND stop='end_turn')""",
                           (change.model_dump_json(), attempt, attempt))

    async def analyze(self, runtime):
        """Serial, independent of chat. Commit billing even when the change is invalid."""
        pending_commit = None
        while True:
            try:
                if pending_commit:
                    # Retry only the local transaction, never the inference.
                    await runtime.write(self.finish_analysis, *pending_commit)
                    pending_commit = None
                runtime.mood_ready.clear()
                job = await runtime.write(self.claim_analysis)
                if job is None:
                    await runtime.mood_ready.wait()
                    continue
                change = None
                try:
                    parts = []
                    async with asyncio.timeout(affect.TIMEOUT):
                        await runtime._stream_inference(runtime.services, affect.request(job), parts.append)
                    change = affect.Change.model_validate_json("".join(parts))
                except Exception as exc:
                    log.warning("Mood analysis unavailable (%s)", type(exc).__name__)
                pending_commit = (job["attempt_id"], change)
                del job, parts
            except Exception as exc:
                log.warning("Mood queue unavailable (%s)", type(exc).__name__)
                await asyncio.sleep(5)

    def mood(self, history_limit=None):
        with self.store._transaction() as db:
            row, cfg = _read(db)
            now = self.clock()
            history = []
            mood, notes = _project(db, now, history)
            if history_limit is not None:
                return {"items": history[-history_limit:][::-1], "as_of": now}
            latest = history[-1] if history else None
            return {"enabled": cfg.mood_enabled, "source": "model" if cfg.mood_model else "offline_rules",
                    "as_of": now, "revision": row["revision"], "latest": latest,
                    "current": mood.view() if mood else None,
                    "notes": notes if cfg.show_notes else []}

    def checks(self, limit, before):
        with self.store._transaction() as db:
            rows = db.execute("""SELECT c.id,c.at,c.kind,c.outcome,c.reason,c.drive,c.settings_revision,
                                        r.action,r.reason AS decision_reason,r.channel,r.signals,r.attempt_id,
                                        d.state AS delivery, d.attempts
                                 FROM life_checks c LEFT JOIN contact_reviews r ON r.check_id=c.id
                                 LEFT JOIN deliveries d ON d.check_id=c.id
                                 WHERE c.id<? ORDER BY c.id DESC LIMIT ?""",
                              (before, limit + 1)).fetchall()
            items = [dict(r) for r in rows[:limit]]
            for item in items:
                item["signals"] = json.loads(item["signals"] or "{}")
            return {"dry_run": not _read(db)[1].outreach.deliver, "items": items, "has_more": len(rows) > limit}

    def tick(self, reviews=None):
        """Claim and evaluate both clocks atomically. No network or tool callbacks."""
        with self.store._transaction(write=True) as db:
            row, cfg = _read(db)
            now = self.clock()
            deadlines = []
            proposed = False
            db.execute("UPDATE contact_drafts SET body=NULL WHERE body IS NOT NULL AND expires<=?", (now,))
            plan = db.execute("SELECT * FROM followups WHERE state='pending'").fetchone()
            if plan and not cfg.paused and plan["due"] <= now:
                if now - plan["due"] >= 300:
                    db.execute("UPDATE followups SET state='expired',reason='expired' WHERE id=?", (plan["id"],))
                else:
                    mood = _project(db, now)[0] if cfg.mood_enabled else None
                    reason, _ = _decision(db, row, cfg, "keepalive", now, mood)
                    if reason == "review_tasks" and reviews is not None:
                        check = db.execute("""INSERT INTO life_checks(at,kind,outcome,reason,settings_revision)
                                              VALUES (?,'keepalive','proposed','planned_review',?)""",
                                           (now, row["revision"]))
                        db.execute("UPDATE followups SET state='claimed',result_id=? WHERE id=?",
                                   (check.lastrowid, plan["id"]))
                        reviews.append(outreach.begin(db, check.lastrowid, row, cfg, now, "planned",
                                                      None, mood, plan))
                    else:
                        db.execute("UPDATE followups SET state='skipped',reason=? WHERE id=?",
                                   (reason, plan["id"]))
                proposed = True
            elif plan and not cfg.paused:
                deadlines.append(plan["due"])
            for kind in ("mood", "keepalive"):
                due = row[kind + "_due"]
                if due is None or cfg.paused:
                    continue
                if due <= now:
                    mood = _project(db, now)[0] if cfg.mood_enabled else None
                    if now - due >= 300:
                        reason, drive = "expired", None
                    elif proposed:
                        reason, drive = "coalesced", None
                    elif plan:
                        reason, drive = "plan_pending", None
                    else:
                        reason, drive = _decision(db, row, cfg, kind, now, mood)
                    outcome = "proposed" if reason in ("consider_contact", "review_tasks") else "skipped"
                    proposed |= outcome == "proposed"
                    check = db.execute("""INSERT INTO life_checks
                                  (at,kind,outcome,reason,drive,contact_ordinal,settings_revision)
                                  VALUES (?,?,?,?,?,(SELECT MAX(ordinal) FROM mood_contacts),?)""",
                               (now, kind, outcome, reason, drive, row["revision"]))
                    if outcome == "proposed" and cfg.outreach.channels and reviews is not None:
                        reviews.append(outreach.begin(db, check.lastrowid, row, cfg, now, kind, drive, mood))
                    due = _next(kind, cfg, now)
                    db.execute(f"UPDATE life SET {kind}_due=?", (due,))
                    db.execute("DELETE FROM life_checks WHERE at<?", (now - 30 * 86400,))
                deadlines.append(due)
            return min(deadlines, default=None)

    async def scan(self, runtime):
        reviews = []
        due = await runtime.write(self.tick, reviews)
        for job in reviews:
            await outreach.evaluate(self, runtime, job)
        if reviews:
            with self.store._transaction() as db:
                plan = db.execute("SELECT due FROM followups WHERE state='pending'").fetchone()
            if plan:
                due = min(due, plan["due"]) if due else plan["due"]
        return due

    async def run(self, runtime, changed):
        while True:
            changed.clear()
            try:
                due = await self.scan(runtime)
                timeout = None if due is None else max(0.1, due - self.clock())
                await asyncio.wait_for(changed.wait(), timeout=timeout)
            except TimeoutError:
                continue
            except Exception as exc:
                log.warning("Life clock unavailable (%s)", type(exc).__name__)
                await asyncio.sleep(30)
