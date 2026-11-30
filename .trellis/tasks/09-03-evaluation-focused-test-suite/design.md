# Whole-Agent evaluation and compact contract-suite design

## 1. Boundary

```text
development/frozen projections + private labels + manifest/metadata
                              |
                    validated cohort loader
                              |
                stable pair + immutable run identity
                       /                 \
                B0 one-shot       compiled LangGraph A1
                       \                 /
                  graph-aware evaluator adapter
                              |
             per-pair private records (atomic/resumable)
                              |
          private aggregate + privacy-safe aggregate/Markdown
```

The evaluation boundary owns labels and scoring. B0 and A1 runners receive an
`AgentCase` only. The supported A1 runner is `GraphRuntime` with
`run_replay_assessment`; `ToolLoop` is never accepted as formal engine
provenance.

## 2. Evaluation identity

One immutable manifest binds:

- evaluator schema/code version and selected split;
- dataset, source inventory, split manifest, and actual question-bank digest;
- B0/A1 model and reasoning effort;
- graph state schema and engine identifier;
- protocol, policy version/config/digest, tool-schema digest, and Quadra
  registry version/digest;
- availability retry budget, total deadline, full-cohort execution ID, and
  output schema.

Identity is derived before the first provider call. A supplied bank, cache,
checkpoint, pair record, or resume state with any mismatch is rejected rather
than migrated.

## 3. Graph result adapter

Introduce one evaluator-side conversion boundary for a completed/failed graph
mapping. It:

1. validates `graph_schema_version`, thread/run/pair identity, and expected
   compiled-engine provenance;
2. reads only the safe nested result/state projection;
3. reconstructs validated `RunState`, final report, and trajectory information
   or exposes an equivalent typed `A1EvaluationObservation`;
4. retains graph/runtime identity in the evaluation arm;
5. rejects legacy objects that only happen to declare the same policy name.

The adapter, not individual tests or scripts, is the sole place that knows the
graph result envelope. This also allows A1 scoring to use full trajectory
semantics instead of treating the final ranking as a B0 ranking.

## 4. Runner lifecycle

### Cohort selection

- `all`: join every manifest-eligible case, requiring exactly 56 development
  plus 20 frozen cases while excluding the permanent smoke case;
- `development`: join all visible/label projections and select only manifest
  `development` entries; permanently excluded smoke data is absent.
- `frozen`: join only the frozen projections and require the exact 20-case
  frozen membership.
- every projection must have unique IDs, complete 24Q shape, matching question
  bank, and exact partition membership before runner construction.

### Arm execution

- B0 is one complete-24Q call with no analysis protocol or label input.
- A1 invokes the compiled replay graph in threshold-stop mode with one
  thread/checkpoint per pair and only current-answer visibility.
- Availability failures may retry up to the manifest budget with bounded
  backoff. Schema, invalid output, policy, repair, identity, checkpoint, and
  model-turn budget failures terminate the arm immediately.
- A terminal arm failure remains a valid measured outcome; it does not abort or
  disappear from the cohort.

### Persistence

Each pair record contains its identity digest, all safe attempt metadata,
terminal arm states, and private evaluator score. It is written atomically
after each arm/pair transition. Resume validates every cached identity. Final
private/safe aggregates are deterministic projections over terminal pair
records and are published together with rollback on partial failure.

## 5. Metrics

Three distinct denominators are explicit:

1. full preregistered cohort: completion, failure-aware effectiveness,
   coverage, and operational cost;
2. successful arm: conditional Top-1/3/4 accuracy;
3. paired-complete cases: B0-to-A1 improvement/regression and paired tests.

For a cohort of size `N`, every case belongs to exactly one terminal bucket:

- `success`: strict valid completion with compiled-graph provenance and a
  Top-1 reference hit;
- `partial`: strict valid completion, Top-1 miss, reference in Top-4; Top-3-only
  and Top-4-only counts remain visible;
- `incorrect`: strict valid completion with the reference outside Top-4;
- `failed`: no strict valid completion.

Conditional Top-k divides completed-valid hits by completed-valid cases.
Failure-aware Top-k and task success divide by `N`; coverage is
completed-valid divided by `N`. A zero denominator produces `null`, never a
fabricated zero. Paired deltas use only both-completed pairs and always report
paired coverage; single-arm failures remain failures in that arm's full
denominator.

Metric goldens cover raw counts first. Confidence intervals and McNemar output
are supplementary; they never hide the small support. The first full-cohort
run executes each case once; repeat-run stability is deliberately deferred.

### Evaluation report

The evaluation report keeps separate views instead of collapsing everything
into one blended score:

1. **Dataset view** — exact full-cohort membership and completion coverage,
   reported overall and by development/frozen release partition. No capability
   strata are required in the first run.
2. **Outcome view** — case-level task success, partial success, terminal
   failure, and failure-aware effectiveness.
3. **Trajectory view** — phase-legal tool choice, first-pass and final parameter
   validity, rejected/extra/no-progress calls, redundant-call rate, loop
   occurrence and loop length. A normal `submit_turn_decision` on a new answer
   is not redundant. A loop requires the same phase/action/error to recur with
   no state progress. Raw call count is cost context, not the objective.
4. **Final-answer view** — exact/top-k reference agreement plus a separate
   explanation rubric for groundedness, logical consistency, completeness,
   uncertainty calibration, and agreement with the executed trajectory.

The current corpus contains final type labels but no gold evidence chain or
gold explanation. Deterministic explanation checks can validate quote
grounding and trace consistency. The first run reports semantic
“reasonable explanation” as not scored rather than inventing a number; a
future annotated rationale or fixed blinded judge can add that measurement.

### Safe decision audit and trajectory formulas

