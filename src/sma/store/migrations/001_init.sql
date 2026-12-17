CREATE TABLE incidents (
  id            TEXT PRIMARY KEY,
  source        TEXT NOT NULL,
  kind          TEXT NOT NULL,

  container     TEXT,
  observed      TEXT NOT NULL,
  status        TEXT NOT NULL CHECK (status IN ('active', 'closed')),
  stage         TEXT,
  conclusion    TEXT,
  outcome       TEXT,

  detected_at   TEXT NOT NULL,
  closed_at     TEXT,
  recovered_at  TEXT
);

CREATE UNIQUE INDEX one_active_per_container
  ON incidents(container) WHERE status = 'active';


CREATE TABLE actions (
  id                 INTEGER PRIMARY KEY,
  incident_id        TEXT NOT NULL REFERENCES incidents(id),
  container          TEXT NOT NULL,
  kind               TEXT NOT NULL CHECK (kind IN ('restart', 'recreate', 'rebuild')),
  requested_by       TEXT NOT NULL CHECK (requested_by IN ('agent', 'user')),
  approval_mode      TEXT NOT NULL CHECK (approval_mode IN ('auto', 'required')),
  status             TEXT NOT NULL,

  discord_message_id TEXT,
  expires_at         TEXT,
  requested_at       TEXT NOT NULL,
  decided_at         TEXT,
  started_at         TEXT,
  finished_at        TEXT,
  rollback_ref       TEXT,
  error              TEXT
);
CREATE INDEX actions_recent ON actions(container, finished_at);


CREATE TABLE tool_calls (
  id           INTEGER PRIMARY KEY,
  incident_id  TEXT REFERENCES incidents(id),
  tool         TEXT NOT NULL,
  command      TEXT NOT NULL,
  exit_code    INTEGER,
  duration_ms  INTEGER,
  output       TEXT,
  called_at    TEXT NOT NULL
);
CREATE INDEX tool_calls_by_incident ON tool_calls(incident_id);


CREATE TABLE llm_calls (
  id             INTEGER PRIMARY KEY,
  incident_id    TEXT REFERENCES incidents(id),
  purpose        TEXT NOT NULL,
  model          TEXT NOT NULL,
  input_tokens   INTEGER NOT NULL,
  output_tokens  INTEGER NOT NULL,
  cost_usd       REAL,
  called_at      TEXT NOT NULL
);
CREATE INDEX llm_calls_by_incident ON llm_calls(incident_id);


CREATE TABLE settings (
  container  TEXT NOT NULL DEFAULT '',
  key        TEXT NOT NULL,
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (container, key)
);


CREATE TABLE schedules (
  id          INTEGER PRIMARY KEY,
  cron        TEXT NOT NULL,
  note        TEXT,
  enabled     INTEGER NOT NULL DEFAULT 1,
  last_run_at TEXT,
  created_at  TEXT NOT NULL
);


CREATE TABLE port_samples (
  container  TEXT NOT NULL,
  port       INTEGER NOT NULL,
  ms         INTEGER,
  sampled_at TEXT NOT NULL
);
CREATE INDEX port_samples_recent ON port_samples(container, port, sampled_at);