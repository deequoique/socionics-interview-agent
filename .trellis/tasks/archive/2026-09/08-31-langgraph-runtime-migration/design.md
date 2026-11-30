# LangGraph Runtime Migration Design

## 1. Architectural Direction

The compiled LangGraph graph becomes the only authoritative A1 orchestrator.
Existing domain components remain authoritative for Socionics semantics:

```text
CLI (local or remote)          Future Web client
          \                         /
           \--- graph contract ----/
                       |
          LangGraph Agent Server / local runner
                       |
                 Compiled A1 graph
                       |
       +---------------+----------------+
       |               |                |
 AssessmentPolicy  ToolExecutor   LangChain adapter
       |               |                |
 scoring / theory  domain state    ChatOpenAI or fake
                       |
             LangGraph checkpointer
```

LangGraph owns orchestration, routing, interrupts, and graph snapshots.
`AssessmentPolicy`, `ToolExecutor`, validated schemas, scoring rules, and
theory registries continue to own domain legality and deterministic state
changes. Graph nodes must call those components rather than reproduce their
rules.

`langchain-core` supplies the provider-neutral Runnable, message, tool-call,
and streaming boundary. `langchain-openai` supplies the OpenAI implementation.
Generic LangChain Agent/AgentExecutor planning does not own assessment flow;
the compiled LangGraph topology remains the sole orchestrator.

## 2. Package Boundaries

Introduce a dedicated graph package, with final names adjustable during
implementation if repository conventions require it:

```text
socionics_agent/graph/
├── state.py       typed graph state and identity envelope
├── nodes.py       small node functions and dependency container
├── routing.py     pure conditional-edge decisions
├── builder.py     graph assembly and compilation
├── runtime.py     local invoke/resume/stream facade
└── app.py         Agent Server graph export
langgraph.json     local Agent Server declaration
```

The existing `schemas.py`, `policy.py`, `tools.py`, `scoring.py`, theory
modules, adapters, evaluation, and privacy-safe trace projection remain domain
modules. The current `ToolLoop` remains temporarily as a parity oracle and
rollback path until CLI/API cutover, then is removed from supported entry
points or isolated under an explicit legacy namespace.

The LangChain adapter translates bounded graph/domain requests into
`BaseMessage` input, binds the phase-specific strict tools, and translates
`AIMessage.tool_calls` back into the existing provider-neutral `ToolCall`
values. LangChain message/model instances are injected dependencies and are
never checkpointed.

## 3. Graph State

Use a typed, JSON-serializable state with four logical sections:

- **Identity:** graph schema/version, run/thread ID, respondent ID, protocol,
  question-bank version/digest, model identity, policy name/version/config/
  digest, tool-schema digest, and behavior-affecting registry digests.
- **Domain:** the validated `RunState` projection plus current turn, candidate,
  evidence, scoring, information-observation, and Quadra ledgers.
- **Orchestration:** current graph phase, pending action, provider attempt,
  decision-repair attempt, last committed tool call, interrupt reason, and
  terminal error code.
- **Output:** privacy-safe progress events and final result projection. Raw
  provider payloads, hidden labels, evaluator metadata, and unrestricted
  reasoning never enter this section.

Node boundaries serialize and validate domain objects. Arbitrary SDK objects,
open file handles, callbacks, and provider clients are injected dependencies,
not checkpointed state.

## 4. Graph Topology

The graph is explicit enough for topology tests and operational inspection:

```text
START
  -> bootstrap_and_validate
  -> route_phase
       -> select_question_request -> call_model
       -> await_answer (interrupt) -> ingest_answer
       -> analysis_request        -> call_model
       -> finalization_request    -> call_model
  -> normalize_model_response
  -> validate_action
       -> repair_decision -> call_model
       -> execute_transaction
       -> provider_retry  -> call_model
       -> terminal_failure
  -> route_after_commit
       -> route_phase
       -> completed
       -> terminal_failure
END
```

Exact node consolidation is permitted only when it does not hide materially
different durable states. In particular, answer interrupts, provider retries,
model repair, committed domain transactions, completion, and terminal failure
must remain independently observable.

One `submit_turn_decision` remains one atomic domain transaction. A graph
checkpoint does not replace transaction rollback: the executor stages and
validates all domain changes before the graph advances. A checkpoint failure
is terminal persistence failure, never a model-repair attempt.

