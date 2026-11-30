# Runtime integration supervision

## Observed starting point

- `socionics_agent/cli.py` routes `interactive` and `graph-interactive` to
  `_graph_interactive`; the `legacy-interactive` command calls `_interactive`.
- `socionics_agent/graph/live.py` constructs `GraphSingleTurnEngine` and
  `ToolExecutor` for the existing answer-based 24Q protocol. It does not consume
  `ConfirmedFacts` or `QuestionIntent`.
- The first implementation pass added `facts.py` and `inference.py`, but had
  not connected them to any application entry point or added contract tests.
  These modules alone cannot satisfy the requested product workflow.
- Existing graph checkpoints deliberately exclude answer prose. A new private
  narrative store must not weaken that checkpoint/logging contract.

## Implementation ownership

- Core worker: fact models, verification ledger, inference contracts, exports,
  core contract tests, and boundary documentation.
- Integration worker: extraction, conversation rendering, private interview
  persistence, orchestration, an executable interview CLI, and end-to-end tests.
- Independent reviewer: confirmation provenance, ledger restore consistency,
  mutable-state/cache contamination, and evidence-grounding bypasses.
- Main agent: review and coordination, validation, task artifacts, and final
  acceptance audit. Worker completion is not task completion.

## Review gates

1. A status label or a `ConfirmedFacts` Python type alone is not proof of a
   verification operation. Restored ledgers must have internally consistent
   confirmation history, active versions, denial state, and source references.
2. Failed confirmation batches must not leave a partially updated ledger.
3. Unknown correction fields must be rejected rather than silently dropped.
4. Inference may receive structured projections only, never raw narrative,
   auxiliary signals, relationship state, or preferred type.
5. Fact revisions and rule identity changes must invalidate stale inference;
   external mutation must not poison a cached snapshot.
6. The new interview must complete extraction, explicit confirmation,
   persistence, inference, planning, and rendering end to end. Fake adapters
   must be labelled and cannot substantiate real inference quality claims.
7. Old 24Q data cannot be silently promoted to user-confirmed events. Existing
   compatibility commands and frozen evaluation must retain a distinct identity.
8. Separate fact accuracy, inference stability, and expression quality reports
   are required; unmeasured naturalness or typing accuracy must be reported as
   unmeasured, not inferred from passing unit tests.

## Pending migration decision

An executable fact-gated interview entry point is necessary but does not by
itself prove migration of the previous compiled-graph A1 engine. Final reporting
must distinguish the new supported interview path from old protocol/benchmark
compatibility. Any remaining old-path migration work stays explicit in task
status rather than being silently checked off.
