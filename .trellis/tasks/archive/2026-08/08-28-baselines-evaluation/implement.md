# B0 versus current A1 implementation plan

## Phase 0 — Freeze contracts

- [x] Confirm current A1 is `SingleTurnThresholdStopPolicy` with Quadra final gate;
- [x] Remove B1 from the formal baseline API surface used by evaluation;
- [x] Define report identity, pair arm, failure, trajectory and nullable telemetry schemas.

## Phase 1 — Evaluator core

- [x] Add B0-result and A1-RunResult adapters into one pair record;
- [x] Derive A1 answered count, convergence/gate/uncertainty and Quadra outcomes from runtime-owned state;
- [x] Add paired and arm-level aggregation with explicit denominators;
- [x] Add nullable telemetry aggregation and failure taxonomy;
- [x] Add private and safe serialization allowlists.

## Phase 2 — Frozen cohort loader

- [x] Join visible, labels and manifest by opaque ID with duplicate/membership checks;
- [x] Load safe freeze metadata identity without exposing labels to either arm;
- [x] Reject missing, extra or cross-partition cases.

## Phase 3 — Provider-neutral harness

- [x] Run B0 and injected current-A1 runners per frozen case;
- [x] Keep stable pair identity independent of arm-specific runtime IDs;
- [x] Preserve single-arm failures and continue only for classified model/runtime failures;
- [x] Write deterministic private JSON and safe JSON/Markdown projections atomically.

## Phase 4 — Validation

- [x] Test B0/A1 paired outcomes, corrections, regressions and transitions;
- [x] Test early gated stop, Quadra conflict continuation and q24 uncertain states;
- [x] Test arm failures, evaluator failures and nullable telemetry;
- [x] Test label/answer/source leakage allowlists;
- [x] Run synthetic no-network paired smoke, full unittest and compileall.

## Phase 5 — Handoff

- [x] Update durable evaluation/data-boundary specs;
- [x] Record commands and safe synthetic results;
- [x] Do not run the formal 20-case Pilot without a new explicit user instruction.

## Verification record

- Frozen cohort loader: 20 cases, all 16 reference types, manifest/metadata digest match.
- Synthetic paired smoke: B0 and current A1 share one pair ID; A1 stopped at 3 questions with `quadra_status=consistent`.
- Full suite: 145 tests passed; `compileall` and `git diff --check` passed.
- No formal provider calls or frozen Pilot scores were run.
