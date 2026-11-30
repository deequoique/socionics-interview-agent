# Assessment Policy Runtime Contract

## Scenario: LangGraph orchestration and checkpoint identity

### Scope

The supported A1 orchestration boundary is a compiled LangGraph graph. Graph
nodes own routing, lifecycle events, thread isolation, and graph snapshots;
`AssessmentPolicy` and `ToolExecutor` remain the sole owners of assessment
legality and atomic domain mutation.

### Contracts

- Graph state uses the versioned `a1-langgraph.v1` envelope and a validated
  `thread_id` / `run_id` identity.
- Behavior identity includes protocol, question-bank version/digest, model,
  policy name/version/digest, and tool-schema digest. Resume fails closed when
  the saved identity digest differs.
- Do not use LangGraph's `checkpoint_ns` as an application schema version. In
  LangGraph 1.2 it participates in subgraph addressing; keep application
  versioning in the graph state identity instead.
- The supported dependency set is LangGraph 1.2 with checkpoint core 4.x and
  SQLite saver 3.1. Saver 2.0 with checkpoint core 3.x is incompatible at the
  serialization API even when installation resolution appears possible.
- Graph checkpoints retain only answer-free respondent metadata and opaque,
  random hand-off tokens. Raw live answers and replay cases stay in bounded,
  expiring, thread-scoped process memory and are never checkpointed. SSE/
  progress events and safe result projections are separate allowlisted
  contracts and must not expose raw answers, labels, provider payloads, or
  unrestricted reasoning.
- A replay case capability is recoverable only while its process-local hand-off
  is alive. After restart or expiry, the caller must resubmit the replay source;
  the runtime fails closed instead of reconstructing answers from graph state.
- Web clients subscribe to LangGraph `custom` stream events. `updates`, values,
  and state/debug endpoints are private operator surfaces because node updates
  can include the embedded domain checkpoint even when the result projection
  itself is safe.
- Agent Server thread IDs are UUIDs. Application run IDs remain domain
  identifiers and must be mapped explicitly rather than assumed to satisfy the
  server transport constraint.

### Required tests

- Compiled topology includes explicit success, pause, and failure terminals.
- In-memory and SQLite savers isolate threads and restore them across runtime
  instances.
- Changed behavior identity rejects resume before provider execution.
- Agent Server export imports successfully and its deterministic replay emits
  privacy-safe results over the same compiled graph.
- Local HTTP/SSE smoke verifies health, assistant registration, UUID thread
  creation, a first `answer_required` interrupt, HTTP command resume, a second
  interrupt for the next question, and absence of the submitted answer in the
  persisted state projection.

## Scenario: Provider-neutral assessment workflow policies

### 1. Scope / Trigger

Use this contract whenever a change affects question-batch progression, analysis completion, stopping/finalization, provider tool schemas, or checkpoint resume semantics.

Runtime code owns execution order, answer visibility, transactions, idempotency, persistence, and provider failure boundaries. `AssessmentPolicy` owns whether a tool call is legal in the current assessment mode and how a committed tool event changes policy state. This prevents scoring or early-stop rules from becoming implicit executor behavior.

### 2. Signatures

```python
class AssessmentPolicy(Protocol):
    name: str
    version: str

    def tool_definitions(self) -> tuple[dict[str, Any], ...]: ...
    def validate_tool_call(self, state: RunState, call: ToolCall) -> None: ...
    def on_tool_committed(
        self,
        before: RunState,
        after: RunState,
        call: ToolCall,
        result: Mapping[str, Any],
    ) -> None: ...
    def semantic_config(self) -> Mapping[str, Any]: ...
```

Runtime construction:

```python
ToolLoop(..., policy=BaseFullReplayPolicy(...))
ToolExecutor(..., policy=BaseFullReplayPolicy(...))
```

The default tool-loop protocol for this policy is `a1-tools.full-replay.v1`.

### 3. Contracts

