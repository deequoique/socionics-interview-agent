# Test suite classification

## Classification rule

A test belongs in the retained contract suite only when it protects an
externally visible behavior or a unique integrity/privacy invariant. A test
should be removed or merged when it exercises only a superseded runtime, a
private helper/branch, wording, or the same invariant already proven at the
compiled-graph boundary.

## Immediate deletion cohort

The highest-confidence first cohort contains 54 legacy tests:

| File / class | Count | Decision |
|---|---:|---|
| `tests/test_controller.py` | 10 | Delete; old whole-response `Adaptive24QController`. |
| `tests/test_policy.py` | 8 | Delete; old batch `AnalysisBatchState` and `BaseFullReplayPolicy`. |
| `tests/test_tool_loop.py` | 24 | Delete; old batch `ToolLoop` and batch executor surface. |
| `tests/test_scoring.py::ScoringPolicyLoopTests` | 6 | Delete; legacy scoring loop. |
| `tests/test_scoring.py::ScoringTraceTests` | 6 | Delete; legacy trace/CLI projection. |

The 11 `EvidenceScoringRulesTests` remain until table-driven compiled-graph
scenarios replace their unique evidence deduplication, score-history,
rollback, and convergence invariants. At that point the rest of
`test_scoring.py` can be removed.

## Replace or consolidate

- `test_pilot_evaluation.py`: retain as the evaluation anchor, but replace its
  `ToolLoop`-built A1 fixture with a real compiled graph result.
- `test_evaluation.py`: merge micro-level metric tests into cohort-level golden
  metric tests.
- `test_baseline.py`: remove B1; retain one formal B0 label-free contract in
  the evaluation suite.
- `test_langgraph_parity.py`: retain one temporary legacy parity smoke; replace
  slow multi-scenario legacy equality tests with graph-native whole-Agent
  scenarios.
- `test_single_turn_loop.py`: migrate unique quote, scoring, rollback, and
  information/Quadra cases to compiled graph scenarios; delete direct loop
  orchestration tests.
- `test_single_turn_trace_cli.py`: retain one graph-native artifact privacy
  smoke and remove legacy projection duplication.
- `test_interactive_cli.py`: retain one completion journey, one
  pause/resume/back journey, and one safe-output journey; remove wording,
  draft-editing, and progress-rendering micro-tests.
- `test_langgraph_nodes.py`: consolidate direct node/cleanup branch tests into
  one hand-off thread/one-shot contract and one TTL/capacity contract, while
  testing answer privacy through the whole graph.
- `test_information_theory.py` plus `test_information_observations.py`: replace
  registry/helper micro-tests with a whole-Agent low-information routing and
  no-type-evidence scenario plus one registry validation.
- `test_quadra.py`: reduce to whole-Agent consistent gate, conflict, and
  insufficient-evidence scenarios plus one registry validation.
- `test_langgraph_live_engine.py`: consolidate overlapping retry, telemetry,
  and idempotency tests after the graph-level scenarios exist.
- `test_langgraph_runtime.py`: remove source-text assertions and retain actual
  topology, SQLite, privacy, identity, resume, and rewind behavior.
- `test_langchain_adapter.py` and `test_openai_tools_adapter.py`: keep one
  contract each for strict tools, conversion/streaming, safe telemetry/errors,
  and no hidden storage/retries. Delete the direct tool adapter suite after no
  supported runner imports it.
- `test_openai_adapter.py`: retain only B0 one-shot complete ranking,
  label-free input, storage/retry safety, and safe provider failure behavior.

## Retain as foundational evaluation integrity

- All data grouping/freeze/privacy contracts in `test_data.py`.
- All deterministic normalization/projection/rollback contracts in
  `test_normalization.py`.
- A compact Agent Server suite for structured input/resume, thread isolation,
  idempotency, opaque hand-off, and SQLite privacy.
- A compact single-turn policy suite for phase-specific tools, repair limit,
  legacy-state isolation, Quadra gate, and q24 uncertainty.
- Minimal question-bank/version schema validation.
- One compiled graph sentinel test spanning provider visibility, checkpoints,
  events, SQLite, and artifacts.

## Expected result

Deleting the immediate legacy cohort reduces 247 tests to 193. Subsequent
replacement and consolidation should be driven by the invariant inventory,
not an arbitrary target count. A reasonable outcome is roughly 80–120 compact
contract tests plus three separate whole-Agent evaluation modules. The task is
complete when every retained test has a named contract and no deleted test is
the sole coverage for an active safety invariant.

