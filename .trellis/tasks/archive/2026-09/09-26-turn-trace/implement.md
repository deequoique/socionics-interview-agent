# Implementation plan: turn trace

Ordering: after `09-26-interview-runs-api`.

1. Stage audit: produce the table of every `observe`/`measured` site (stage, file:line, elapsed present) and add it to this file under "Stage audit"; add `measured` blocks for gaps and `turn_total`.
2. `socionics_agent/interview/trace.py`: `TraceRecord`, `TurnTrace`, `TraceHandler`, ContextVar, snapshot diff; unit tests with synthetic states.
3. Runner propagation in `judge.py` / `observation_extractor.py` (+ tests for attribution); optional `on_plan` callback in the orchestrator with a no-op default (+ parity test).
4. Web: persistence in `run_registry.py`, router `trace.py`, `SOCIONICS_WEB_THINKING_PANEL` in `config.py`/`.env.example`, summary computation; tests for AC1-AC6.
5. Spec: add a "Turn trace" paragraph to `.trellis/spec/backend/conversation-first-interview.md` (capture is passive, never alters behaviour; file layout; visibility modes).
6. Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

Review gate: the diff to `judge.py`/`observation_extractor.py` contains only
context propagation (`background_context`) plus the new `_timed_infer`/
`_timed_extract` wrappers (`judge_infer`/`observation_infer`); the diff to
`orchestrator.py` adds the `on_plan` hook/constructor parameter, the
`_timed_turn` decorator applied to `start`/`submit_narrative`/
`handle_user_input`, and `measured(...)` wraps around the stage-audit gaps
below (`gate_evaluation` ×2, `probe_selection`, `store_commit`,
`shadow_posterior`, plus real `elapsed_ms` on the existing `draft_response`
marker) -- no existing stage renamed or removed, no other control flow
touched; `tests/test_shadow_posterior.py` parity tests green.

Rollback point: one commit.

## Stage audit

Every `observe`/`measured` call site in `socionics_agent/interview/` (excluding
`diagnostics.py` itself and the new `trace.py`, which only consume/capture
these calls). "Elapsed present" = a real, non-zero-by-construction
`elapsed_ms` reaches `observe` (via `measured(...)` or a manual
`perf_counter`/`monotonic` computation); a bare `observe(stage, reason)` call
with no timing argument always logs `elapsed_ms=0`, which is deliberately kept
(R1: "records without elapsed are kept with elapsed 0"), not a gap.