## 5. Human Input and Streaming

Live assessment uses LangGraph interrupt/resume semantics:

1. The graph selects one allowed frozen question.
2. It emits a privacy-safe question/progress event and interrupts.
3. CLI or Web resumes the same `thread_id` with one answer payload.
4. The ingest node validates the payload and exposes only the current answer to
   the analysis path.
5. The graph streams safe lifecycle and decision-summary events, then either
   interrupts for the next question or completes.

Replay mode uses the same topology with a replay answer source and never makes
future answers visible. Event schemas are transport-neutral and versioned so
CLI rendering and future Web rendering consume the same semantic events.

## 6. Persistence and Compatibility

Use a LangGraph checkpointer as the authoritative store. `thread_id` maps to
the validated run identity; a versioned checkpoint namespace separates the new
runtime from all old JSON files. The local default should use a durable
LangGraph-supported backend suitable for one-machine development; tests use an
in-memory saver. Production database selection and hosting are deferred.

Every initial invocation and resume validates the complete identity envelope
before model or tool execution. A mismatch fails closed with a stable safe
error. If `--resume` finds only a legacy `*.checkpoint.json`, the CLI reports
that the checkpoint version is unsupported and starts nothing. No converter or
fallback reader is implemented.

Checkpoint records are private operational data, but do not contain raw live
answers or replay answer text. Those inputs cross the graph through bounded,
expiring, thread-scoped process-local hand-offs; graph state retains only safe
receipt metadata and opaque random tokens. A replay source must therefore be
resubmitted after process restart or hand-off expiry. Safe result/event
projection remains a separate contract. Agent Server state/debug endpoints
must not be treated as public end-user APIs in a future deployment without
authentication and per-thread authorization.

## 7. CLI and Agent Server

The CLI becomes a thin transport/presentation shell:

- local mode calls the graph runtime facade with the configured checkpointer;
- remote mode may use the LangGraph client/SDK against a configured Agent
  Server URL;
- both modes consume the same versioned input, interrupt, event, and result
  contracts;
- terminal draft UX (`:submit`, `:back`, `:pause`, `:quit`) remains a CLI
  concern, while assessment state transitions remain graph concerns.

`langgraph.json` exports the compiled graph for local Agent Server development.
The server supplies thread/run and streaming HTTP APIs. This task verifies
local HTTP/SSE behavior and graph isolation, but does not build a browser UI,
choose production hosting, or introduce LangSmith as a requirement.

## 8. Error, Privacy, and Concurrency Contracts

- Provider, validation, persistence, and domain failures use stable codes and
  privacy-safe messages; raw answers and provider payloads are not logged.
- Retry counters are durable and scoped to the current model action. A
  committed transaction is never replayed because of a transport retry.
- Decision repair retains the existing maximum-attempt semantics; persistence
  failure bypasses repair.
- Each request supplies and validates its thread/run identity. Checkpointer
  keys and dependency resolution are thread-scoped; no mutable graph-global
  `RunState`, adapter conversation, or answer source is shared across runs.
- Hidden evaluator labels and private dataset metadata remain physically
  outside graph input and state.

## 9. Rollout and Rollback

1. Add graph dependencies, state, topology, and deterministic tests without
   changing supported CLI entry points.
2. Run the old and new runtimes against deterministic fixtures and compare
   semantic results, terminal states, event order, and privacy projections.
3. Add Agent Server export and local HTTP/SSE tests.
4. Switch CLI commands to the graph facade only after parity gates pass.
5. Keep the pre-cutover commit as the rollback point. If the graph runtime
   regresses domain semantics, revert the CLI/server wiring without attempting
   to convert graph checkpoints back to legacy JSON.

Old checkpoint data is disposable by product decision, so rollback restores
code behavior only; it does not promise cross-runtime run recovery.

## 10. Trade-offs and Deferred Items

- LangGraph becomes a required runtime dependency, ending the dependency-free
  base installation in exchange for explicit orchestration and Web-ready
  serving.
- Local Agent Server development adds operational setup compared with the
  current single-process CLI.
- Production authentication, authorization, rate limiting, hosting, database
  sizing, observability backend, and browser UX are deferred. The graph and
  event contracts must leave seams for them without pretending they are
  already solved.
