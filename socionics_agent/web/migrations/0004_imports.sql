-- Questionnaire import metadata (09-26-questionnaire-import PRD R3/R4).
-- Outcome/flags/status only -- the imported text itself lives in
-- <checkpoint dir>/<run_id>/import.json (see socionics_agent/web/imports.py),
-- never in this database.
CREATE TABLE imports (
    run_id TEXT PRIMARY KEY REFERENCES test_runs(run_id),
    format TEXT NOT NULL,
    outcome TEXT NOT NULL,
    question_count INTEGER NOT NULL,
    flags_json TEXT NOT NULL,
    -- pending: not yet extracted; done/failed: the background extraction
    -- job finished; skipped: an ``unrecognized`` import has no structured
    -- answers to extract from.
    extraction_status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
