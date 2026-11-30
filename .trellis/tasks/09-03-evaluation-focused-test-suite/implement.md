# Implementation plan

## Phase 0 — Baseline and invariant inventory

- [ ] Record the current 247-test baseline and module timings;
- [ ] Create a test-to-invariant inventory for all retained safety contracts;
- [ ] Mark each existing test group `keep`, `replace`, `merge`, or `delete`;
- [ ] Confirm no real provider or frozen run occurs before every offline gate
      has passed and the immutable run manifest has been reviewed.

## Phase 1 — Make evaluation graph-native

- [ ] Add a strict GraphResult-to-evaluation adapter with graph provenance;
- [ ] Reject legacy `ToolLoopResult` as formal A1 input;
- [ ] Bind the actual question-bank digest to cohort identity before any runner
      or provider construction;
- [ ] Make A1 trajectory scoring retain label survival, exclusion/recovery, and
      stable-question information;
- [ ] Replace `ToolLoop` fixtures in Pilot evaluator tests with compiled graph
      fixtures.

## Phase 2 — Harden the evaluation runner

- [ ] Move the formal A1 arm to `GraphRuntime(run_replay_assessment)` and a
      LangGraph checkpointer;
- [ ] Add `all|development|frozen` cohort selection; `all` must contain exactly
      76 manifest-eligible cases and exclude the permanent smoke case;
- [ ] Run a selected split as one full cohort without capability-stratum labels;
- [ ] Define bounded availability retries and immediate semantic failure;
- [ ] Persist every attempt and terminal pair result atomically;
- [ ] Bind B0 caches and A1 resumes to the full evaluation identity;
- [ ] Regenerate private/safe aggregates deterministically from pair files;
- [ ] Keep the existing formal frozen command as a thin compatibility entry or
      document its replacement.

## Phase 3 — Add whole-Agent evaluate

- [ ] Add `test_agent_evaluation_e2e.py` with steady, ambiguous, reversal,
      Quadra-conflict, repair-exhaustion, and persistence-failure scenarios;
- [ ] Add `test_evaluation_contract.py` for cohort, identity, bounded retries,
      cache/resume, failure denominators, artifacts, and privacy canary;
- [ ] Add `test_evaluation_metrics.py` with deterministic metric goldens;
- [ ] Assert outcomes only at the evaluation/compiled-graph boundary;
- [ ] Add a documented no-network command for the offline evaluation set.

## Phase 4 — Delete the first legacy cohort

- [ ] Delete `tests/test_controller.py`;
- [ ] Delete `tests/test_policy.py`;
- [ ] Delete `tests/test_tool_loop.py`;
- [ ] Delete `ScoringPolicyLoopTests` and `ScoringTraceTests` from
      `tests/test_scoring.py`;
- [ ] Run the compact contract suite and offline Agent evaluate;
- [ ] Keep this 54-test deletion as an isolated rollback/bisect boundary.

## Phase 5 — Replace and consolidate remaining tests

- [ ] Migrate the unique scoring/quote/rollback/information/Quadra invariants to
      compiled-graph scenario rows, then remove the direct-loop duplicates;
- [ ] Reduce slow legacy parity to one temporary smoke;
- [ ] Replace runtime source-string assertions with behavior/provenance tests;
- [ ] Reduce CLI tests to completion, pause/resume/back, and privacy-safe output
      journeys;
- [ ] Consolidate hand-off cleanup branches into thread/one-shot and
      TTL/capacity contracts;
- [ ] Consolidate provider adapters around strict schema, streaming conversion,
      no hidden persistence/retry, telemetry, and safe errors;
- [ ] Remove the direct Responses tool-adapter tests only after supported code
      no longer imports that adapter;
- [ ] Update the invariant inventory with the final retained suite.

## Phase 6 — Metrics and reporting validation

- [ ] Verify conditional, failure-aware, and paired denominators independently;
- [ ] Verify raw Top-k counts, reference-type support, transitions, and optional
      McNemar/bootstrap summaries;
- [ ] Verify overall/development/frozen aggregation without changing the case
      denominator;
- [ ] Verify missing token/latency values remain unavailable;
- [ ] Verify per-pair interruption/resume produces byte-stable aggregates.

## Phase 7 — Quality and documentation

- [ ] Run the three focused evaluation modules;
- [ ] Run all retained contract tests and graph-native smoke checks;
- [ ] Run Python compilation and `git diff --check`;
- [ ] Update `assessment-policy-runtime.md` so it requires compact contract and
      scenario coverage rather than an ever-growing list of micro-tests;
- [ ] Document full-cohort and development/frozen partition reporting policy and
      output layout;
- [ ] Review that no private data or frozen result entered committed files;
- [ ] Generate a machine-readable full-run preflight and require PASS for exact
      76-case membership/24Q shape, immutable identities, offline scenarios and
      metric goldens, audit completeness, retry/deadline, privacy canary,
      persistence/resume, and frozen provider schema contract;
- [ ] Verify the project-canonical question-bank digest is
      `33f45cc642533c05b81c9aa32050db313e88b1cc1368f1c48a76a94d72a514a5`;
- [ ] After all offline gates pass, freeze the run manifest and execute all 76
      eligible cases once with per-pair resume;
- [ ] Verify 76 unique terminal pair records and generate overall plus
      development/frozen private and safe aggregates;
- [ ] Do not tune the Agent from the frozen result.

## Validation commands

```bash
python3 -m unittest \
  tests.test_agent_evaluation_e2e \
  tests.test_evaluation_contract \
  tests.test_evaluation_metrics -v
python3 -m unittest discover -s tests -q
python3 -m socionics_agent single-turn-check
python3 -m py_compile socionics_agent/*.py socionics_agent/graph/*.py scripts/*.py tests/*.py
git diff --check
```

## Rollback points

- Revert graph evaluator conversion without changing frozen artifacts.
- Revert the isolated first deletion cohort if an invariant inventory entry is
  found to have no replacement.
- Revert later consolidation cohorts independently from runner hardening.
