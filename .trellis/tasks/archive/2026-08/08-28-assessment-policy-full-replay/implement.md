# Assessment Policy + BaseFullReplayPolicy — Implementation Plan

> Execution record for the approved child task.

## 1. Establish the baseline

- [x] Record checksums for loop/tools/schemas/protocol/CLI and focused tests.
- [x] Save the current 49-test and synthetic smoke baseline.
- [x] Inventory every score/convergence branch that must leave the FullReplay execution path.
- [x] Confirm no real provider process is running and leave run5 untouched.

Estimated time: 30–45 minutes.

## 2. Add policy and batch contracts

- [x] Add `AssessmentPolicy` and concrete `BaseFullReplayPolicy`.
- [x] Add validated `AnalysisBatchState`, current batch and batch history serialization.
- [x] Add policy/config/tool-schema digest to new checkpoints.
- [x] Generate FullReplay tool definitions without scoring fields.

Focused validation: schema round-trip, strict schema and old/new protocol isolation.

Estimated time: 1.5–2.5 hours.

## 3. Delegate workflow gates to policy

- [x] Route ToolLoop requests through the selected policy schema/config.
- [x] Move follow-up/finalize/propose-stop rules out of ToolExecutor.
- [x] Update batch state after replay ask, live ask/submit, observations and analysis actions.
- [x] Reject next ask until current batch has full observation coverage and a valid analysis action.
- [x] Reject direct scoring arguments under BaseFullReplayPolicy.

Focused validation: ask/observe/analyze/ask state matrix and safe error codes.

Estimated time: 2–3 hours.

## 4. Fix deterministic loop and recovery

- [x] Make fake adapter consume only the current pending-analysis batch.
- [x] Ensure each answer ID is observed exactly once.
- [x] Add provider-failure resume from `pending_analysis` via `get_answer_refs`.
- [x] Verify `propose_stop` cannot end FullReplay early.
- [x] Complete 24Q and finalize with a synthetic full ranking.

Focused validation: checkpoint history contains one analyzed state per batch and no duplicate answer observations.

Estimated time: 1–2 hours.

## 5. Quality gate and handoff

- [x] Run focused policy/runtime tests.
- [x] Run all unit tests and compileall.
- [x] Run no-network `tool-check`; require 24/24 and `completed`.
- [x] Independently review visibility, policy leakage, resume and duplicate-processing risks.
- [x] Document the AssessmentPolicy contract for the future ThresholdStopPolicy child.

Estimated time: 1–2 hours.

Total estimate: 6–10 hours, depending on how much current scoring WIP must be isolated.
