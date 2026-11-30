# Whole-Agent evaluation design research

> Planning update (2026-09-03): the first formal run now targets all 76
> manifest-eligible cases once, with no capability strata or repeat mode.
> Development/frozen identities remain visible in reporting; the permanent
> smoke exclusion remains outside the cohort.

## Current gaps

The current B0/A1 harness is a useful aggregation skeleton but does not yet
measure the supported Agent end to end:

- the Pilot runner creates `ToolLoop` instead of `GraphRuntime`;
- the evaluator accepts a `RunResult` with the right policy name but no graph
  engine provenance;
- a raw GraphRuntime result is a nested mapping that `a1_arm()` cannot consume;
- A1 is scored through `score_baseline()`, losing label-survival, wrong
  exclusion, recovery, and stable-question trajectory fields available from
  `score_run()`;
- the executed question bank is not checked against frozen metadata before
  provider calls;
- B0 cache identity is not bound to model, reasoning effort, bank, and cohort;
- retries are unbounded and semantic failures may be resampled;
- results are published only after the full cohort rather than after each
  recoverable pair;
- the runner has no first-class all/development/frozen cohort mode.

## Evaluation layers

### 1. Offline whole-Agent behavioral evaluation

Run the real compiled graph with a deterministic adapter and small synthetic
cases. Use table-driven scenarios:

- steady convergence: final ranking is correct and the valid gate stops early;
- ambiguous evidence: all 24 questions are consumed and the result is
  uncertain;
- reversal after provisional convergence: no premature stop and the final
  ranking reflects the reversal;
- Quadra conflict: score convergence alone cannot stop;
- invalid decision/repair exhaustion: classified terminal failure without
  partial mutation;
- persistence failure: classified failure and no partial transaction.

Assertions target the external evaluation record: final ranking, Top-k,
questions consumed, stop reason, gate state, completion/failure, visibility,
and artifacts. They do not assert private node call counts.

### 2. Evaluation contract tests

One focused module should cover:

- visible/label/manifest membership and split isolation;
- actual question-bank digest binding before any provider call;
- stable shared pair IDs and runner-visible `AgentCase` only;
- graph provenance and GraphResult-to-evaluation conversion;
- bounded availability retries with semantic failures never resampled;
- single-arm, dual-arm, and paired completion denominators;
- identity-bound B0 and A1 per-pair caches;
- per-pair incremental publication and interrupted-run recovery;
- private/safe projection allowlists and atomic artifact publication.

### 3. Evaluation metric goldens

Use small hand-authored ranking/trajectory fixtures to verify:

- Top-1/3/4 raw numerators, denominators, and rates;
- confusion matrix, per-type support, and macro metrics;
- paired improved/regressed/unchanged/net and prediction transitions;
- conditional accuracy, failure-aware effectiveness, and coverage;
- paired exact McNemar result;
- respondent-level bootstrap intervals when meaningful;
- label survival, first wrong exclusion, reference recovery, and final stable
  question count;
- question/token/latency mean, median, P90, and missing-value semantics.

With only 20 frozen cases and one or two cases per type, per-type accuracy is a
diagnostic count, not an inferential conclusion. Every metric must retain its
raw support.

## Provider evaluation ladder

1. Validate the compiled-graph evaluator with deterministic fake adapters.
2. Freeze model, reasoning effort, policy, question bank, tool schema, Quadra
   registry, retry policy, and evaluation code identities.
3. Run all 76 manifest-eligible cases once under one immutable identity,
   processing development before frozen and retaining partition-level reports.

Frozen results must not be used to tune prompts, rules, thresholds, or question
selection. A new iteration requires a new development cycle and a separately
versioned holdout decision.

## Evaluation artifact layout

```text
data/runs/evaluation/<run-id>/
├── run-manifest.json
├── pairs/
│   └── <pair-id>.json
├── evaluation.private.json
├── evaluation.safe.json
└── evaluation.safe.md
```

The manifest binds dataset/split, manifest, question bank, model, reasoning,
policy, tool-schema, Quadra, retry policy, evaluator schema/code version, and
start time. Each pair artifact is atomic and resumable. The private aggregate
may contain labels, predictions, and correctness but never raw answers or
source metadata. The safe aggregate contains no labels, predictions,
correctness, answers, source path/hash/quotes, or evaluator linkage.

## End-to-end privacy canary

Inject unique label, current-answer, future-answer, and source-metadata
sentinels and recursively scan:

- B0 requests: answers allowed, all label/group/source sentinels forbidden;
- every A1 provider request: only the current answer allowed, future answers
  and labels forbidden;
- graph events, state, snapshots, checkpoint history, and raw SQLite bytes:
  every raw answer and answer digest forbidden;
- private artifacts: raw answers/source metadata forbidden;
- safe artifacts: labels, predictions, correctness, answers, and evaluator
  linkage forbidden.

## Proposed executable entry points

- `tests/test_agent_evaluation_e2e.py`: offline compiled-graph scenario table.
- `tests/test_evaluation_contract.py`: cohort/identity/retry/cache/privacy and
  artifact contracts.
- `tests/test_evaluation_metrics.py`: deterministic metric goldens.
- A graph-native evaluation command supporting `--split all|development|frozen`,
  bounded retry configuration, per-pair resume, and explicit output directory.

The real-provider full-cohort run occurs only after the runner and artifacts
pass the offline gates. It uses every eligible case once and performs no tuning
between development and frozen execution.
