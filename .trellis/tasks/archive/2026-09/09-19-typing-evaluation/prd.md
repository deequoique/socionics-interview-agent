# Typing evaluation metrics and harness

Parent: `09-19-element-evidence-typing`. Depends on: deferred-judge-planner. Lightweight (PRD-only).

## Goal
Measure whether the pipeline converges, how many events it needs, and whether element observations are
stable across provider variants.

## Requirements
- R1 `interview_evaluation.py` gains: `events_to_gate_open`, `events_to_conclusion`, `undecided_rate`,
  `leader_reversals`, `margin_trajectory`, `element_agreement` (Jaccard of (element, attitude) sets across
  variants for the same event), `probe_efficiency` (margin change per contrast probe).
- R2 Scripted harness `scripts/evaluate_typing.py`: replays JSONL scenarios (user turns + optional reference
  type) through deterministic or live adapters, writes a JSON report; reference-type hit@1/@3 when provided.
- R3 Three seed scenarios under `tests/fixtures/typing/` (clear case, close-pair case, insufficient case).

## Acceptance criteria
- [ ] Harness runs the three seeds deterministically and produces the metrics; insufficient case reports
      `undecided`.
- [ ] Metrics have unit tests; full suite passes.