| Stage | File:line | Elapsed present | Notes |
|---|---|---|---|
| `extraction` | `candidate_validation.py:41` | no | `non_user_language:<field>` marker |
| `extraction` | `candidate_validation.py:81` | no | `optional_representation_defaults` marker |
| `extraction` | `extractor.py:836` | no | `schema_retry` marker |
| `extraction` | `extractor.py:851` | no | `invalid:<Class>` marker |
| `extraction` | `natural_flow.py:132` | no | `conversation_bypass` marker (no candidate extraction call made) |
| `extraction` | `orchestrator.py:534` | **yes** | `measured("extraction")` around `submit_narrative`'s `self.extractor.extract(dialogue)` call (pre-existing) |
| `provider` | `extractor.py:941` | no | `retries_gt_1` warning marker, not a pipeline stage |
| `judge` | `judge.py:579` | no | `contrast_corrected` marker |
| `judge` | `orchestrator.py:1453` | no | `invalid:<Class>` (drain validation failure) |
| `judge` | `orchestrator.py:1481` | no | `invalid:<Class>` (drain validation failure, second site) |
| `judge_infer` | `judge.py:724` | **yes -- gap closed** | NEW: `measured("judge_infer")` wraps `self._judge.infer(request)` inside `_timed_infer`, run on the worker thread via `background_context("judge")` |
| `observation_infer` | `observation_extractor.py:343` | **yes -- gap closed** | NEW: `measured("observation_infer")` wraps `self._extractor.extract_observations(request)` inside `_timed_extract`, run on the worker thread via `background_context("observation")` |
| `routing` | `natural_flow.py:74` | **yes** | `measured("routing")` around `conversation_policy.route(...)` (pre-existing) |
| `routing` | `conversation_provider.py:267` | no | `ignored_non_mixed_spans` marker |
| `response` | `natural_flow.py:117` | **yes** | `measured("response")` around the mixed-route composed reply (pre-existing) |
| `response` | `natural_flow.py:200` | **yes** | `measured("response")` around the topic-change composed reply (pre-existing) |
| `response` | `natural_flow.py:215` | **yes** | `measured("response")` around the ordinary conversational reply (pre-existing) |
| `response` | `natural_flow.py:538` | **yes** | `measured("response")` around the final-review continuation reply (pre-existing) |
| `response` | `natural_flow.py:122` | no | `mixed_local_fallback` marker |
| `response` | `natural_flow.py:209` | no | `clarification_budget_exhausted` marker |
| `response` | `conversation_provider.py:317` | no | `question_punctuation` marker |
| `fallback` | `recovery.py:13` | no | `technical_failure` marker |
| `turn_total` | `orchestrator.py:157` | **yes -- gap closed** | NEW: `measured("turn_total")` inside the `_timed_turn` decorator, applied to `start`, `submit_narrative`, `handle_user_input` |
| `probe_bank` | `orchestrator.py:426` | no | `load_failed` marker |
| `probe_bank` | `orchestrator.py:428` | no | `loaded` marker |
| `draft_response` | `orchestrator.py:1005` | **yes -- gap closed** | `_draft_question`'s existing `local_grounded_question` marker now carries a real `elapsed_ms` (manual `time.perf_counter()`, kept as a bare `observe` call rather than `measured` so the existing reason text is preserved verbatim) |
| `observations` | `orchestrator.py:1069` | no | `span_not_verbatim` (accept-time span drop) |
| `observations` | `orchestrator.py:1369` | no | `span_not_verbatim` (background observation drain) |
| `observations` | `orchestrator.py:1649` | no | `span_not_verbatim` (reflective-probe drain) |
| `observation_submit` | `orchestrator.py:1099` | **yes** | `measured("observation_submit")` around `ObservationRunner.submit(...)` (pre-existing) |
| `gate_evaluation` | `orchestrator.py:1239` | **yes -- gap closed** | NEW: `measured("gate_evaluation")` around `sufficiency_gate(...)` in `_maybe_submit_judge` |
| `gate_evaluation` | `orchestrator.py:1560` | **yes -- gap closed** | NEW: `measured("gate_evaluation")` around `sufficiency_gate(...)` in `_plan_and_render` |
| `judge_submit` | `orchestrator.py:1251` | **yes** | `measured("judge_submit")` around `JudgeRunner.submit(...)` (pre-existing) |
| `shadow_posterior` | `orchestrator.py:1278` | **yes -- gap closed** | NEW: `measured("shadow_posterior")` around the `bayes_posterior(...)` computation in `_recompute_shadow` |
| `shadow_posterior` | `orchestrator.py:1283` | no | `compute_failed` marker (unchanged; still fires in addition to the new `measured` block's own `failed` record on the same exception) |
| `observation_poll` | `orchestrator.py:1317` | **yes** | `measured("observation_poll")` around `ObservationRunner.poll()` (pre-existing) |
| `judge_poll` | `orchestrator.py:1443` | **yes** | `measured("judge_poll")` around `JudgeRunner.poll()` (pre-existing) |
| `judge_finish_wait` | `orchestrator.py:1547` | **yes** | manual `elapsed_ms=(time.monotonic() - started) * 1000` (pre-existing) |
| `probe_selection` | `orchestrator.py:1592` | **yes -- gap closed** | NEW: `measured("probe_selection")` around `select_probe(...)` in `_plan_and_render`; `_plan_and_render` also calls `self._on_plan(gate_result, probe)` right after selection (NEW hook, no timing of its own -- captured by the trace's `record_plan`, not by `observe`) |
| `reflection_extraction` | `orchestrator.py:1708` | **yes** | `measured("reflection_extraction")` around `extractor.extract_reflection(...)` (pre-existing) |
| `inference` | `orchestrator.py:1726` | **yes** | `measured("inference")` around the legacy `InferenceEngine.update(...)` call (pre-existing; only reachable from legacy 24Q/`interactive`/`graph-interactive`) |
| `store_commit` | `orchestrator.py:1771` | **yes -- gap closed** | NEW: `measured("store_commit")` around `self.store.save(state)` in `_commit` |
| `calibration_export` | `orchestrator.py:1832` | no | `ok` marker |
| `calibration_export` | `orchestrator.py:1834` | no | `failed` marker |
| `expression` | `renderer.py:225` | **yes** | `measured("expression")` around `composer.compose(...)` (pre-existing) |
| `expression` | `renderer.py:228` | no | `fallback:<kind>` marker (composer returned `None`) |
| `expression` | `renderer.py:233` | no | `fallback:<kind>` marker (composer raised/validation failed) |

Gaps closed this task (9 stages/sites): `judge_infer`, `observation_infer`,
`turn_total`, `draft_response` (elapsed added to the existing marker),
`gate_evaluation` (×2 call sites), `shadow_posterior`, `probe_selection`,
`store_commit`. No existing `(stage, reason)` pair was renamed, removed, or
had its reason text changed; every addition is either a new `measured(...)`
block or an added `elapsed_ms=` keyword on an already-existing bare `observe`
call.

Provider-call stage set (PRD R7 `provider_calls`, `trace.PROVIDER_CALL_STAGES`):
`routing`, `response`, `expression`, `extraction`, `reflection_extraction`,
`inference`, `judge_infer`, `observation_infer` -- every stage that wraps an
actual provider/network round trip (the two new background ones close the
biggest previously-unmeasured cost: the judge/observation provider calls
themselves, as opposed to only their near-instant submit/poll scheduling).

Also present, outside `socionics_agent/interview/`: `web/app.py`'s
`_log_requests` middleware calls `observe("web_request", ...)` through the
same logger. Left out of the table above (out of the audited package) and
never captured by any `TurnTrace` in practice: it fires on the HTTP request
thread, which is never inside an active `trace.activate(...)` context (turn
processing runs detached on the executor).
