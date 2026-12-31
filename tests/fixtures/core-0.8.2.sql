BEGIN TRANSACTION;
CREATE TABLE answer_history (
    turn_id TEXT NOT NULL REFERENCES turns(id),
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    PRIMARY KEY (turn_id,version)
);
CREATE TABLE answer_metrics (
    turn_id TEXT NOT NULL REFERENCES turns(id),
    version INTEGER NOT NULL,
    attempt_id TEXT NOT NULL REFERENCES usage(attempt_id),
    elapsed_ms REAL NOT NULL CHECK(elapsed_ms>=0),
    window_limit INTEGER NOT NULL,
    PRIMARY KEY (turn_id,version)
);
CREATE TABLE answer_notes (
 turn_id TEXT NOT NULL REFERENCES turns(id), version INTEGER NOT NULL, note TEXT NOT NULL,
 PRIMARY KEY(turn_id,version)
);
CREATE TABLE attachments (
 turn_id TEXT PRIMARY KEY REFERENCES turns(id), name TEXT NOT NULL,
 mime TEXT NOT NULL, data BLOB NOT NULL
);
CREATE TABLE blocked_tasks (
    purpose TEXT PRIMARY KEY, reason TEXT NOT NULL, at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE channel_inputs(
    turn_id TEXT PRIMARY KEY REFERENCES turns(id),
    channel TEXT NOT NULL CHECK(channel IN ('qq','wechat')),
    route TEXT NOT NULL, remote_id TEXT NOT NULL,
    UNIQUE(channel,route,remote_id)
);
CREATE TABLE contact_drafts (
    check_id INTEGER PRIMARY KEY REFERENCES contact_reviews(check_id) ON DELETE CASCADE,
    attempt_id TEXT UNIQUE NOT NULL REFERENCES usage(attempt_id),
    expires REAL NOT NULL,
    body TEXT
);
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
CREATE TABLE cost_holds (
    attempt_id TEXT PRIMARY KEY REFERENCES usage(attempt_id),
    unit TEXT NOT NULL, ceiling INTEGER NOT NULL
);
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
CREATE TABLE delivery_routes (
    channel TEXT PRIMARY KEY, route TEXT NOT NULL
);
CREATE TABLE deployment (
    id INTEGER PRIMARY KEY CHECK(id=1),
    mode TEXT NOT NULL CHECK(mode IN ('mock','integration'))
, edits INTEGER NOT NULL DEFAULT 0, memory_paused INTEGER NOT NULL DEFAULT 0);
INSERT INTO "deployment" VALUES(1,'integration',1,0);
CREATE TABLE events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id)
, message_id TEXT REFERENCES messages(id), attempt_id TEXT);
INSERT INTO "events" VALUES(1,'message.created','6325f6d725fb4b5ba1f7e6ed69a4bcd0','ef070381b01b4f9eb1f2808ae3bb963c',NULL);
INSERT INTO "events" VALUES(2,'turn.started','6325f6d725fb4b5ba1f7e6ed69a4bcd0',NULL,'17e7697fe0da4adaac4a5a4470eb492f');
INSERT INTO "events" VALUES(3,'message.created','6325f6d725fb4b5ba1f7e6ed69a4bcd0','c7b5d839f24e4f399a71ff052749f6e2','17e7697fe0da4adaac4a5a4470eb492f');
INSERT INTO "events" VALUES(4,'turn.completed','6325f6d725fb4b5ba1f7e6ed69a4bcd0',NULL,'17e7697fe0da4adaac4a5a4470eb492f');
INSERT INTO "events" VALUES(5,'message.created','20e970a841db43ed9866069e807df4c0','6e794ca6e431459c9411669bfd9ba2cf',NULL);
INSERT INTO "events" VALUES(6,'turn.started','20e970a841db43ed9866069e807df4c0',NULL,'cd09c19f52274c3a8493fb549e08ba9f');
INSERT INTO "events" VALUES(7,'message.created','20e970a841db43ed9866069e807df4c0','11170272d1c144b3b76b359815b71eca','cd09c19f52274c3a8493fb549e08ba9f');
INSERT INTO "events" VALUES(8,'turn.completed','20e970a841db43ed9866069e807df4c0',NULL,'cd09c19f52274c3a8493fb549e08ba9f');
INSERT INTO "events" VALUES(9,'message.created','f71faacabedd4b6693fec25df6f4ab02','ca30b7ecbe604be6b04558daf4df8b49',NULL);
INSERT INTO "events" VALUES(10,'turn.started','f71faacabedd4b6693fec25df6f4ab02',NULL,'7494f5d9d6f641fa9c23452287a968e4');
INSERT INTO "events" VALUES(11,'message.created','f71faacabedd4b6693fec25df6f4ab02','dcae50b320374a298151138e4afd0bb5','7494f5d9d6f641fa9c23452287a968e4');
INSERT INTO "events" VALUES(12,'turn.completed','f71faacabedd4b6693fec25df6f4ab02',NULL,'7494f5d9d6f641fa9c23452287a968e4');
INSERT INTO "events" VALUES(13,'message.deleted','f71faacabedd4b6693fec25df6f4ab02','ca30b7ecbe604be6b04558daf4df8b49','7494f5d9d6f641fa9c23452287a968e4');
INSERT INTO "events" VALUES(14,'message.deleted','f71faacabedd4b6693fec25df6f4ab02','dcae50b320374a298151138e4afd0bb5','7494f5d9d6f641fa9c23452287a968e4');
CREATE TABLE followups (
    id INTEGER PRIMARY KEY REFERENCES contact_reviews(check_id) ON DELETE CASCADE,
    task TEXT NOT NULL CHECK(task IN ('review','calendar','todo','memory','diary')),
    due REAL NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','claimed','completed','cancelled','expired','skipped')),
    reason TEXT,
    result_id INTEGER UNIQUE REFERENCES life_checks(id) ON DELETE SET NULL
);
CREATE TABLE life (
    id INTEGER PRIMARY KEY CHECK(id=1),
    revision INTEGER NOT NULL DEFAULT 0,
    config TEXT,
    start_ordinal INTEGER NOT NULL DEFAULT 0,
    last_contact REAL,
    mood_due REAL,
    keepalive_due REAL
);
INSERT INTO "life" VALUES(1,0,NULL,0,NULL,NULL,NULL);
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
CREATE TABLE memory_exports (
    id TEXT PRIMARY KEY NOT NULL,
    turn_id TEXT NOT NULL UNIQUE REFERENCES turns(id),
    due_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN (
        'pending','in_flight','delivered','skipped','unknown','failed'
    ))
