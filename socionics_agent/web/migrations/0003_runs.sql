-- Interview runs: run registry and per-turn timing ledger. See
-- .trellis/tasks/09-26-interview-runs-api/prd.md R1.
-- Neither table ever stores transcript text, questionnaire text, or report
-- text -- that all lives in the private interview store
-- (SOCIONICS_CHECKPOINT_DIR/<run_id>, see socionics_agent/interview/store.py).
-- ``status`` here is the coarse, web-level mapping (active/completed/
-- abandoned, PRD R6); the live runtime status is read from the coordinator
-- at request time, never persisted.
CREATE TABLE test_runs (
    run_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    abandoned_at TEXT,
    last_seq INTEGER NOT NULL DEFAULT 0,
    final_report_json TEXT
);

CREATE INDEX idx_test_runs_user_id ON test_runs(user_id, created_at);

-- One row per submitted turn (including :finish); ``seq`` is a per-run
-- request counter used for client_turn_id idempotency, distinct from the
-- transcript's own per-turn sequence numbers (see transcript.py).
CREATE TABLE run_turns (
    run_id TEXT NOT NULL REFERENCES test_runs(run_id),
    seq INTEGER NOT NULL,
    client_turn_id TEXT,
    received_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error_code TEXT,
    PRIMARY KEY (run_id, seq),
    UNIQUE (run_id, client_turn_id)
);