`AnalysisBatchState` is the durable batch checkpoint:

```text
batch_id
question_ids
answer_ids
status: pending_answers | pending_analysis | analyzed
observed_answer_ids
analysis_action_call_ids
created_sequence
analyzed_sequence
```

Transitions:

```text
live ask   -> pending_answers -> submit exact answers -> pending_analysis
replay ask -> pending_analysis
pending_analysis -> observe every current answer -> later analysis action -> analyzed
```

Valid analysis actions are a committed effective `revise_candidates`, a committed `set_current_ranking`, or a non-empty committed `record_open_discriminations`. An action before full observation coverage does not count. Read-only calls and `propose_stop` never count.

Every checkpoint created by a tool loop must bind:

- `runtime_policy_name`
- `runtime_policy_version`
- canonical `runtime_policy_config`
- `runtime_policy_digest`
- `tool_schema_digest`
- protocol version, model version, respondent, and question-bank version/content digest

`BaseFullReplayPolicy` exposes no score fields or score stop reasons. It requires all 24 answers, an analyzed final batch, and a complete unique 16-type ranking. `propose_stop` records only a counterfactual decision and returns `continued: true` without changing the phase.

### 4. Validation & Error Matrix

| Condition | Stable error |
|---|---|
| Ask while answers are pending | `answers_pending` |
| Ask before current batch is analyzed | `analysis_required_before_next_questions` |
| Ask a duplicate/unavailable question | `duplicate_question` / `question_not_available` |
| FullReplay call contains a scoring key/value | `scoring_argument_forbidden` |
| Finalize before all 24Q | `incomplete_run` |
| Finalize before last batch analysis | `analysis_required_before_finalize` |
| Finalize without the complete 16-type permutation | `incomplete_ranking` |
| FullReplay uses a score stop reason | `invalid_stop_reason` |
| Resume changes policy name/version/config/digest | explicit checkpoint policy mismatch |
| Resume changes tool definitions | `checkpoint tool schema mismatch` |
| Policy post-hook fails after handler mutation | reject transaction and restore pre-call state |

Provider errors, policy errors, and tool errors must never expose answer text or provider payloads in safe error messages.

### 5. Good/Base/Bad Cases

- Good: ask three questions, observe all three answers, record one unresolved distinction, then ask the next batch.
- Base: all answers are ambiguous; observe each as `ambiguous`, record a non-empty open discrimination, and continue without forcing a Top-4 or score.
- Bad: set a ranking before observing the current answers and reuse it to unlock the next ask. The early action must not count.
- Bad: resume a checkpoint with different batch sizes or tool schema. Resume must reject instead of adopting new defaults.

### 6. Tests Required

- Schema round-trip: current batch and history preserve IDs, status, coverage, action calls, and sequences.
- State matrix: first ask allowed; second ask blocked until observation coverage plus a later analysis action.
- Live mode: reversed answer submission is canonicalized to the pending-question order and preserves batch ID/creation sequence.
- Transaction rollback: handler or policy failure leaves no partial state and persists a rejected audit record.
- FullReplay schema: no `score_delta`, score threshold, score summary, or `score_threshold_reached`.
- Resume: provider failure at `pending_analysis` reacquires only the current answers through `get_answer_refs`, without re-asking or duplicate observation.
- Synthetic smoke: 24/24, every answer observed exactly once, every batch analyzed, completed report marked synthetic.

### 7. Wrong vs Correct

#### Wrong

```python
if score >= threshold:
    state.phase = "completed"  # executor decides assessment semantics
```

#### Correct

```python
policy.validate_tool_call(state, call)
result = executor.dispatch(call)
policy.on_tool_committed(before, state, call, result)
executor.commit(state, result)
```

If the policy hook rejects, restore `before` before writing the rejected transaction. A future `ThresholdStopPolicy` may add scoring schemas and stop rules, but it must reuse these runtime transaction, batch, visibility, and checkpoint contracts.