, answer_version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE messages (
    seq INTEGER PRIMARY KEY,
    id TEXT UNIQUE NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    role TEXT NOT NULL CHECK(role IN ('user','assistant')),
    content TEXT NOT NULL,
    source TEXT NOT NULL,
    external_id TEXT,
    reply_to TEXT REFERENCES messages(id),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    -- Keep the original receipt even after the replay log has been pruned.
    event_id INTEGER UNIQUE NOT NULL, version INTEGER NOT NULL DEFAULT 1, deleted INTEGER NOT NULL DEFAULT 0,
    UNIQUE(source, external_id),
    UNIQUE(turn_id, role)
);
INSERT INTO "messages" VALUES(1,'ef070381b01b4f9eb1f2808ae3bb963c','6325f6d725fb4b5ba1f7e6ed69a4bcd0','user','第一条：今天下雨了，我没带伞。','phone','c1',NULL,'2026-12-30T21:42:26.365Z',1,1,0);
INSERT INTO "messages" VALUES(2,'c7b5d839f24e4f399a71ff052749f6e2','6325f6d725fb4b5ba1f7e6ed69a4bcd0','assistant','记得买把伞。','core',NULL,'ef070381b01b4f9eb1f2808ae3bb963c','2026-12-30T21:42:26.371Z',3,1,0);
INSERT INTO "messages" VALUES(3,'6e794ca6e431459c9411669bfd9ba2cf','20e970a841db43ed9866069e807df4c0','user','你说得对','phone','c2','c7b5d839f24e4f399a71ff052749f6e2','2026-12-30T21:42:26.375Z',5,1,0);
INSERT INTO "messages" VALUES(4,'11170272d1c144b3b76b359815b71eca','20e970a841db43ed9866069e807df4c0','assistant','嗯。','core',NULL,'6e794ca6e431459c9411669bfd9ba2cf','2026-12-30T21:42:26.379Z',7,1,0);
INSERT INTO "messages" VALUES(5,'ca30b7ecbe604be6b04558daf4df8b49','f71faacabedd4b6693fec25df6f4ab02','user','','telegram','c3',NULL,'2026-12-30T21:42:26.398Z',9,2,1);
INSERT INTO "messages" VALUES(6,'dcae50b320374a298151138e4afd0bb5','f71faacabedd4b6693fec25df6f4ab02','assistant','','core',NULL,'ca30b7ecbe604be6b04558daf4df8b49','2026-12-30T21:42:26.401Z',11,2,1);
CREATE TABLE mood_contacts (
    ordinal INTEGER PRIMARY KEY REFERENCES turns(ordinal),
    message_id TEXT NOT NULL UNIQUE REFERENCES messages(id),
    at REAL NOT NULL,
    signal TEXT NOT NULL,
    note_threshold REAL
);
CREATE TABLE mood_jobs (
    ordinal INTEGER PRIMARY KEY REFERENCES mood_contacts(ordinal) ON DELETE CASCADE,
    model_ref TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('queued','running','applied','failed','skipped','interrupted')),
    attempt_id TEXT UNIQUE REFERENCES usage(attempt_id),
    change_json TEXT
);
CREATE TABLE owner_controls (
    id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, settings TEXT NOT NULL
);
INSERT INTO "owner_controls" VALUES(1,0,'{}');
CREATE TABLE regenerations (
    attempt_id TEXT PRIMARY KEY NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    binding TEXT NOT NULL,
    request_id TEXT NOT NULL,
    base_version INTEGER NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'queued','running','completed','cancelled','interrupted','failed'
    )),
    UNIQUE(turn_id,binding,request_id)
);
CREATE TABLE replacements (
 turn_id TEXT PRIMARY KEY REFERENCES turns(id), original TEXT NOT NULL, version INTEGER NOT NULL
);
CREATE TABLE rolling_summary (
    id INTEGER PRIMARY KEY CHECK(id=1),
    model_ref TEXT NOT NULL,
    through_seq INTEGER NOT NULL REFERENCES messages(seq),
    text TEXT NOT NULL
);
CREATE TABLE telegram_inputs(
    turn_id TEXT PRIMARY KEY REFERENCES turns(id), route TEXT NOT NULL
);
CREATE TABLE telegram_offsets(route TEXT PRIMARY KEY, offset INTEGER NOT NULL);
CREATE TABLE tool_calls (
    action_key TEXT PRIMARY KEY NOT NULL,
    generation_id TEXT NOT NULL REFERENCES usage(attempt_id),
    attempt_id TEXT NOT NULL UNIQUE REFERENCES usage(attempt_id),
    next_attempt TEXT UNIQUE REFERENCES usage(attempt_id),
    name TEXT NOT NULL,
    audit_id TEXT,
    state TEXT NOT NULL CHECK(state IN ('in_flight','completed','failed','unknown')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
, decision TEXT
                        CHECK(decision IN ('approved','denied','expired')));
INSERT INTO "tool_calls" VALUES('k1','17e7697fe0da4adaac4a5a4470eb492f','17e7697fe0da4adaac4a5a4470eb492f',NULL,'mcp.weather.forecast','au1','completed','2026-12-30T21:42:26.370Z',NULL);
CREATE TABLE turns (
    ordinal INTEGER PRIMARY KEY,
    id TEXT UNIQUE NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'queued','running','completed','cancelled','interrupted','failed'
    )),
    attempt_id TEXT UNIQUE
