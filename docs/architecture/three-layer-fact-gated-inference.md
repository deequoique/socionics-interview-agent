# Three-Layer Fact-Gated Inference

This document defines the minimum boundary for the first-stage fact and
inference contracts. It is an architectural contract, not a claim that every
legacy interview entry point has migrated to this path.

## Data Flow

```text
relationship / expression
        | raw dialogue, context, emotion, pressure
        v
FactExtractor -> FactCandidates -> FactVerifier -> ConfirmedFacts
                                                |
                                                v
                                      InferenceEngine -> InferenceState
                                                          |
                                                          v
                                                   QuestionIntent
```

The relationship layer may render a candidate confirmation or a
`QuestionIntent` in different styles. It must not write verification status,
evidence grade, candidate scores, ranking, or stop conditions.

The fact layer is the only layer that can promote a candidate into a
`ConfirmedFact`. `EventFact`, `FactCandidate`, and `FactVerificationRequest`
are input-side contracts; they are not inference evidence by themselves.

The inference layer accepts only `ConfirmedFacts`. Its projection contains
structured event fields, source turn IDs, evidence grade, counterevidence,
alternative explanations, and verification metadata. It does not receive raw
narrative, auxiliary signals, relationship context, user preferences, or
rendered text.

## Trust And Restore Boundary

External JSON may create candidate or verification-request values, but it may
not directly create an authoritative ledger. `ConfirmedFacts.from_dict` and
`FactVerifier.from_dict` are structural restore functions for a trusted
private store: they require the current schema version and verify operation
links, response sources, confirmation IDs, denial state, supersession state,
the one-active-version-per-candidate invariant, and (for a verifier restore)
the registered candidate/provenance links. These functions are not an
authentication mechanism: the private store decides whether the bytes are
trusted before calling them. It remains responsible for access control,
compare-and-swap/version checks, and rejecting user-supplied payloads at the
candidate/request boundary. No password or HMAC scheme is introduced for
ordinary in-process callers.

Fact verification is transactional. Candidate registration, each operation,
and the final ledger consistency check share one rollback boundary. A failed
batch cannot leave candidates, statuses, history, denial markers, or
supersession markers partially applied.

Corrections are field-level merges over the latest fact version. Only
`situation`, `actual_action`, `decision_factors`, `outcome`,
`alternative_explanations`, and `counterevidence` are user-correctable.
Source turns, conversation identity, raw narrative, evidence grade, version,
and verification metadata remain owned by the trusted fact layer. A correction
after a denial links the newly confirmed version to the denied confirmation;
reconfirmation also gets a new event revision and confirmation ID.

## Inference Evidence And Cache Identity

Every ranking or score claim must cite at least one current
`ConfirmedFact.confirmation_id`. Stale or fabricated references are rejected,
and no type ranking or score is emitted when the active fact set is empty.
Fact-keyed counterevidence and alternative explanations retain their
descriptive text; theory-produced claim-keyed annotations must cite current
confirmation IDs.

`TheoryRulesIdentity` is the cache contract. It freezes a JSON-compatible
configuration and computes its digest from the configuration and version. A
rules object may expose that identity directly or expose a JSON-compatible
`config` with a version. A callback that exposes only a type/version or a
caller-supplied digest remains callable for compatibility but is uncacheable;
the engine gives each invocation a fresh input identity.

`InferenceState.fact_ledger_digest` is computed from the effective active
confirmed-fact projections. A fact correction therefore invalidates the old
snapshot even when unrelated ledger operations have not changed the active
set.

## Module Ownership

- `socionics_agent/facts.py`: immutable fact, candidate, verification-request,
  ledger, and question-intent models. Historical verifier imports are
  re-exported for compatibility.
- `socionics_agent/fact_verification.py`: candidate registration, transactional
  confirm/deny/correct transitions, restore validation, and audit derivation.
- `socionics_agent/inference.py`: confirmed-fact projection, theory boundary,
  evidence-reference validation, content-addressed rule identity, inference
  snapshots, and question-intent planning.
- `socionics_agent/errors.py`: shared boundary errors, including
  `FactGateError`.

Integration code may adapt these contracts, but it must not bypass the fact
verifier or pass relationship-layer state into `InferenceEngine.update`.

## Conversation-First Runtime

The interview coordinator routes normal input before extraction. Production
`ProviderFactExtractor` sessions select `ProviderConversationPolicy`, which
uses strict semantic routing and contextual expression contracts. The offline
policy is only a deterministic fixture. Routing and expression receive no
theory rankings and have no ledger-write capability.

`interview/progress.py` owns private typed event drafts and confirmation
bindings. Draft fields can be absent; they become `EventFact` candidates only
when complete. Extraction receives source-eligible user turns from one active
event scope. Topic changes suspend drafts and invalidate confirmation scope;
conversation, assistant, and verification turns are not independent evidence.

`interview/natural_flow.py` handles conversational transitions. Natural assent
invokes the existing verifier for exactly one candidate ID, revision, content
digest, and assistant presentation turn. Summaries are deterministic and show
the claims, not IDs or source metadata. Resume re-presents a candidate before
accepting assent. Older checkpoints default to no natural-confirmation binding.

Natural correction creates a new pending candidate and a private revision audit
link. If it corrects active evidence, the old candidate is withdrawn and stale
inference is cleared in the same transaction. Fresh assent is required before
the new version can enter inference. The low-level explicit `correct()` API
keeps its original immediate-verification semantics.

Private progress is saved through the existing manifest/CAS transaction and
excluded from safe summaries. Restore validates draft sources and the exact
displayed content of confirmation bindings. Provider routing/reply failures leave
durable evidence unchanged and disable the current in-memory assent target until
re-presentation. Draft-question expression failure falls back to a deterministic
question without discarding a validated contribution.

Mixed turns retain the original user message as non-evidence. The router must
select unique, non-overlapping verbatim conversation and factual spans. Only the
factual excerpt enters extraction, with parent turn ID and offsets validated on
restore. The answer and event response commit atomically; the last deterministic
summary alone carries a confirmation binding. Topic and skip instructions cannot
become narrative sources through this path.

Fact-eliciting draft questions use constrained rendering: the application chooses
one fixed question for the requested missing field. The provider can select only
an optional exact whole user-source quote from the active scope. It cannot author
a question, add a factual premise, choose another field, or quote a substring
that drops source context/negation. Extra output keys are rejected. Invalid
selections fall back to the field question without a quote. This does not prove
live semantic routing or freeform conversational quality, which remain unverified.

Topic changes and support/skip replies suspend candidate IDs separately from the
current queue, as well as drafts. Completing another event does not re-present
these candidates or block its inference. Explicit review resumption restores one
candidate; ID-specific verification remains available. Legacy incomplete pending
candidates recover into drafts without changing their original history or ledger.
All provider output is recursively validated against `FACT_EXTRACTION_JSON_SCHEMA`
using `jsonschema` before metadata normalization or draft conversion, including
required keys and `additionalProperties` in nested objects. This strict JSON wire
boundary is separate from the existing typed/structured fact APIs.
