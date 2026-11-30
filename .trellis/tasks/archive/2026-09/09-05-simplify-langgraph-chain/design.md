# Compact LangGraph topology design

## Current boundary

The compiled graph is assembled in `socionics_agent/graph/builder.py` with
`GraphState` from `socionics_agent/graph/state.py`. The exported server graph
uses `_server_runner`; local `GraphRuntime` injects a transient runner. Both
must continue to use one compatible topology.

## Target topology

```text
START
  -> bootstrap_and_validate
  -> initial routing
      -> await_answer (live pause)
      -> replay_answer (replay pause)
      -> ingest_answer
      -> call_model
      -> completed / failed

await_answer/replay_answer -> ingest_answer
ingest_answer -> call_model or answer pause or failed
call_model -> prepare_action or failed
prepare_action -> validate_action or persist_sanitized_state or failed
validate_action -> execute_transaction or persist_sanitized_state or failed
execute_transaction -> persist_sanitized_state
persist_sanitized_state -> post-persist routing
post-persist routing -> call_model, await_answer, replay_answer,
                         provider_retry, repair_decision, completed, failed
provider_retry/repair_decision -> call_model
completed/failed -> END
```

The exact implementation may keep one small routing node after bootstrap or
fold that decision into the bootstrap node, provided the compiled graph keeps
conditional routing and rejects caller-seeded internal state.

## Consolidation rules

1. Marker-only nodes are inlined into adjacent nodes or represented by their
   conditional edge function. Required lifecycle events remain emitted by a
   surviving boundary.
2. The three request markers become phase selection inside `call_model`; the
   provider receives the same phase-specific tool surface and request summary.
3. `execute_domain_run` and `normalize_model_response` become one
   `prepare_action` boundary. It retains safe projection, provider-response
   conversion through `ToolCall`, `pending_tool_call(s)` population, and stable
   failure codes.
4. `validate_action` remains the pre-transaction policy/audit boundary.
   `execute_transaction` remains the only action mutation boundary.
5. `persist_sanitized_state` remains the answer/provider privacy boundary and
   clears transient execution fields before pause/terminal checkpoints.

## Compatibility constraints

- Do not move raw answer text into `GraphState`, `Command.update`, or a saved
  checkpoint.
- Do not introduce `Command(goto=...)` routing for normal transitions;
  conditional edges remain the routing source of truth.
- Preserve the server subclass guard and local runtime resume behavior.
- Preserve public function imports used by direct tests until affected tests
  are intentionally migrated; compatibility aliases are acceptable if they do
  not remain registered graph nodes.

## Verification strategy

- Inspect compiled topology with `graph.get_graph()` and assert removed nodes
  are absent and target nodes/edges are present.
- Run graph-native tests for topology, live pause/resume, replay, provider
  retry, repair exhaustion, persistence failure, and server contract.
- Scan graph state/events/checkpoint projections for raw answer text in the
  existing privacy-sensitive scenarios.
