# Test deletion risk review

## Highest-risk evaluation gaps

### The formal runner does not exercise the supported Agent

`scripts/run_frozen_pilot.py` currently constructs the legacy `ToolLoop`,
`AtomicCheckpointStore`, and direct Responses tool adapter. The documented
supported A1 boundary is the compiled LangGraph runtime. The evaluator accepts
an A1 result when its domain policy name matches, but it does not carry or
verify graph-engine provenance. Existing pilot evaluator tests also construct
their “current A1” fixture through `ToolLoop`.

Before the old single-turn loop tests are removed, the formal runner and its
tests must move to the compiled graph. Evaluated A1 output must fail closed
unless it carries the expected graph state schema/runtime provenance.

### Frozen identity is not fully bound to the executed inputs

The frozen loader trusts the question-bank digest from metadata. The runner
loads a caller-selected question-bank file but does not compare that bank's
actual digest with the frozen metadata before provider execution. A changed
bank could therefore be evaluated while the report still claims the frozen
bank identity.

The B0 cache is similarly under-bound: a JSON file at the expected pair name
can be reused without proving that run ID, model, reasoning effort, bank, and
cohort identity match the current run.

Required replacements include preflight tests for a modified bank, stale model
cache, stale bank cache, and tampered pair identity.

### Retry behavior biases correctness

Both Pilot arms use unbounded retry loops. Semantic failures including invalid
Agent responses, repair exhaustion, and model-turn budget exhaustion may be
retried as if they were availability failures. This creates two errors:

1. a run can fail to terminate;
2. accuracy and completion become “sample until success” measurements.

The evaluation protocol must preregister a bounded availability retry policy,
must not resample semantic failures, and must retain every attempt and final
failure in the denominator.

### Accuracy denominators need two views

Current arm accuracy is conditional on successful arms, with failure counts
reported separately. Whole-Agent evaluation should report both:

- conditional model accuracy among completed arms;
- failure-aware effectiveness over the complete preregistered cohort.

Asymmetric B0/A1 failures must remain visible, and paired comparison must use
only the explicitly reported paired-complete denominator.

## Conservative deletion boundary

The following 54 tests are tied to superseded batch/whole-response runtime
paths and can be deleted without first replacing current compiled-A1 coverage:

- all 10 tests in `tests/test_controller.py`;
- all 8 tests in `tests/test_policy.py`;
- all 24 tests in `tests/test_tool_loop.py`;
- the 6 `ScoringPolicyLoopTests` in `tests/test_scoring.py`;
- the 6 `ScoringTraceTests` in `tests/test_scoring.py`.

Keep `EvidenceScoringRulesTests` until graph-level, table-driven scenarios
cover score-history replay, evidence deduplication, transaction rollback, and
convergence invariants used by current single-turn execution.

## Delete only after replacement

- The 8 direct Responses tool-adapter tests can go after the formal Pilot uses
  the supported LangChain/compiled-graph adapter path.
- Legacy orchestration tests in `test_single_turn_loop.py` can go after compiled
  graph equivalents cover resume, repair, retry, and answer visibility.
- Slow legacy-equality tests in `test_langgraph_parity.py` can shrink to a small
  scenario-golden set after the graph becomes the sole evaluation oracle.
- Source-text assertions in `test_langgraph_runtime.py` should be replaced by
  runtime behavior/provenance assertions.
- Detailed CLI wording/editing tests can shrink to one completion, one
  pause/resume/back, and one privacy-safe output journey.
- Legacy trace projection tests can go after one graph-native artifact/privacy
  test covers the supported result format.

## Minimum non-negotiable safety contracts

1. Frozen data membership, label separation, manifest/bank identity, and
   deterministic normalization.
2. One end-to-end privacy canary traversing provider input, events, graph
   snapshots, raw SQLite bytes, logs, and safe artifacts.
3. SQLite restore, cross-thread isolation, duplicate submission idempotency,
   completed-run resume idempotency, and behavior-identity rejection.
4. Strict provider tool schema and safe provider error classification.
5. A small table of deterministic semantic scenarios: steady convergence,
   reversal, ambiguous/q24 uncertain, Quadra conflict, invalid evidence, and
   persistence failure.
6. B0 label-free one-shot behavior, paired metrics, explicit failure
   denominators, and atomic private/safe artifact publication.

## Deletion guardrails

- Add graph-native replacements before deleting the covered legacy cohort.
- Maintain an invariant inventory mapping every retained test to one externally
  visible contract.
- Delete in cohorts and run the fast contract suite plus offline Agent eval
  after each cohort.
- Do not call the frozen holdout or a real provider while reshaping tests.
- Keep each deletion cohort recoverable in an isolated commit for bisect and
  rollback.