, memory_disabled INTEGER NOT NULL DEFAULT 0, error_code TEXT);
INSERT INTO "turns" VALUES(1,'6325f6d725fb4b5ba1f7e6ed69a4bcd0','completed','17e7697fe0da4adaac4a5a4470eb492f',0,NULL);
INSERT INTO "turns" VALUES(2,'20e970a841db43ed9866069e807df4c0','completed','cd09c19f52274c3a8493fb549e08ba9f',0,NULL);
INSERT INTO "turns" VALUES(3,'f71faacabedd4b6693fec25df6f4ab02','completed','7494f5d9d6f641fa9c23452287a968e4',1,NULL);
CREATE TABLE usage (
    attempt_id TEXT PRIMARY KEY NOT NULL,
    turn_id TEXT NOT NULL REFERENCES turns(id),
    model_ref TEXT NOT NULL,
    recall_state TEXT NOT NULL CHECK(recall_state IN ('ok','empty','unavailable')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending','settled')),
    model TEXT, stop TEXT, unit TEXT,
    input INTEGER, cache_read INTEGER, cache_write INTEGER, output INTEGER,
    amount_micros INTEGER
, first_delta_ms INTEGER, upstream TEXT, charges TEXT, purpose TEXT NOT NULL DEFAULT 'chat'
    CHECK(purpose IN ('chat','summary','mood','outreach','draft')));
INSERT INTO "usage" VALUES('17e7697fe0da4adaac4a5a4470eb492f','6325f6d725fb4b5ba1f7e6ed69a4bcd0','site::m','empty','2026-12-30T21:42:26.370Z','settled','m','tool_use','CNY',10,0,0,5,100,NULL,NULL,NULL,'chat');
CREATE INDEX queue ON turns(ordinal) WHERE state='queued';
CREATE UNIQUE INDEX single_running ON turns(state) WHERE state='running';
CREATE INDEX usage_pending ON usage(state) WHERE state='pending';
CREATE INDEX usage_turn ON usage(turn_id);
CREATE INDEX exports_due ON memory_exports(due_at) WHERE state='pending';
CREATE UNIQUE INDEX export_prefix ON memory_exports(substr(id,1,16));
CREATE INDEX exports_in_flight ON memory_exports(id) WHERE state='in_flight';
CREATE VIEW export_status AS
    SELECT e.id,e.turn_id,e.due_at,e.state,e.answer_version AS version,
        (e.state IN ('delivered','unknown','in_flight')
         AND (a.deleted OR e.answer_version != a.version)) AS needs_review
    FROM memory_exports e JOIN messages a ON a.turn_id=e.turn_id AND a.role='assistant';
CREATE VIEW ready_exports AS
    SELECT e.* FROM memory_exports e JOIN turns t ON e.turn_id=t.id
    JOIN messages a ON a.turn_id=t.id AND a.role='assistant'
    WHERE e.state='pending' AND t.state='completed' AND t.memory_disabled=0
        AND a.deleted=0 AND a.version=e.answer_version;
CREATE VIEW usage_details AS
    SELECT rowid AS position,*,state AS billing,
           1.0 * cache_read / NULLIF(input + cache_write + cache_read, 0) AS cache_ratio
    FROM usage;
CREATE TRIGGER invalidate_summary AFTER UPDATE OF version ON messages
WHEN OLD.role='assistant' AND NEW.version!=OLD.version
BEGIN
    DELETE FROM rolling_summary WHERE through_seq>=OLD.seq;
END;
CREATE INDEX unresolved_tools ON tool_calls(state) WHERE state='unknown';
CREATE INDEX life_recent ON life_checks(at);
CREATE INDEX life_proposals ON life_checks(kind, id) WHERE outcome='proposed';
CREATE INDEX latest_reply ON messages(seq DESC) WHERE role='assistant' AND deleted=0;
CREATE INDEX usage_created_at ON usage(created_at);
CREATE INDEX contact_proposals ON contact_reviews(check_id) WHERE action='contact';
CREATE UNIQUE INDEX one_pending ON followups(state) WHERE state='pending';
CREATE INDEX ccr_alerts ON messages(seq) WHERE role='assistant' AND source='initiative:cynthia';
CREATE INDEX ready_deliveries ON deliveries(channel,id) WHERE state='queued';
DELETE FROM "sqlite_sequence";
INSERT INTO "sqlite_sequence" VALUES('events',14);
PRAGMA user_version=17;
COMMIT;