## Scenario: Evidence scoring and threshold convergence

### 1. Scope / Trigger

Use this contract whenever a policy exposes `score_delta`, derives convergence, stops questions before q24, restores a scoring checkpoint, or renders scoring traces.

Scoring and stopping are separate concerns. `ScoredFullReplayPolicy` records counterfactual convergence but completes all 24Q; `ThresholdStopPolicy` permanently closes questions at first accepted convergence and then allows finalization correction only.

### 2. Signatures

```python
EvidenceScoringConfig(
    score_deltas=(-2, -1, 0, 1, 2),
    min_leader_score=3,
    min_margin=2,
    min_stable_batches=2,
)

ToolLoop(..., policy=ScoredFullReplayPolicy(...))
ToolLoop(..., policy=ThresholdStopPolicy(...))

write_run_artifacts(result, json_path) -> tuple[Path, Path]
```

Scoring policies use `a1-tools.scoring.v1`; they must reject FullReplay or experimental v0.3 checkpoints rather than silently rewriting protocol identity.

### 3. Contracts

- A non-zero score application cites direction-compatible evidence and consumes each `(candidate_type, answer_id)` at most once.
- One atomic candidate update may cite multiple distinct observations from the same source answer; they produce one score application with one deduplicated answer ID. A later update must not score that candidate from the same answer again.
- `score_application_history` is the score source of truth. On restore, each candidate score and `scored_answer_ids` must equal replayed history, including the empty-history total of zero.
- Convergence requires one unique `active` leader, ranking Top-1 alignment, minimum score, minimum margin, and the configured number of consecutive eligible batches.
- Tie, ranking mismatch, soft exclusion, reintroduction, or leader change resets stable batches.
- `threshold_stop_latched` is one-way. Once true, `ask_questions` remains forbidden even when a later ranking is invalid. Ranking mismatch may make finalization invalid; it never reopens questions.
- JSON is the audit source; Markdown is a deterministic projection. Both outputs must succeed as a pair or restore their previous contents.
- Human-facing scoring Markdown and CLI completion summaries use Simplified Chinese labels. Machine JSON field names, enum codes, policy/protocol identifiers, type codes, stable IDs, numbers, and Agent-authored reason text remain unchanged.
- Markdown renders known effect/blocker/stop codes as `中文释义（raw_code）`; unknown codes fall back to the raw value without failing.
- Markdown score rows include reason and stable answer/evidence/tool/application IDs. Ties list all tied leaders, equal runner-up score, and zero margin.
- A historical batch may show only state that was durably captured for that batch. Never fill a batch section from the final ranking or final candidate ledger; omit unavailable historical Top-k rather than fabricating it.

### 4. Validation & Error Matrix

| Condition | Result |
|---|---|
| Positive delta without support evidence | `score_evidence_mismatch` |
| Negative delta without counterevidence | `score_evidence_mismatch` |
| Candidate reuses an answer under a new evidence ID | `already_scored_answer` |
| One atomic update cites multiple observations from its one source answer | accept once; retain all evidence IDs and one answer ID |
| Threshold latch is set and Agent asks again | `questions_stopped_after_convergence` |
| Ranking Top-1 differs from score leader | no convergence/finalize; stable batches reset |
| Leader is tied, excluded, or reintroduced | no convergence; stable batches reset |
| Checkpoint score differs from replayed applications | reject checkpoint |
| `first_convergence` is absent from history | reject checkpoint |
| Second artifact replacement fails | restore both previous outputs and raise |
| Human projection receives an unknown enum code | render the raw code and continue |
| Historical batch has no durable Top-k snapshot | omit batch Top-k; never use final state |

### 5. Good/Base/Bad Cases

