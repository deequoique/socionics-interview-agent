# Migrate agent runtime to LangGraph

## Goal

Replace the hand-written agent orchestration loop with a LangGraph-based
runtime so that model/tool transitions, persistence, resume, and failure paths
are expressed as an explicit state graph while preserving the Socionics
assessment semantics and auditability that the project already owns.

## Background

- The current A1 acceptance path is the provider-neutral `ToolLoop` /
  `ToolExecutor` runtime in `socionics_agent/loop.py` and
  `socionics_agent/tools.py`; `Adaptive24QController` is a legacy compatibility
  path rather than the target architecture.
- Assessment behavior is owned by policies such as
  `SingleTurnThresholdStopPolicy`, not by the model adapter.
- The runtime currently owns one-question transaction boundaries, tool schema
  validation, deterministic evidence/scoring updates, retries, pause/resume,
  atomic checkpoints, privacy-safe output, and checkpoint identity validation.
- The package is currently dependency-free by default; only OpenAI support is
  optional. Introducing LangGraph changes that installation contract.

## Requirements

- Model the active A1 workflow as a compiled LangGraph graph with explicit,
  named nodes and conditional transitions for question selection, answer
  acquisition, model analysis, tool execution, persistence, repair/retry,
  pause, completion, and terminal failure.
- Keep domain rules in existing policy, schema, scoring, information-theory,
  and tool-execution components. Graph nodes may orchestrate these components
  but must not duplicate or weaken their validation rules.
- Keep provider integration behind a provider-neutral boundary implemented
  with `langchain-core` Runnable/message/tool contracts. Use
  `langchain-openai` for the supported OpenAI model integration; LangGraph must
  not make provider SDK objects part of graph state or domain contracts.
- Define a typed, serializable graph state whose privacy-safe projection and
  evaluator inputs preserve the existing separation between answers,
  reasoning, labels, and public artifacts.
- Provide durable checkpointing and deterministic resume behavior for live and
  replay runs, including fail-closed validation of protocol, question-bank,
  model, policy, tool-schema, and semantic configuration identity.
- Prefer LangGraph's native checkpointer contract (`thread_id`, checkpoint
  namespaces, and graph state snapshots) as the authoritative persistence
  model; retain application-level identity/digest validation around it.
- Establish a new checkpoint schema and storage namespace. Existing JSON
  checkpoints are intentionally unsupported and may be deleted or ignored;
  no importer, compatibility reader, or migration command is required.
- Preserve the frozen 24-question bank, deterministic scoring semantics,
  information-observation ledger, Quadra logic, stop policy, and evaluator
  boundaries.
- Route the supported CLI execution paths through the LangGraph runtime and
  keep deterministic fake-adapter coverage for offline tests.
- Export the graph through a LangGraph Agent Server-compatible application
  with thread/run APIs and streamed events suitable for a future Web client.
- Keep the existing CLI as a thin interface over the same graph contract. It
  may invoke the graph locally or connect to the Agent Server, but it must not
  retain a separate orchestration implementation.
- Provide local Agent Server configuration and documented HTTP/SSE development
  workflows without requiring a Web frontend.
- Retire or clearly isolate the hand-written orchestration path after parity is
  demonstrated so that there is one authoritative A1 runtime.
- Add LangGraph packaging metadata and document supported installation and
  local execution commands.
- Deliver the migration in reviewable stages with a rollback point before the
  CLI switches to the graph runtime.

## Acceptance Criteria

- [x] The active A1 workflow runs through a compiled LangGraph graph; tests can
      assert its node/transition topology and exercise every terminal state.
- [x] Interactive, replay, deterministic smoke, pause/resume, retry/repair,
      checkpoint failure, provider failure, and successful completion behavior
      have graph-runtime regression coverage.
- [x] Existing policy, tool schema, scoring, information observation, Quadra,
      privacy, and evaluator tests remain semantically equivalent and pass.
- [x] A run cannot resume under mismatched protocol, question bank, model,
      policy configuration, tool schema, or other behavior-affecting graph
      identity.
- [x] Legacy JSON checkpoints are rejected with a clear, privacy-safe error;
      no old run is silently resumed under the graph runtime.
- [x] No raw answer text, private labels, provider payloads, or unrestricted
      reasoning are added to safe results, traces, logs, or graph metadata.
- [x] The supported CLI paths no longer instantiate the old orchestration loop
      as their authoritative runtime.
- [x] The existing interactive and replay CLI workflows remain supported and
      delegate to the same compiled graph used by the Agent Server.
- [x] A local Agent Server can create/resume isolated threads, accept an answer,
      stream progress events, pause for the next answer, and return the same
      privacy-safe completion projection as the CLI.
- [x] Concurrent server threads cannot read or mutate one another's state, and
      caller-supplied thread/run identities are validated before persistence.
- [x] Dependency installation, architecture, graph topology, checkpoint
      behavior, and migration/rollback instructions are documented.
- [x] `python3 -m unittest discover -s tests -v` and Python compilation pass in
      a clean environment with the declared runtime dependencies installed.

## Out of Scope

- Changing the Socionics theory rules, frozen question bank, scoring weights,
  stop thresholds, or evaluator labels.
- Replacing deterministic assessment policy, scoring, or `ToolExecutor`
  validation with LangChain's generic Agent abstractions.
- Adding a Web UI, production cloud deployment, LangSmith dependency, RAG, or
  a new application database solely as part of this migration. A local
  Agent Server and the persistence backend required by its checkpointer are
  in scope.
- Running the formal frozen Pilot or changing its dataset split.
- Migrating or preserving any checkpoint produced by the pre-LangGraph
  runtime.

## Compatibility Decision

- Existing pre-LangGraph checkpoints and run data are intentionally discarded;
  the new runtime starts with a new graph/checkpoint version and provides no
  migration path.
- The CLI remains supported as a thin client of the same graph contract used
  by the local Agent Server.
- This task delivers Web-ready HTTP/SSE communication and no end-user Web UI.
