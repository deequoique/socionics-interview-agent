# Design

## Decision

Keep the evidence gate; remove the conversation gate. Separate conversational
progress from evidence readiness. Do not weaken FactVerifier or let a response
model write ConfirmedFacts.

## Flow

1. A conversation policy routes using recent dialogue, topic, draft, and the
   displayed confirmation target. Distinguish conversation, event contribution,
   verification, correction, and support. Pure conversation bypasses extraction;
   mixed messages may contain both conversational intent and factual content.
2. Production semantic routing uses a structured provider contract, not just
   keywords. Inject deterministic fixtures for tests. Uncertain/invalid routing
   cannot authorize evidence changes; persist the input as a private non-evidence
   turn and respond with an honest technical fallback, not user ambiguity.
3. Expression receives context and a bounded conversational intent. Introduce
   provider-backed contextual responses with minimal safe fallbacks, not only
   template variations. Exclude rankings and personality suggestions.
4. Extract event contributions into a scoped draft whose fields may be absent.
   Do not fill missing values with placeholder prose. Ask one useful detail at
   a time, at most once per field/scope unless intentionally reopened. Persist
   explicit field statuses and defer unresolved required fields. Empty unknown
   motives are allowed by EventFact and must not imply absence of motivation.
   Keep separate partial events, pursuing one and suspending others.
5. Present one faithful natural paraphrase. Persist its candidate ID, immutable
   content/version binding, and assistant presentation turn ID. Natural assent
   invokes FactVerifier for that target only, never the entire pending queue.
6. Natural corrections create an unconfirmed revised version requiring renewed
   presentation and assent. Corrections to active evidence must invalidate
   affected inference and retain history; inspect verifier semantics first.
7. Theory still consumes only active ConfirmedFacts, not drafts or raw chat.

## State and Safety

Add typed private conversational progress: topic/question history, active draft
and user sources, suspended candidate references, current confirmation binding.
Topic changes suspend unfinished work and invalidate the assent target without
confirming or denying it. Re-present before resuming confirmation. Clarification
must not leave a generic yes targeting an unrelated old prompt.

Conversation-control turns are not factual sources. Short factual answers remain
eligible. Assistant questions may clarify referents but cannot supply facts.
Confirmation summaries must cover the claims being approved; retain faithful
deterministic rendering rather than trust unrestricted model paraphrase.

Checkpoint additions need defaults or explicit version handling. Old checkpoints
must not gain an implicit assent target; re-present pending facts first. Reuse
transactional persistence and keep raw drafts/dialogue out of safe summaries.

## Ownership and Compatibility

Use small interview-owned policy/provider and draft/confirmation modules.
Orchestrator coordinates transactions; renderer owns expression; CLI owns I/O
and delegates normal lines to handle_user_input. Preserve structured APIs,
retry, pause, and safe JSON. Keep low-level explicit correction semantics
separate from the natural correction flow. Legacy graph/24Q changes are excluded.

## Tradeoffs and Rollback

Drafts retain complete-fact inference without burdening each turn. Contextual
providers add latency and failure modes; inject them and retain honest fallbacks.
Offline fixtures prove contracts, not production conversation quality. Reject
unsupported checkpoints on rollback; no ledger migration or auto-confirmation.

## Approved Resilience Revision (2026-09-18)

Remove the quote-selection provider call. Ground questions in the requested
field and exact source context without adding factual premises. Keep canonical
confirmation wording compatible with persisted exact presentation validation;
any future wording version needs explicit migration, not silent invalidation.
Normalize harmless surplus representation fields before essential validation;
never normalize away missing kind, invalid provenance, overlapping mixed spans
or revision authority. Non-mixed contributions use the full original message.
Lexical coincidences are observations, not semantic proof or evidence vetoes.
Do not describe a model judge as guaranteeing grounding.

Failed route/response inputs are durable private control turns, not extraction
sources. Technical fallback performs no further provider calls. Valid mixed
contributions may proceed with a local response fallback. Corrections revise
the current draft without confirmation and preserve its scope/source history.
Ledger mutations invalidate stale inference even when active facts do not
change; infer remaining valid facts after the queue drains. Store invariants
remain strict. Instrument stages without logging text, bodies or secrets.

Support routing is not by itself an unavailable-field answer. Only direct,
bounded unknown/declined/not-applicable replies may change the requested field
status. Distress or a request to pause instead suspends the active draft and
leaves the field as previously asked, preventing a support response from
manufacturing an unknown value or advancing confirmation.