- Good: IEE receives two evidence-backed `+2` applications across eligible batches; FullReplay records convergence at q6 and continues, while ThresholdStop latches at q6 and finalizes.
- Base: all observations are ambiguous; no score is fabricated, all 24Q complete, and the report says `insufficient_information`.
- Bad: convergence latches, then a mismatched ranking resets phase and permits another question. The latch must keep phase finalizing and reject the ask.
- Bad: a checkpoint has `IEE.score=999` and an empty application history. Restore must reject it because replayed score is zero.
- Bad: a reversal run shows final `ILI=6` inside batch 1 where the persisted snapshot still has IEE leading. Historical projections must not backfill future state.

### 6. Tests Required

- Direction, reason, scope, candidate-answer dedup across calls, multiple same-answer observations within one atomic application, mixed old/new evidence, atomic rollback, and idempotent replay.
- Threshold latch followed by ranking mismatch and another ask.
- Stability matrix for mismatch, soft exclusion, reintroduction, tie, and leader change.
- Typed checkpoint round-trip, malformed records, ledger totals, first-convergence membership, and resume without duplicate scoring.
- Fault injection on the second artifact replacement; assert both old files survive byte-for-byte.
- JSON-to-Markdown ID correspondence, score reason visibility, tie score/margin, deterministic ordering, and answer/label privacy.
- Chinese UI labels, raw-code preservation, unknown-code fallback, and CLI summary fields.
- Reversal trace assertion that early batch sections do not contain final ranking/scores.
- Unchanged BaseFullReplay 24Q smoke plus steady, threshold, reversal, and ambiguous scoring smokes.

### 7. Wrong vs Correct

#### Wrong

```python
if latest_snapshot.threshold_reached:
    state.phase = "finalizing"
# A later ranking call changes phase and asks again.
```

#### Correct

```python
if convergence_is_first_accepted:
    state.threshold_stop_latched = True
if state.threshold_stop_latched:
    reject_future_questions()
# Final ranking may be corrected without reopening the questionnaire.
```

For trace projection:

```python
# Wrong: final state leaks into every historical batch.
render_batch_top4(state.candidate_ranking, state.candidate_ledger)

# Correct: use a durable batch snapshot, or omit the field when none exists.
render_batch_top4(batch.ranking_snapshot) if batch.ranking_snapshot else None
```

## Scenario: Single-turn assessment loop

Use this contract for the `a1-tools.single-turn-system-scoring.v5` protocol. It is a
new, deliberately incompatible projection of the same evidence and scoring
rules; legacy batch protocols and checkpoints remain readable but are never
silently migrated.

### Runtime shape

The business unit is one question and one answer. The initial model turn calls
`select_question` with one `question_id`. Each subsequent visible answer is
handled by exactly one `submit_turn_decision` call. That call may contain
observations, candidate/score changes, a complete current ranking, unresolved
discriminations, and a proposed `next_question`; the workflow decides whether
the proposal is legal after applying the decision. `finalize_assessment` is the
only normal tool in the finalizing phase.

`AssessmentTurnState` is durable and records `turn_id`, one question/answer,
decision status, evidence IDs, decision call ID, next-question proposal, and
sequence numbers. Replay and live answer sources share this state machine:
live pauses after one question, while replay reads only the selected question's
answer. Future answers, labels, and evaluator metadata remain invisible.

### Tool and transaction rules

The new policy exposes only the tool valid for the current phase. Legacy
`inspect_state`, `get_answer_refs`, `list_remaining_questions`,
`ask_questions`, and fine-grained mutation tools are not part of the normal
single-turn surface. The workflow projects the current QA, bounded candidate
summary, recent evidence, convergence state, unresolved distinctions, and
remaining questions directly into each stateless provider request. It does not
use `previous_response_id` or provider conversation state.

`submit_turn_decision` is one staged transaction. It validates current-answer
observations, maps local observation indexes to generated evidence IDs, checks
scope/reason and candidate-by-answer deduplication, derives evidence direction
and scores in the runtime, validates the ranking, derives convergence, validates
one legal next question, and then
writes one checkpoint. Any failure restores the pre-decision state; no partial
evidence, score, ranking, convergence, or next-question mutation is retained.

