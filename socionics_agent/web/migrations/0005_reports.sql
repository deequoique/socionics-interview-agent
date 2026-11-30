-- Report generation status/metadata (09-26-report-generation PRD R7).
-- The report card itself (claims, verbatim quotes) lives at
-- <run dir>/report.json, never in this database -- only status/metadata
-- columns here, mirroring how imports/runs already keep their own text out
-- of SQLite.
CREATE TABLE reports (
    run_id TEXT PRIMARY KEY REFERENCES test_runs(run_id),
    -- pending: enqueued, not yet started; running: a worker is generating
    -- (or retrying) it; ready: report.json is written and current;
    -- failed: every attempt was exhausted.
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    type_code TEXT,
    verdict_kind TEXT,
    share REAL,
    samples_valid INTEGER,
    samples_total INTEGER,
    document_digest TEXT,
    model TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