Trajectory metrics are computed from an execution-time, privacy-safe decision
audit. Each semantic opportunity records only structured metadata:
`opportunity_id`, `action_stage_id`, phase, allowed tool names, emitted count,
tool name, selection legality, argument validity, outcome/error code, whether
state progressed, and origin (`agent`, availability retry, or runtime replay).
Raw arguments and argument digests are forbidden. Missing/incomplete audit
invalidates the trajectory report instead of implying zero errors.

- **Tool-selection accuracy:** one semantic provider opportunity is correct
  only when it emits exactly one phase-legal tool. Zero-call and multi-call
  responses remain in the denominator; availability/HTTP retries do not.
- **Parameter validity:** the primary call-level denominator is every
  agent-emitted call whose name resolves to a frozen tool schema, even when the
  tool is illegal in the current phase. Arguments must pass both JSON schema
  and constraints evaluated against the pre-call state. Wrong-phase selection
  is scored only by selection accuracy so it is not double-penalized here;
  unknown tools have parameter validity N/A and are counted separately. Also
  report stage-level first-recognized-action validity, eventual commit, and
  repair-recovery rates with raw eligible counts.
- **Redundant-call rate:** redundant agent-emitted calls divided by all
  agent-emitted calls. Redundant means an extra call after the first in a
  single-call response, or an exact repeated action in the same action stage
  with no progress. Availability retries, checkpoint resume/idempotent replay,
  distinct repair attempts, and `submit_turn_decision` on a new answer are not
  redundant.
- **Loop rate:** a loop episode requires at least three consecutive semantic
  opportunities in one action stage with the same phase, tool,
  outcome/error, and no progress. Report cases with a loop divided by `N`,
  plus episode count and maximum length.

For completed A1 runs, objective grounding resolves the final top candidate's
evidence references to observed answer IDs and requires every non-ambiguous
evidence span to be valid and non-empty. Zero references produce N/A and an
explicit zero-reference count. Trace consistency checks ranking/top-4,
excluded candidates, evidence/score/turn references, and terminal
stop/phase/latch/question-count/Quadra invariants. Semantic explanation
reasonableness remains `not_scored` because the corpus has no gold rationale.

The full run processes development first and frozen second under the same
immutable identity. Aggregates include overall and partition-specific views;
no prompt, policy, threshold, question-bank, or evaluator change is allowed
between partitions or after frozen results are exposed.

### Full-run preflight

Before any of the 76 real-provider cases starts, one machine-readable preflight
must report PASS for cohort membership/24Q shape, immutable run identity,
compiled-graph scenario and metric goldens, complete safe decision audit,
bounded retry/deadline, privacy canary including raw SQLite bytes, writable and
identity-safe per-pair persistence, and the frozen provider schema contract.
This offline gate validates the exact schema sent to the provider boundary; it
does not claim a live provider connection. The canonical question-bank digest must equal
`33f45cc642533c05b81c9aa32050db313e88b1cc1368f1c48a76a94d72a514a5`;
raw-file SHA-256 is not the semantic digest.

A dataset, evaluator, or identity mismatch detected before provider execution
invalidates and aborts the experiment rather than counting as an Agent miss.
Once a valid run begins, provider, Agent, schema, policy, repair, and
checkpoint terminal failures remain failed arms in `N`. Missing or corrupt
decision audit invalidates the trajectory report rather than being reported as
no redundancy or no loop.

## 6. Privacy design

The privacy canary uses different sentinels for reference label, current
answer, future answer, and source metadata. It captures every provider request
and recursively scans events, returned graph state, checkpoint history, raw
SQLite bytes, logs, pair files, and aggregate artifacts. Allowlist rules differ
by surface: B0 can contain all answers, A1 only the current answer, graph
persistence no raw answer, private evaluation no answers/source data, and safe
evaluation no labels/predictions/correctness.

## 7. Test architecture

### `test_agent_evaluation_e2e.py`

A table of six fake-adapter compiled-graph scenarios asserts evaluation-level
outcomes. It replaces direct loop orchestration and most slow legacy parity
tests.

### `test_evaluation_contract.py`

Tests cohort joins, bank/provenance identity, pair IDs, bounded retries,
semantic failure behavior, cache tampering, per-pair resume, denominators,
privacy canary, and atomic publication.

### `test_evaluation_metrics.py`

Small golden records test Top-k, confusion/support, paired change, trajectory,
coverage/failure, partition aggregation, and nullable operational summaries.

### Compact contract suite

Retain only unique data, schema/provider, transaction, graph persistence,
thread/idempotency, and Agent Server boundaries. Prefer one cross-surface
scenario over many direct helper tests. A checked-in invariant inventory names
the contract protected by every retained test group.

## 8. Deletion sequence

1. Add graph provenance/bank identity and the graph result adapter.
2. Add the offline whole-Agent evaluate and privacy canary.
3. Cut the Pilot/evaluation runner over to GraphRuntime with bounded retries
   and per-pair persistence.
4. Delete the 54-test legacy batch cohort.
5. Migrate unique direct-loop/scoring/Quadra/information invariants into the
   scenario table, then remove their old tests.
6. Collapse duplicate node/runtime/server/CLI checks using the invariant
   inventory.
7. Keep one temporary legacy parity smoke until a separate production-code
   retirement decision.

## 9. Compatibility and rollback

- Existing frozen artifacts remain read-only and are not rewritten.
- Existing legacy checkpoints are not migrated into evaluation records.
- Every deletion cohort is isolated so it can be reverted without reverting
  graph evaluator work.
- A failed refactor can fall back to the previous test commit, but no legacy
  Pilot result is accepted as a formal A1 measurement.