The model never supplies `score_delta`, support references, counterevidence
references, or candidate changes. The runtime applies every non-ambiguous observation to all candidates in its
declared `candidate_scope`, partitions those observations by their recorded
effect, and derives one score per candidate/source answer: weak or moderate
single-direction evidence has magnitude 1, strong evidence has magnitude 2, and mixed or fully ambiguous
evidence has delta 0. Multiple same-direction observations use maximum strength
instead of accumulating. Model-authored scoring or candidate-update fields fail
with `model_scoring_forbidden` or `model_candidate_updates_forbidden`.

`source_quote` is optional for every observation. When supplied, it should be a
short verbatim quote from the current answer. An abbreviated quote may contain
ellipses only when every non-empty segment is found exactly in the current
answer in the supplied order; the executor stores the real contiguous span
from the first segment to the last. Missing segments and paraphrases remain
`invalid_source_span`; an omitted or null quote simply produces an evidence
record without source offsets. Final-answer grounding checks treat such a
reference as uncited rather than invalid; malformed partial spans remain
invalid.

Validation errors are safe and field-oriented. A rejected decision may be
retried as model repair at most four times for the same answer. After five failed
attempts the run is `decision_repair_exhausted`; an explicit recovery action
may reset only that repair budget while retaining the same turn, answer, run
identity, and checkpoint semantics. A checkpoint write failure is a
persistence failure and immediately stops model retries; it is not a model
repair.

### Stop modes and checkpoints

Single-turn FullReplay records convergence per decided turn but continues one
question at a time through all 24 questions. Single-turn ThresholdStop treats
score convergence as provisional: it sets the durable one-way latch only after
the accumulated registered language signals produce a gate-eligible Quadra
that agrees with the current Top-1 type's registered Quadra. Missing,
low-confidence, or cross-layer-conflicting evidence keeps questioning within
the unused frozen 24Q bank; mixed/opposed observations lower confidence and
remain diagnostic rather than automatically blocking the gate. The checkpoint records
`final_convergence_turn_id` separately from the earlier `first_convergence` so
historical traces show the real stop turn. Stability is measured in consecutive
turns, not batches.

The Quadra mechanism loads `data/rules/quadra-language-rules.v0.1.json`. The
model may submit only registered observable feature IDs and strength values;
the runtime maps each feature to its registered axis/polarity and owns signal
IDs plus answer/question provenance. Signals never change candidate scores.
Registry version/digest is part of policy semantic identity, so changed rules
reject checkpoint resume. If all 24 questions are consumed
with unresolved Quadra evidence, deterministic finalization as
`all_24_completed` is rejected; the report must retain uncertainty with
`insufficient_information`.

New checkpoints bind protocol, policy/version/config, scoring config, question
bank digest, and tool-schema digest. Batch and turn state cannot be active in
the same run. Resume with incompatible identity or missing turn fields is a
safe compatibility error.

### Provider telemetry and safe trace

The compiled graph owns retry routing and durable retry counters: its
`provider_retry` boundary advances the retry state and each `call_model` /
domain-provider boundary performs one provider attempt. The OpenAI SDK uses no
hidden retry layer. The legacy `ToolLoop` retains its bounded retry behavior
only as a diagnostics/parity/rollback seam. Durable telemetry keeps monotonic
model-turn and HTTP-attempt indexes across live resume, records safe
status/latency/token counters, and does not count response parsing errors as
HTTP retries. Provider bodies, keys, URLs, and answer text are never
persisted.

An interactive CLI may render function-call argument deltas as user-visible
structured-decision JSON. The adapter forwards only the delta string and safe
tool metadata. Before terminal output, the CLI must redact `source_quote`
values across arbitrary SSE chunk boundaries. Observations, candidate
references, ranking, and next-question proposals may remain visible. This
preview is never treated as committed state; only the final parsed and
validated tool call may enter the transaction ledger.

