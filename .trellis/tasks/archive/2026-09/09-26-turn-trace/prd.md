# Turn trace: per-step timings and runtime internals for the thinking panel

Child of `09-26-product-v0-1` (read its `prd.md` first, requirement S8). Depends on `09-26-interview-runs-api`.

## Goal

Preserve every existing per-stage timing measurement when the interview runs behind the web layer, attribute each measurement to the run and turn it belongs to, record what the runtime observed and decided on each turn, persist all of it per run, and expose it through an API so the interview page can render a collapsible "thinking" panel. The owner optimises the pipeline from these numbers; nothing may be dropped or hidden.

## Requirements

- R1 Timing capture: every `diagnostics.observe(stage, reason, attempts, elapsed_ms)` emitted while a run is being processed is captured with `run_id`, `turn_seq` (the user turn being processed, or the turn that submitted a background job), `background: bool`, `thread_role` (`turn` | `judge` | `observation` | `report`), and a wall-clock timestamp. Capture works through a logging handler on the diagnostics logger plus a `contextvars.ContextVar` naming the active trace; the CLI keeps printing to stderr exactly as today.
- R2 Background attribution: `JudgeRunner.submit` and `ObservationRunner.submit` run their futures inside `contextvars.copy_context()` so measurements from worker threads carry the submitting turn's trace. Verify there is no behaviour change (existing runner tests stay green).
- R3 Coverage audit: list every `observe`/`measured` call site in `socionics_agent/interview/` and confirm each pipeline stage of a turn is timed: routing, expression/response composition, fact extraction, draft handling, observation extraction submit/drain, judge submit/drain, gate evaluation, probe selection, shadow posterior, store commit, plus a new `turn_total` measured around `handle_user_input`/`start`/`submit_narrative`. Add `measured(...)` where a stage is missing; never remove or rename an existing stage code.
- R4 Internals snapshot per turn, computed after the turn commits by diffing the state before and after: new accepted facts (situation, actual_action, outcome, life_domain), withdrawn or revised facts, new element observations (id, element, attitude, dimension_marker, confidence, source_kind, evidence_span), gate result (open, missing, next_probe_targets), planner decision (probe item id, element, prompt style, contrast key, or `generic`), judgements recorded (top3, pairwise notes, confidence, undecided_between, cited count), shadow posterior (top3, entropy, margin), substitution hints, response kind and whether expression fell back, runtime status, error code. Background results that land on a later turn's drain are reported on that later turn.
- R5 Persistence in the run's private directory (same permissions as the store): `trace.jsonl` (append-only timing records, content-free -- a true append, never a rewrite) and `thinking/<seq>.json` (the per-turn internals, contains evidence spans and fact text, owner-only). The database stores nothing about the trace at all; a per-run count, where needed, is derived from `trace.jsonl`'s line count rather than kept as separate state to keep in sync. `report` stages from `09-26-report-generation` append to the same `trace.jsonl` with `turn_seq = null`.
- R6 API: `GET /api/runs/{run_id}/trace?after_seq=<n>&after_record=<k>` → `{turns: [{seq, timings: [{stage, reason, attempts, elapsed_ms, background, thread_role, at, turn_seq}], summary, internals?}], records: [...trace.jsonl records after the k-th line...], records_total: <int>, visibility}`. A turn's `timings` holds only the records captured while *that* turn's own processing drained the trace buffer (`turn_seq == seq`); a judge/observation call submitted by that turn but only finishing during a later one is never written back into this turn's own entry, but it is always in `records` (each entry carries its own `turn_seq`, so a client can attach it to the right turn) and always folded into that turn's `summary` (R7). Visibility from `SOCIONICS_WEB_THINKING_PANEL` = `full` (default) | `timings` (internals omitted) | `off` (403 `thinking_panel_disabled`). Owner-only like every run endpoint.
- R7 Summary line per turn for the panel header: total wall time, provider-call count (measurements whose stage names a provider call), slowest stage. Computed server-side, at request time, over that turn's own persisted records plus every `trace.jsonl` record sharing its `turn_seq` (so a late-arriving background call is counted even though it is never written back into an earlier turn's own file) so the frontend stays dumb.
- R8 Zero behaviour change: with tracing inactive (CLI, tests without a trace), the runtime output is byte-identical; the shadow-guarantee import test and planner parity tests stay green.

## Constraints

- No new provider calls. No change to what the interview says.
- The trace must never be the reason a turn fails: capture and persistence errors are logged with `observe("trace", "failed")` and swallowed.
- Content-free vs owner-only split is strict: `trace.jsonl` may be exported for research later; `thinking/*.json` may not.

## Acceptance Criteria

- [ ] AC1 For one fake-adapter turn processed through the registry, the captured stage set equals the set printed by the CLI diagnostics formatter for the same turn (test captures both).
- [ ] AC2 Judge and observation measurements from worker threads carry the submitting turn's `seq` and `background=true`.
- [ ] AC3 `thinking/<seq>.json` for a turn that accepted a fact lists that fact and its observations with verbatim spans; a later turn where a judgement drains lists the judgement with its top3.
- [ ] AC4 `trace.jsonl` contains no text fields other than stage/reason codes (test asserts the allowed key set).
- [ ] AC5 API visibility modes behave as specified; non-owner 404.
- [ ] AC6 `turn_total` exists for every processed turn and is ≥ the sum of its non-overlapping child stages' maximum.
- [ ] AC7 CLI `interview` stderr diagnostics unchanged (existing test), full suite green.
