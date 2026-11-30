# Simplify LangGraph orchestration chain

## Goal

Reduce the compiled A1 LangGraph topology by removing marker-only wrapper
nodes and combining duplicate provider-response preparation steps, while
preserving the supported graph's observable behavior and safety boundaries.

## Requirements

- Preserve the public compiled graph entry point `socionics_agent.graph.app:graph`
  and graph name `socionics_a1`.
- Preserve all supported lifecycle outcomes: running, answer-required pause,
  answer-resubmission-required pause, completed, and failed.
- Preserve live and replay answer paths, thread-bound transient handoffs, and
  the rule that raw answer text is not checkpointed.
- Preserve bounded provider availability retries and decision repairs.
- Preserve policy validation, single-tool transaction execution, extra-call
  rejection, atomic domain mutation, checkpoint persistence, and safe result
  projections.
- Remove or inline marker-only nodes where their only behavior is
  `_node_update` and routing can remain equivalent:
  `route_phase`, `answer_interrupt`, `domain_execution`,
  `select_question_request`, `analysis_request`, `finalization_request`, and
  `route_after_persist`.
- Combine `execute_domain_run` and `normalize_model_response` into one explicit
  provider-response preparation boundary, retaining malformed-response and
  missing-tool-call failures.
- Keep `validate_action`, `execute_transaction`, and
  `persist_sanitized_state` as separate boundaries unless tests demonstrate
  that a narrower equivalent preserves their contracts.
- Update directly affected graph-native tests; do not remove unrelated legacy
  tests or alter assessment policy semantics.
- Do not modify the existing unrelated working-tree changes.

## Acceptance Criteria

- [ ] The exported compiled graph imports and compiles successfully.
- [ ] The graph has no marker-only wrapper nodes from the removal list.
- [ ] The combined response-preparation boundary handles provider tool calls,
      complete results, malformed results, and missing tool calls.
- [ ] Live answer pause/resume and replay answer flows still work with a
      checkpointer and preserve answer privacy.
- [ ] Provider retry, decision repair, completion, failure, and persistence
      failure outcomes retain their existing bounded behavior.
- [ ] Graph-native tests covering topology, runtime, server contract, and live
      engine pass, plus Python compilation and `git diff --check`.
- [ ] No changes are made outside the scoped graph builder, graph node/routing
      modules, and directly affected tests/documentation.

## Notes

- Keep `prd.md` focused on requirements, constraints, and acceptance criteria.
- Lightweight tasks can remain PRD-only.
- For complex tasks, add `design.md` for technical design and `implement.md` for execution planning before `task.py start`.
