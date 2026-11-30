# LangGraph Runtime Migration Implementation Plan

## 0. Pre-implementation Gate

- [x] Confirm the final PRD/design with the user and run `task.py start` only
      after explicit approval.
- [x] Resolve and pin mutually compatible LangGraph, checkpointer, CLI/Agent
      Server, and client SDK versions; record the supported Python matrix.
- [x] Capture the current deterministic test baseline and supported CLI command
      matrix before changing runtime wiring.
- [x] Record the pre-cutover commit as the code rollback point:
      `ee4c6decccb4f270ae806eb778cd027d0d5e526c`.

## 1. Freeze Transport and Graph Contracts

- [x] Define versioned request, resume/answer, progress event, interrupt, safe
      error, and final result contracts shared by local CLI and Agent Server.
- [x] Define the graph identity envelope and canonical digest calculation.
- [x] Define typed graph state and strict serialization/validation tests.
- [x] Add dependency/configuration metadata, including `langgraph.json`, while
      keeping the existing CLI wired to the old runtime.

## 2. Build the Graph Core

- [x] Add `langchain-core` and `langchain-openai` with compatible pins and a
      provider-neutral adapter that maps strict domain tools and streamed tool
      calls without checkpointing SDK objects.

- [x] Implement pure routing functions and explicit nodes for bootstrap,
      selection, answer interrupt/ingest, analysis, provider call,
      normalization, validation, domain transaction, repair/retry,
      finalization, completion, and failure.
- [x] Inject policies, adapters, answer sources, registries, and stores through
      a per-run dependency container; checkpoint only serializable state.
- [x] Reuse `AssessmentPolicy` and `ToolExecutor` for all domain legality and
      mutations; do not reimplement scoring or theory behavior in nodes.
- [x] Compile the graph with an in-memory saver for deterministic tests.
- [x] Add topology, route matrix, terminal-state, and node-isolation tests.

## 3. Add Native Persistence and Resume

- [x] Select the supported durable local LangGraph checkpointer and map
      validated `run_id` to `thread_id` plus a versioned namespace.
- [x] Validate all behavior-affecting identity fields on initial invoke and
      every resume before provider execution.
- [x] Implement live interrupt/resume, replay progression, pause, explicit
      recovery, and final completion over native graph checkpoints.
- [x] Reject old JSON-only checkpoints with a stable safe error; implement no
      importer or compatibility fallback.
- [x] Add corruption, identity mismatch, stale resume, checkpoint failure,
      idempotency, and cross-thread isolation tests.

## 4. Prove Runtime Parity

- [x] Run old and graph runtimes over deterministic full replay, single-turn,
      threshold-stop, ambiguous, reversal, information-observation, Quadra,
      and failure fixtures.
- [x] Compare selected questions, committed evidence and score histories,
      stop/finalization semantics, safe traces, and evaluator inputs.
- [x] Verify provider retry does not replay committed transactions and decision
      repair retains its existing budget and rollback behavior.
- [x] Run privacy assertions against graph state projections, emitted events,
      errors, and logs.
- [x] Do not proceed to CLI cutover until semantic differences are either fixed
      or explicitly recorded and approved.

## 5. Add Agent Server and Web-ready Streaming

- [x] Export the compiled graph from a stable application module and register
      it in `langgraph.json`.
- [x] Document and verify local Agent Server startup.
- [x] Run the documented HTTP/SSE smoke path: create a thread, stream to an
      answer interrupt, resume with a structured answer, pause again at the
      next question, and verify the raw answer is absent from saved state.
- [x] Verify concurrent threads remain isolated and caller-supplied identities
      cannot access another thread.
- [x] Ensure server-visible progress/result events use the versioned safe
      transport contract; document that raw state/debug APIs require future
      deployment authentication and authorization.

## 6. Convert the CLI to a Thin Client

- [x] Replace orchestration inside supported `interactive`, tool replay, and
      single-turn deterministic check commands with the graph runtime/client
      facade. Keep the older batch `tool-check` and `scoring-check` commands
      explicitly isolated and labeled as legacy diagnostics.
- [x] Preserve terminal draft behavior and safe human/JSON rendering while
      consuming graph interrupts and streamed events.
- [x] Keep a documented local CLI invocation mode over the shared graph
      contract and expose Agent Server HTTP/SSE for future Web clients. A
      separate remote-CLI transport is deferred because it is not required by
      the accepted CLI-retention/Web-readiness scope.
- [x] Update CLI tests for new checkpoint behavior, resume, back/pause/quit,
      exit codes, output privacy, and remote transport failures.
- [x] Remove the old `ToolLoop` from supported runtime construction paths after
      all cutover tests pass; retain only an explicitly documented legacy test
      seam if still required by baseline evaluation.

## 7. Documentation and Final Validation

- [x] Update README architecture, installation extras, local graph execution,
      Agent Server, HTTP/SSE usage, CLI local/remote modes, checkpoint reset,
      privacy, and rollback documentation.
- [x] Update durable backend specs with the accepted graph state, persistence,
      transport, error, logging, and concurrency contracts discovered during
      implementation.
- [x] Run `python3 -m unittest discover -s tests -v`.
- [x] Run Python compilation for `socionics_agent`, scripts, and tests.
- [x] Start the local Agent Server and run the documented HTTP/SSE smoke path.
- [x] Run deterministic CLI smoke paths with no network credentials.
- [x] Review the final diff for provider coupling, answer/label leakage,
      duplicated orchestration, and accidental legacy checkpoint support.

## Rollback Points

- **R1 — graph core only:** revert dependency/state/topology additions if the
  required domain contracts cannot be represented without duplication.
- **R2 — before server exposure:** keep graph local-only if transport events or
  thread isolation fail privacy review.
- **R3 — before CLI cutover:** restore old CLI wiring if parity or UX tests fail;
  graph checkpoints are disposable and are not converted backward.
