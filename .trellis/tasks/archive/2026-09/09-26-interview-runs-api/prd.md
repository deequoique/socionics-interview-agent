# Interview runs API: run registry, turns, transcript, resume, history

Child of `09-26-product-v0-1` (read its `prd.md` first). Depends on `09-26-auth-and-users`.

## Goal

Put the existing fact-gated interview runtime behind authenticated HTTP endpoints so that a logged-in user can start an interview, send turns, read the transcript, leave and come back to continue, finish, and see their history. The runtime itself is not changed; the web layer owns run identity, ownership, resumption and concurrency.

## Requirements

- R1 Table (migration `0003_runs.sql`): `test_runs(run_id PK, user_id FK, kind, status, created_at, updated_at, started_at, finished_at, abandoned_at, last_seq, final_report_json)` and `run_turns(run_id, seq, client_turn_id, received_at, started_at, finished_at, error_code, PRIMARY KEY(run_id, seq), UNIQUE(run_id, client_turn_id))`. `kind` is `interview` in 0.1. `final_report_json` holds the runtime's `final_report` from `safe_summary()` at completion (safe dict, no spans).
- R2 Run ids are server-generated: `run_<yyyymmdd>_<12 hex>` and validated against the private store's id rules. The run's private state lives in `SOCIONICS_CHECKPOINT_DIR/<run_id>` through the existing `PrivateInterviewStore`; the database never holds transcript text.
- R3 Endpoints under `/api` (all require `current_user`; create requires `require_consented_user`; every run endpoint returns 404 `run_not_found` for a run the user does not own):
  - `POST /runs` (multipart form; optional import fields are defined by `09-26-questionnaire-import`, this child accepts none) → 201 `{run_id, status}`; if the user already has an unfinished interview run, respond 200 with that run instead of creating another.
  - `GET /runs` → history, newest first: `run_id, kind, status, created_at, finished_at, turn_count, report: null` (the report field is filled by `09-26-report-generation`).
  - `GET /runs/active` → the unfinished run or 204.
  - `GET /runs/{run_id}` → `{run_id, status, busy, sequence, accepted_event_count, judgement_count, gate_open, started_at, finished_at}` from `safe_summary()` (never spans or ids of candidates).
  - `GET /runs/{run_id}/transcript?after=<seq>&wait=<seconds>` → `{turns: [{seq, speaker, text, created_at}], last_seq, status, busy}`; long-polls up to `min(wait, SOCIONICS_WEB_POLL_WAIT_SECONDS)` (default 20) when nothing is newer than `after`.
  - `POST /runs/{run_id}/turns {text, client_turn_id}` → 202 `{seq}`; duplicates by `client_turn_id` return 200 with the original `seq`; 409 `turn_in_progress` while a turn is processing; 409 `run_not_active` once completed or abandoned; text bounded to 4000 characters.
  - `POST /runs/{run_id}/finish` → routes the existing `:finish` command through the coordinator, same response shape as a turn.
  - `POST /runs/{run_id}/abandon` → marks `abandoned_at`, closes and evicts the coordinator; the private store is kept.
- R4 Run registry: one in-process `RunRegistry` on `app.state`. `acquire(run_id)` returns a handle holding the coordinator (built through `build_interview_adapters(config.interview_adapter())`, `resume=True` when the store already exists), a per-run lock, `busy`, `last_used`. Turns run on a worker thread under the lock; the request returns as soon as the turn is queued. A background sweeper closes coordinators idle longer than `SOCIONICS_WEB_RUN_IDLE_SECONDS` (default 900); app shutdown closes all.
- R5 Transcript projection: from `InterviewState.turns`, keep `speaker in {user, assistant}`, drop `turn_kind in {verification, system}` and every `[fact_verification]`-prefixed turn, drop `source_span`; `seq` is the turn's `sequence`. Text is returned only to the owner.
- R6 Status mapping: `completed` → `completed`; `abandoned_at` set → `abandoned`; everything else → `active` with the runtime status exposed as `runtime_status` for the thinking panel.
- R7 Completion hook: when a turn leaves the state `completed`, the registry updates `test_runs` (`finished_at`, `final_report_json`) and calls every registered `RunCompletedHook(run_id)` (report generation registers one later). Hooks never raise into the turn path.
- R8 Timing: `run_turns` records `received_at`, `started_at`, `finished_at` and `error_code` for every turn (wall clock only; stage timings are `09-26-turn-trace`).
- R9 The coordinator's `calibration_export` behaviour is untouched; `context=ConversationContext(style=config.interview_style())` as in the CLI.

## Constraints

- Do not modify `InterviewCoordinator` behaviour; if a hook point is needed, add it as an optional callback with a no-op default and cover it with a test.
- Single process only; document it. No SSE/WebSocket in 0.1.
- All limits and waits come from environment variables with comments in `.env.example`.

## Acceptance Criteria

- [ ] AC1 With fake adapters: create → `start()` opening appears in the transcript → post 3 turns → each appears with the assistant reply → finish → status `completed` → `GET /runs` lists it with `turn_count`.
- [ ] AC2 Evict the coordinator through the sweeper (idle seconds set to 0 in the test) → next transcript request resumes from the store, returns every previous turn, and a further turn works.
- [ ] AC3 Duplicate `client_turn_id` → 200 with the same `seq` and no extra turn; posting while busy → 409.
- [ ] AC4 Long-poll returns within `wait` with an empty list when nothing arrives, and immediately when a turn lands (test uses a small wait and a fake turn injected under the lock).
- [ ] AC5 Non-owner → 404 on every run endpoint; unconsented user → 403 on create; second `POST /runs` while one is unfinished → 200 with the same run.
- [ ] AC6 Transcript never contains `[fact_verification]` lines, system turns or `source_span` fields; run detail never contains evidence spans or candidate ids.
- [ ] AC7 Completion hook called exactly once per run, after `final_report_json` is stored; a raising hook is logged and does not fail the turn.
- [ ] AC8 Full suite green.
