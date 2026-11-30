# Implementation plan: interview runs API

Ordering: after `09-26-auth-and-users`.

1. Migration `0003_runs.sql`; query helpers for `test_runs` and `run_turns`.
2. `run_ids.py` + `transcript.py` with pure unit tests (projection filters, status mapping).
3. `run_registry.py`: handle, acquire/resume, worker submission, sweeper, completion hooks; tests with fake adapters and a temporary checkpoint dir (AC2, AC3, AC7).
4. `runs.py` router; wire into `create_app`; env vars `SOCIONICS_WEB_POLL_WAIT_SECONDS`, `SOCIONICS_WEB_RUN_IDLE_SECONDS`, `SOCIONICS_WEB_TURN_WORKERS` in `config.py` and `.env.example`.
5. End-to-end tests through the HTTP test client (AC1, AC4, AC5, AC6).
6. README: single-process note and the resume behaviour.
7. Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

Review gate: no change to `InterviewCoordinator` semantics (diff limited to an optional callback if any); no transcript text in the database; every run endpoint passes through `owned_run`.

Rollback point: one commit.
