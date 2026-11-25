-- SimLab 数据库结构 v1
-- 约定：run_id 字符串；t 为 Unix 时间戳（秒）；telemetry 主键用 tick 避免浮点碰撞。

CREATE TABLE IF NOT EXISTS runs (
    run_id        TEXT PRIMARY KEY,
    seed          INTEGER,
    client_tag    TEXT,
    server_tag    TEXT,
    git_commit    TEXT,
    start_ts      REAL NOT NULL,
    end_ts        REAL,
    outcome       TEXT,                  -- running/success/partial/failed/timeout/crashed/aborted
    success_count INTEGER NOT NULL DEFAULT 0,
    failed_count  INTEGER NOT NULL DEFAULT 0,
    total_count   INTEGER NOT NULL DEFAULT 0,
    duration_s    REAL,
    path_length_m REAL,
    notes         TEXT
);

CREATE TABLE IF NOT EXISTS tasks (
    run_id     TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    item_id    TEXT,
    kind       TEXT NOT NULL,
    outcome    TEXT,                     -- pending/success/failed/skipped
    t_start    REAL,
    t_end      REAL,
    retries    INTEGER NOT NULL DEFAULT 0,
    detail     TEXT,
    PRIMARY KEY (run_id, seq),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS telemetry (
    run_id    TEXT NOT NULL,
    tick      INTEGER NOT NULL,
    t         REAL,
    x         REAL,
    y         REAL,
    yaw       REAL,
    phase     TEXT,
    progress  TEXT,
    speed_lin REAL,
    speed_ang REAL,
    carrying  INTEGER,
    PRIMARY KEY (run_id, tick),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS events (
    run_id  TEXT NOT NULL,
    seq     INTEGER NOT NULL,
    t       REAL,
    type    TEXT NOT NULL,
    payload TEXT,
    PRIMARY KEY (run_id, seq),
    FOREIGN KEY (run_id) REFERENCES runs(run_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_runs_seed ON runs(seed);
CREATE INDEX IF NOT EXISTS idx_runs_outcome ON runs(outcome);
CREATE INDEX IF NOT EXISTS idx_runs_start ON runs(start_ts);
CREATE INDEX IF NOT EXISTS idx_tasks_kind ON tasks(kind);
CREATE INDEX IF NOT EXISTS idx_events_type ON events(type);

PRAGMA user_version = 1;
