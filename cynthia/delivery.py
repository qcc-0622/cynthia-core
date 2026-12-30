"""Durable one-channel delivery. No credentials or duplicate message texts in the queue."""
import asyncio
import logging
from datetime import datetime
from uuid import uuid4

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS delivery_routes (
    channel TEXT PRIMARY KEY, route TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    channel TEXT NOT NULL CHECK(channel IN ('cynthia','telegram')),
    route TEXT NOT NULL,
    check_id INTEGER UNIQUE REFERENCES life_checks(id) ON DELETE SET NULL,
    turn_id TEXT UNIQUE REFERENCES turns(id),
    kind TEXT NOT NULL CHECK(kind IN ('initiative','reply')),
    state TEXT NOT NULL CHECK(state IN ('queued','sending','sent','skipped','failed','unknown')),
    attempts INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL, created REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ready_deliveries ON deliveries(id) WHERE state='queued';
CREATE TABLE IF NOT EXISTS telegram_offsets(route TEXT PRIMARY KEY, offset INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS telegram_inputs(
    turn_id TEXT PRIMARY KEY REFERENCES turns(id), route TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ccr_alerts ON messages(seq) WHERE role='assistant' AND source='initiative:cynthia';
PRAGMA user_version=16;
COMMIT;
"""

MULTI_SCHEMA = """
BEGIN IMMEDIATE;
ALTER TABLE deliveries RENAME TO deliveries_v16;
CREATE TABLE deliveries (
    id INTEGER PRIMARY KEY,
    channel TEXT NOT NULL CHECK(channel IN ('cynthia','telegram','qq','wechat')),
    route TEXT NOT NULL,
    check_id INTEGER UNIQUE REFERENCES life_checks(id) ON DELETE SET NULL,
    turn_id TEXT UNIQUE REFERENCES turns(id),
    kind TEXT NOT NULL CHECK(kind IN ('initiative','reply')),
    state TEXT NOT NULL CHECK(state IN ('queued','sending','sent','skipped','failed','unknown')),
    attempts INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL, created REAL NOT NULL,
    reason TEXT NOT NULL DEFAULT ''
);
INSERT INTO deliveries SELECT * FROM deliveries_v16;
DROP TABLE deliveries_v16;
CREATE INDEX ready_deliveries ON deliveries(channel,id) WHERE state='queued';
CREATE TABLE IF NOT EXISTS channel_inputs(
    turn_id TEXT PRIMARY KEY REFERENCES turns(id),
    channel TEXT NOT NULL CHECK(channel IN ('qq','wechat')),
    route TEXT NOT NULL, remote_id TEXT NOT NULL,
    UNIQUE(channel,route,remote_id)
);
PRAGMA user_version=17;
COMMIT;
"""

log = logging.getLogger(__name__)


def recover(db, routes):
    from .life import _read
    db.execute("UPDATE deliveries SET state='unknown',reason='interrupted' WHERE state='sending'")
    previous = dict(db.execute("SELECT channel,route FROM delivery_routes"))
    db.execute("DELETE FROM delivery_routes")
    db.executemany("INSERT INTO delivery_routes VALUES (?,?)", routes.items())
    _, cfg = _read(db)
    # A server-side destination change never carries old consent into the new private chat.
    approved = [key for key in cfg.outreach.deliver
                if key in routes and previous.get(key) == routes[key]]
    if approved != cfg.outreach.deliver:
        cfg.outreach.deliver = approved
        db.execute("UPDATE life SET config=?,revision=revision+1", (cfg.model_dump_json(),))
    for channel in previous.keys() | routes.keys():
        if routes.get(channel) != previous.get(channel):
            db.execute("""UPDATE deliveries SET state='skipped',reason='rebound'
                          WHERE state='queued' AND channel=?""", (channel,))


def publish(store, db, channel, body):
    """One standalone assistant message. Never fabricate user input or wake another task."""
    turn = uuid4().hex
    db.execute("INSERT INTO turns(id,state,memory_disabled) VALUES (?,'completed',1)", (turn,))
    store._message(db, turn, "assistant", body, None, "initiative:" + channel)
    return turn


def enqueue(life, db, job, channel, body):
    if channel not in job.options.deliver or channel not in life.routes:
        return
    turn = None
    state = "queued"
    if channel == "cynthia":
        turn = publish(life.store, db, channel, body)
        state = "sent"
        db.execute("UPDATE contact_drafts SET body=NULL WHERE check_id=?", (job.check_id,))
    db.execute("""INSERT INTO deliveries(channel,route,check_id,turn_id,kind,state,due,created)
                  VALUES (?,?,?,?,'initiative',?,?,?)""",
               (channel, life.routes[channel], job.check_id, turn, state, job.at, job.at))


def queue_reply(db, turn_id, now):
    db.execute("""INSERT OR IGNORE INTO deliveries(channel,route,turn_id,kind,state,due,created)
                  SELECT 'telegram',route,turn_id,'reply','queued',?,?
                  FROM telegram_inputs WHERE turn_id=?""", (now,now,turn_id))
    db.execute("""INSERT OR IGNORE INTO deliveries(channel,route,turn_id,kind,state,due,created)
                  SELECT channel,route,turn_id,'reply','queued',?,?
                  FROM channel_inputs WHERE turn_id=?""", (now,now,turn_id))


def alerts(store):
    with store._transaction() as db:
        latest = db.execute("""SELECT seq,id FROM messages WHERE role='assistant' AND deleted=0
                               AND source='initiative:cynthia'
                               AND seq>COALESCE((SELECT MAX(seq) FROM messages WHERE role='user'),0)
                               ORDER BY seq DESC LIMIT 1""").fetchone()
        return dict(latest=dict(latest) if latest else None)


def _contact(db, life, row, now):
    from .life import _read, TZ
    settings, cfg = _read(db)
    check = db.execute("""SELECT c.settings_revision,d.body,d.expires,r.ordinal
                          FROM life_checks c JOIN contact_reviews r ON r.check_id=c.id
                          JOIN contact_drafts d ON d.check_id=c.id
                          WHERE c.id=? AND r.action='contact' AND r.channel=?""",
                       (row["check_id"],row["channel"])).fetchone()
    if (not check or not check["body"] or check["expires"] <= now
            or check["settings_revision"] != settings["revision"] or cfg.paused
            or cfg.quiet(datetime.fromtimestamp(now,TZ))
            or row["channel"] not in cfg.outreach.deliver or row["channel"] not in life.adapters.available()
            or db.execute("SELECT memory_paused FROM deployment").fetchone()[0]
            or db.execute("SELECT MAX(ordinal) FROM turns").fetchone()[0] != check["ordinal"]
            or db.execute("SELECT 1 FROM turns WHERE state IN ('queued','running')").fetchone()):
        return None
    return check["body"]


def claim(store, route, channel="telegram"):
    """Re-check consent, target, document validity and quiet hours before each attempt."""
    with store._transaction(write=True) as db:
        now = store.life.clock()
        # A later reply for the same private chat must never overtake a rate-limited one.
        row = db.execute("""SELECT d.*,c.remote_id FROM deliveries d LEFT JOIN channel_inputs c USING(turn_id)
                            WHERE state='queued' AND d.channel=? ORDER BY d.id LIMIT 1""", (channel,)).fetchone()
        if not row or row["due"] > now:
            return None
        body = None
        proactive = row["kind"] == "initiative"
        if row["route"] == route and 0 <= now-row["created"] < (300 if proactive else 3600):
            if proactive:
                body = _contact(db,store.life,row,now)
            elif channel in ("qq", "wechat") or channel in store.life.adapters.available():
                result = db.execute("""SELECT content FROM messages WHERE turn_id=?
                                       AND role='assistant' AND deleted=0 AND version=1""",
                                    (row["turn_id"],)).fetchone()
                body = result[0] if result else None
        if not body:
            if proactive:
                db.execute("UPDATE contact_drafts SET body=NULL WHERE check_id=?", (row["check_id"],))
            db.execute("UPDATE deliveries SET state='skipped',reason='stale' WHERE id=?", (row["id"],))
            return {}
        db.execute("UPDATE deliveries SET state='sending',attempts=attempts+1 WHERE id=?", (row["id"],))
        return dict(row) | {"body":body}


def settle(store, item, state, delay=0):
    with store._transaction(write=True) as db:
        row = db.execute("SELECT * FROM deliveries WHERE id=? AND state='sending'",
                         (item["id"],)).fetchone()
        if not row:
            return
        turn = row["turn_id"]
        if state == "rate_limited":
            state = "queued" if row["attempts"] < 3 else "failed"
        if row["kind"] == "initiative" and state == "sent":
            turn = publish(store, db, row["channel"], item["body"])
        if state != "queued" and row["check_id"] is not None:
            db.execute("UPDATE contact_drafts SET body=NULL WHERE check_id=?", (row["check_id"],))
        db.execute("""UPDATE deliveries SET state=?,due=?,turn_id=?,reason=? WHERE id=?""",
                   (state,store.life.clock()+delay,turn,"rate_limit" if delay else "",item["id"]))


async def dispatch(runtime, bot):
    item = await runtime.write(claim,runtime.store,bot.route,bot.channel)
    if not item:
        return item is not None
    try:
        state, delay = await bot.send(item["body"],item["remote_id"])
    except Exception:
        # A timeout can occur after a platform has already displayed the message.
        state, delay = "unknown", 0
    await runtime.write(settle,runtime.store,item,state,delay)
    runtime.notify()
    return True


async def run(runtime, bot):
    while True:
        runtime.delivery_ready.clear()
        try:
            while await dispatch(runtime, bot):
                pass
            await asyncio.wait_for(runtime.delivery_ready.wait(),timeout=5)
        except TimeoutError:
            continue
        except Exception as exc:
            log.warning("Delivery unavailable (%s)",type(exc).__name__)
            await asyncio.sleep(5)