Provider `tool_calls` must be validated as a complete list before any safe
projection or filtering. A mixed list containing a malformed item is rejected
with `invalid_tool_call`; valid items must not be executed after damaged items
are silently discarded.

Single-turn CLI and Markdown traces use Chinese per-turn sections and a
separate provider performance section for business turns, model turns, and
HTTP attempts. Default artifacts contain opaque question/answer/evidence IDs,
explicit model observations only when authorized, and no answer text, source
quotes, labels, or hidden chain-of-thought. JSON remains the audit source of
truth; Markdown is a deterministic projection and paired artifact writes must
roll back together.

For the local interactive CLI, terminal input is a multiline draft. Only a
standalone `:submit` commits it; EOF, interrupt, `:pause`, or `:quit` leave the
awaiting-answer checkpoint unchanged. `:clear` affects only the in-memory
draft. In the supported graph-native path, `:back` uses `GraphRuntime` to
rewind to the prior answer interrupt and resumes from the graph-owned
checkpoint; it does not reconstruct a `ToolLoop`. The explicit
`legacy-interactive` rollback path retains the historical
`LiveAnswerSource`/`ToolLoop` reconstruction as a diagnostics/parity/rollback
seam. Both paths are explicit local branch replacement, never an in-place
score-ledger mutation.

### Required tests and stable errors

Tests must cover one-answer visibility, phase-specific schemas, full replay
call count, live pause/resume, staged rollback, duplicate scoring, repair
exhaustion/recovery, threshold latch, reversal, checkpoint compatibility,
provider usage/status/retry boundaries, Chinese trace privacy/determinism,
CLI mode selection, system-owned score derivation, model scoring rejection, and
paired artifact failure. Quadra coverage must include the four-type-group
registry, runtime-owned provenance, single-axis low confidence, unknown/mixed
signals, opposed evidence, cross-layer conflict, score convergence without
Quadra latch, final convergence after a later verifier turn, q24 uncertain
finalization, and registry-digest resume rejection. Stable errors include
`question_not_available`, `decision_repair_exhausted`, `checkpoint_error`,
`questions_stopped_after_convergence`, `model_scoring_forbidden`, and explicit
checkpoint identity/schema mismatch codes.

## Scenario: Paired B0 versus current A1 evaluation

### Scope

Formal comparison uses only B0 and the current A1. B0 receives the complete
24Q case once and returns one complete 16-type ranking; it has no B1 protocol
text. A1 runs `SingleTurnThresholdStopPolicy` unchanged, including provisional
score convergence, Quadra language verification, continued questioning on an
unresolved gate, and q24 `insufficient_information` finalization.

### Cohort and privacy contract

The evaluator joins frozen visible cases, label sidecars, manifests, and safe
freeze metadata by opaque respondent ID. Membership, partition, group/source
identity, manifest digest, and complete 24Q shape must agree before any runner
is called. Each runner receives only `AgentCase`; the reference label remains
evaluator-only.

Private evaluation JSON may contain reference labels, correctness, confusion
matrices, and prediction transitions. Safe JSON/Markdown must omit those
fields as well as answers, source hashes/paths, source quotes, and free
reasoning. Private and safe projections are written as one rollback-capable
artifact set.

### Reporting contract

Report raw Top-1/3/4 numerators and denominators per successful arm, paired
improvement/regression/unchanged/net only when both arms succeed, and explicit
single-arm failures. Failed runs stay in the cohort/failure denominator but
not the accuracy denominator. A1 mechanism metrics include questions used,
first convergence, final gate, pre-q24 stop, q24 uncertainty, Quadra status,
and conflict count.

Operational telemetry is nullable. Model turns, HTTP attempts, latency, and
token values aggregate only observed values and publish the observed
denominator; missing usage is never converted to zero. One report binds one
B0 model version, one A1 model version, dataset/manifest/question-bank
identity, and one A1 protocol/policy/tool-schema/Quadra registry identity.
