"""Owner controls and admission for optional work. Call authorize inside the usage write."""
import json
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .tools import SCHEMAS

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS owner_controls (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, settings TEXT NOT NULL
);
INSERT OR IGNORE INTO owner_controls VALUES(1,0,'{}');
CREATE TABLE IF NOT EXISTS cost_holds (
    attempt_id TEXT PRIMARY KEY REFERENCES usage(attempt_id),
    unit TEXT NOT NULL, ceiling INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS blocked_tasks (
    purpose TEXT PRIMARY KEY, reason TEXT NOT NULL, at TEXT DEFAULT CURRENT_TIMESTAMP
);
PRAGMA user_version=15;
COMMIT;
"""

TZ = timezone(timedelta(hours=8))
TASKS = ("summary", "mood", "outreach", "draft")
Amount = Annotated[int, Field(ge=0, le=10**12)]


class Limits(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    day: Amount = 0
    month: Amount = 0
    summary: Amount = 0
    mood: Amount = 0
    outreach: Amount = 0
    draft: Amount = 0


class Preferences(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    enabled: bool = False
    economy: bool = False
    balance_guard: bool = False
    CNY: Limits = Field(default_factory=Limits)
    credits: Limits = Field(default_factory=Limits)
    disabled_tools: list[str] = Field(default_factory=list, max_length=len(SCHEMAS))


class Update(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: int = Field(ge=0, lt=2**63-1)
    settings: Preferences


class Ceiling(BaseModel):
    """Trusted per-route worst-case total, including any provider retries."""
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    purpose: Literal["summary", "mood", "outreach", "draft"]
    model: str = Field(min_length=1, max_length=128)
    unit: Literal["CNY", "credits"]
    amount: Amount
    sites: tuple[str, ...] = ()


def read(db):
    row = db.execute("SELECT revision,settings FROM owner_controls").fetchone()
    return row[0], Preferences.model_validate_json(row[1])


def totals(db):
    now = datetime.now(TZ)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    def utc(dt):
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    day, month = utc(midnight), utc(midnight.replace(day=1))
    sums = {unit: dict(day=0, month=0, held=0, **dict.fromkeys(TASKS,0)) for unit in ("CNY","credits")}
    uncertain = False
    for r in db.execute("""SELECT u.purpose,u.state,u.created_at,u.unit,u.amount_micros,
                          h.unit AS reserved_unit,h.ceiling FROM usage u
                          LEFT JOIN cost_holds h USING(attempt_id)
                          WHERE u.purpose!='chat' AND (u.created_at>=? OR u.state='pending')""", (month,)):
        pending = r["state"] == "pending"
        unit = r["reserved_unit"] if pending else r["unit"]
        if unit not in sums:
            uncertain = True
            continue
        amount = r["ceiling"] if pending else r["amount_micros"]
        if not pending and r["ceiling"] is not None and (
                amount > r["ceiling"] or unit != r["reserved_unit"]):
            uncertain = True
        if pending:
            sums[unit]["held"] += amount
        if r["created_at"] >= month:
            sums[unit]["month"] += amount
        if r["created_at"] >= day:
            sums[unit]["day"] += amount
            sums[unit][r["purpose"]] += amount
    return sums, uncertain


def authorize(db, services, purpose, requested):
    """Select only preconfigured same-unit alternatives. Never change the summary pool."""
    _, cfg = read(db)
    if not cfg.enabled:
        return requested, None
    costs = services.background_costs if services else ()
    base = next((c for c in costs if c.purpose==purpose and c.model==requested), None)
    used, uncertain = totals(db)
    if uncertain:
        reason = "unverified"
    elif base is None:
        reason = "unknown_price"
    else:
        choices = [base]
        if cfg.economy and purpose != "summary":
            choices += sorted((c for c in costs if c.purpose==purpose and c.unit==base.unit
                               and c.amount < base.amount), key=lambda c:c.amount)
        caps = getattr(cfg, base.unit)
        reason = "limit"
        for option in choices:
            if cfg.balance_guard:
                check = getattr(services, "balance_ok", None)
                try:
                    ready = bool(check and option.sites and all(check(site) is True for site in option.sites))
                except Exception:
                    ready = False
                if not ready:
                    reason = "balance"
                    continue
            if all(getattr(caps, key) > 0 and used[base.unit][key] + option.amount <= getattr(caps, key)
                   for key in ("day","month",purpose)):
                db.execute("DELETE FROM blocked_tasks WHERE purpose=?", (purpose,))
                return option.model, option
    db.execute("INSERT OR REPLACE INTO blocked_tasks(purpose,reason) VALUES (?,?)", (purpose,reason))
    return None, None


def hold(db, attempt, cost):
    if cost is not None:
        db.execute("INSERT INTO cost_holds VALUES(?,?,?)",(attempt,cost.unit,cost.amount))


def view(store, services, update=None):
    from .store import Conflict
    with store._transaction(write=update is not None) as db:
        if update:
            if not set(update.settings.disabled_tools) <= set(services.configured_tools if services else ()):
                raise ValueError("Tool outside configured scope")
            changed = db.execute("""UPDATE owner_controls SET settings=?, revision=revision+1
                                     WHERE revision=?""", (update.settings.model_dump_json(),update.revision))
            if not changed.rowcount:
                raise Conflict
            db.execute("DELETE FROM blocked_tasks")
        revision, cfg = read(db)
        usage, uncertain = totals(db)
        return dict(revision=revision, settings=cfg.model_dump(), usage=usage, uncertain=uncertain,
                    blocked=[dict(r) for r in db.execute("SELECT * FROM blocked_tasks ORDER BY purpose")],
                    balance_source=bool(services and services.balance_ok),
                    routes=[c.model_dump() for c in services.background_costs] if services else [])


def recent_cache(store):
    with store._transaction() as db:
        rows = db.execute("""SELECT u.created_at,u.model,u.upstream,u.input,u.cache_read,u.cache_write,
                            u.output,u.first_delta_ms,u.charges FROM usage u
                            JOIN answer_metrics a ON u.attempt_id=a.attempt_id
                            JOIN messages m ON m.turn_id=a.turn_id AND m.version=a.version
                            WHERE m.role='assistant' AND m.deleted=0 AND u.state='settled'
                            ORDER BY m.seq DESC LIMIT 30""")
        result = []
        for row in rows:
            data = dict(row)
            charges = json.loads(data.pop("charges") or "[]")
            if charges:
                data.update({k:charges[-1].get(k) for k in ("input","cache_read","cache_write","output","model","upstream")})
            data["input"] += data["cache_read"] + data["cache_write"]
            data["cache_ratio"] = data["cache_read"]/data["input"] if data["input"] else None
            result.append(data)
        return {"items":result}
