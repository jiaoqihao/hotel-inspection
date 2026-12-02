BEGIN IMMEDIATE;
ALTER TABLE badge_wecom_config RENAME TO badge_wecom_config_v7;
CREATE TABLE badge_wecom_config (
    id INTEGER PRIMARY KEY, channel TEXT NOT NULL UNIQUE CHECK(channel IN ('voice','camera','phone')),
    secret BLOB, clock TEXT NOT NULL DEFAULT '09:00', enabled INTEGER NOT NULL DEFAULT 0,
    instructions TEXT NOT NULL DEFAULT ''
);
INSERT INTO badge_wecom_config(id,channel,secret,clock,enabled)
SELECT id,'voice',secret,clock,enabled FROM badge_wecom_config_v7;
INSERT INTO badge_wecom_config(id,channel) VALUES(2,'camera'),(3,'phone');
DROP TABLE badge_wecom_config_v7;
ALTER TABLE badge_wecom_runs RENAME TO badge_wecom_runs_v7;
CREATE TABLE badge_wecom_runs (
    id INTEGER PRIMARY KEY, channel TEXT NOT NULL DEFAULT 'voice' CHECK(channel IN ('voice','camera','phone')),
    day TEXT NOT NULL, revision INTEGER NOT NULL, snapshot TEXT NOT NULL, parts TEXT NOT NULL,
    sent INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
    next_try REAL NOT NULL DEFAULT 0, info TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL,
    UNIQUE(channel,day,revision)
);
INSERT INTO badge_wecom_runs(id,day,revision,snapshot,parts,sent,state,attempts,next_try,info,updated)
SELECT id,day,revision,snapshot,parts,sent,state,attempts,next_try,info,updated FROM badge_wecom_runs_v7;
DROP TABLE badge_wecom_runs_v7;
PRAGMA user_version=8;
COMMIT;
