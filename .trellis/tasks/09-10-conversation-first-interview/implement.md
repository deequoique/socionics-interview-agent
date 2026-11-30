# Implementation Plan

## Approved Revision In Progress (2026-09-18)

This section supersedes historical complete-field, quote-selection and
error-drop policies below. User approval and existing in_progress status
authorize implementation. No commits, spawned agents or paid calls.

- [x] Update PRD/design/plan before runtime edits.
- [ ] Persist technical failures privately; block evidence and bound calls.
- [ ] Normalize harmless surplus output while retaining essential validation.
- [ ] Add field statuses, bounded probes, draft corrections and separate scopes.
- [ ] Fix inference invalidation/queue denial and command/assent routing.
- [ ] Add diagnostics and regressions; run full suite and offline CLI transcript.
- [ ] Update durable specs and report limitations/results to main.

Ownership excludes tests/test_conversation_resilience_acceptance.py, AGENTS.md,
quality-guidelines.md and docs/diagrams. Preserve confidence-removal changes.

- [x] Inspect coordinator, renderer, extractor, CLI, and verification constraints.
- [x] Persist requirements, design, and research.
- [x] Task was already `in_progress` at implementation handoff; implement
  directly as requested, without spawning agents or replaying activation.
- [x] Add typed private drafts, progress, and immutable confirmation bindings;
  validate persisted sources and presentation content with old-state defaults.
- [x] Implement structured production semantic routing and contextual
  conversation expression, with injectable providers and conservative failures.
- [x] Implement scoped draft accumulation and one-missing-detail follow-up.
  Fact-eliciting wording is constrained by the application to the requested
  field. It derives any exact whole user-source quote locally, without a
  quote-selection provider call or provider-authored question/premise.
- [x] Implement one-question opening, version-bound natural confirmation,
  unconfirmed revisions, active-evidence withdrawal, topic suspension, and
  re-presentation on resume.
- [x] Unify CLI dispatch and update help, README, architecture, and evaluation docs.
- [x] Add focused multi-turn state-machine and injected-provider regressions.
- [x] Run focused/full suites, compile checks, help smoke, and static synthetic
  evaluator; record durable boundaries in the backend spec.
- [x] Complete mixed conversational-plus-factual turn handling (A13): separate
  reply and verbatim factual excerpt, persist parent/offset provenance, and commit
  both dialogue paths atomically. Topic/skip directives cannot become facts.
- [x] Fix all four P2 reviewer reproductions, including fresh pending/active
  correction rollback probes, and rerun focused/full verification.
- [x] Fix the final two P2 findings: normalize only harmless optional metadata
  before enforcing essential provider schema/provenance rules, and remove
  freeform provider fact questions.
- [ ] Broad live-provider corpus and independent quality/naturalness evaluation
  remain unverified. A later bounded synthetic live contract smoke does not
  satisfy this criterion.
- [ ] Parent to perform independent review and present the scoped commit plan
  for user approval. This implementation agent was instructed by the parent not
  to commit; this is not a user rejection of the project's approval workflow.
  Task remains `in_progress` pending that handoff.

## Validation

```sh
python3 -m unittest tests.test_fact_gate tests.test_fact_interview tests.test_fact_interview_store tests.test_interview_evaluation tests.test_interactive_cli
python3 -m unittest discover -s tests
python3 -m socionics_agent interview --help
```

Inspect evaluation script CLI before synthetic evaluation. Exercise fragments,
idea requests, topic switches during confirmation, natural corrections, and
resume through CLI. Spy on zero extraction/theory calls for pure conversation
and zero theory calls for unconfirmed drafts. Cover paraphrases, mixed intent,
stale assent, queues, source isolation, provider/save failures, old checkpoints,
support precedence, and safe output privacy. Evaluate naturalness separately;
report production evaluation unverified if unavailable. pyproject.toml declares
no lint/type-check command; inspect other configuration before choosing checks.

## Implementation Handoff (2026-09-18)

Mandatory review defects are fixed: natural assent uses a persisted binding;
natural correction no longer calls the auto-confirming correction API; drafts
accumulate in one scope; fake missing fields remain absent; support/refusal and
pure conversation bypass extraction; confirmation prose omits IDs/source
metadata; CLI English assent reaches the coordinator; the obsolete narrative
gate test now checks queue preservation and context updates.

Production is not regex-only: a `ProviderFactExtractor` automatically selects
`ProviderConversationPolicy`. Tests inject strict semantic outputs, bilingual
corrections/assent, malformed/uncertain output, timeout, and expression failures.
No live provider calls were made. A13 is implemented in the follow-up pass:
the conversational request is answered independently and the factual span alone
reaches extraction. The original mixed message is a non-evidence control turn;
the excerpt's exact parent/offset link is checked on restore. A generated reply
never replaces or changes the canonical confirmation presentation.

Fact-eliciting wording now has a constrained contract: the application renders
the question for the requested missing field and derives any exact whole source
turn locally from the active draft scope. There is no quote-selection provider
call. Provider-authored question/prose does not enter this path, preventing an
unsupported price/return premise from becoming a follow-up. Support/skip
suspends unfinished drafts and candidates until explicit review resumption.
This is not a semantic-quality guarantee for live routing or flexible
conversational replies.

Independent reviewer findings addressed:

1. Partial outputs undergo candidate/provenance metadata validation before the
   draft branch. Missing candidate IDs and malformed confidence metadata are
   rejected transactionally.
2. Older incomplete pending candidates without bindings recover as drafts on
   resume, start, and explicit review. Historical candidates and ledgers remain.
3. Non-object correction JSON returns `correction_object_required`; the CLI
   continues and accepts subsequent valid commands.
4. Topic changes suspend candidate IDs separately from the current queue.
   Confirming a new event does not re-present the old one or block inference;
   explicit resumption restores one target. Explicit ID APIs still work.
5. Harmless optional representation metadata is normalized before the actual
   `FACT_EXTRACTION_JSON_SCHEMA` check. Candidate kind, identity, provenance,
   source spans, revision authority, factual content, and unknown essential
   keys remain strict. Legacy structured APIs remain separate.
   `jsonschema>=4.23,<5` is declared in pyproject.toml; 4.26.0 was installed
   and used for verification.
6. The application, not the provider, owns fact-eliciting wording and local
   source quotation. Tests reject provider-authored price/return premises and
   ensure constrained questions cover all four requested fields.

Correction fault tests start from fresh valid pending and active targets. Each
asserts the attempted save contains a revised candidate before injecting failure,
then checks unchanged memory and durable state. The earlier ineffective second
correction probe was removed from the confirmation rollback test.

Validation completed:

```sh
python3 -m unittest tests.test_interview_review_regressions tests.test_mixed_interview tests.test_conversation_first_interview tests.test_conversation_provider tests.test_fact_gate tests.test_fact_interview tests.test_fact_interview_store tests.test_interview_evaluation tests.test_interactive_cli
# 135 tests, OK
python3 -m unittest discover -s tests
# 365 tests, OK
python3 -m compileall -q socionics_agent tests
git diff --check
python3 -m socionics_agent interview --help
python3 scripts/evaluate_fact_interview.py --fixture synthetic --output /tmp/conversation-first-interview-evaluation.json
```

The synthetic report measures the static evaluator fixture only, not this
runtime's live extraction or naturalness. No lint/type-check configuration was
found in pyproject.toml or separate Ruff/Mypy/Pyright/Flake8/Tox configs.
The first pass had an argparse line-wrap assertion failure, fixed by whitespace
normalization. Earlier scripted draft-question fixtures were superseded when
draft wording and source quotation became local, eliminating that provider call.
The final narrow fixes passed 135 focused and 365 full-suite tests. No live
provider calls were made in that validation pass.

Preexisting changes in AGENTS.md, backend quality-guidelines.md, and
docs/diagrams were not modified. No commit or task archival was performed.

## Follow-up: Remove Routing Confidence (2026-09-18)

Removed the self-reported confidence field from `ConversationRoute`, the
production route schema/validation, and shared route fixtures, plus the `<0.8`
gate in `natural_flow.py`. The route prompt already contained no confidence
instruction; its schema now requests none. All constructor usages were checked
and the offline clarification fixture's positional score was removed.

Semantic kinds, typed route checks, mixed/correction source validation,
canonical confirmation bindings, and exception protection remain. Extraction,
field, and theory confidence are unchanged. Updated the current acceptance
matrix and backend spec without rewriting prior verification history.

Validation:

- Focused conversation/provider/mixed/review/gate/interview/store/evaluation/CLI
  suites: 137 tests, OK.
- `python3 -m unittest discover -s tests`: 367 tests, OK.
- `python3 -m compileall -q socionics_agent tests`: passed.
- `git diff --check`: passed.

Tests explicitly cover score-free conversation, event contribution, and bound
assent; malformed routes and provider errors preserve durable state and prevent
subsequent assent from confirming an old target. Existing mixed canonical
presentation, source isolation, revision, queue, and resume tests remain green.

No live providers were invoked in the confidence-removal validation. Removing a confidence threshold does not fix
API failures or establish live routing quality. The strict contract no longer
accepts legacy route payloads containing the removed field. Task remains
`in_progress`; no commit, agent spawn, or changes to the preexisting AGENTS.md,
quality-guidelines.md, or docs/diagrams edits were made.

## Resilience Follow-up Verification (2026-09-18)

An outstanding requested field is now marked unavailable only by an explicit
unknown, declined, or not-applicable answer. A support route is not enough:
an emotional pause such as `我现在很难受，需要先缓一下` suspends the draft with
the field still `asked`, produces no candidate, and leaves the ledger/theory
unchanged. Explicit skip wording embedded in a longer support turn remains a
decline, preserving the one-field answer semantics.

Structured-provider coverage injects the production `support` route for both
an explicit unknown and a skip. It verifies that routing is followed by local
draft handling only: no additional extraction or expression call, no theory
call, no forced confirmation. These are injected contract tests; they do not
measure live provider classification quality, latency, or paid API behavior.

Validation after the follow-up:

```sh
python3 -m unittest tests.test_conversation_provider tests.test_conversation_resilience_runtime tests.test_conversation_resilience_acceptance tests.test_mixed_interview
# 48 tests, OK
python3 -m unittest discover -s tests
# 389 tests, OK
```

No live provider calls were made in the emotional-support follow-up; no commits,
task archival, or edits to preexisting
`AGENTS.md`, backend `quality-guidelines.md`, or `docs/diagrams` were made.

## Final Review Regressions And Live Smoke (2026-09-18)

Final review added two narrow protections. An existing active draft remains
active when a non-`new_event` turn yields both a complete other-scope candidate
and an unrelated partial draft; the partial is suspended. The old scope is
removed only when an extracted draft or complete candidate has its stable scope
identity. Shared source turns and source-set inclusion are provenance only, so
ambiguous same-source scopes remain independent. Error-code projection now
permits only known application-owned adapter codes; an injected
`provider_payload_SECRET-123` becomes `fact_extraction_invalid` in safe result,
private audit, and content-free diagnostics.

Short-answer continuation passes the active draft's scope ID as validated,
non-evidence extraction context. A deterministic or production extractor must
reuse that ID explicitly to continue the draft; a fresh ID is deferred even if
it cites every active source turn and the current answer.

Luna separately ran a user-authorized live smoke against the configured endpoint
with synthetic messages only: four successful calls, timeout 25 seconds, zero
retries. It observed an event route (`昨天买了一个键盘`), a conversation route
for an explanation request, a nonempty 34-character expression, and extraction
of one `DraftExtraction` draft with no candidates after schema validation. Calls
took 2.1–6.6 seconds; the SDK reported successful 2xx responses without exposing
an exact HTTP status. There was no live theory call. Initial sandbox
`APIConnectionError` instances before escalation were not provider failures.
This is a bounded transport/contract smoke, not broad live semantic-quality,
naturalness, reliability, or latency validation.

Validation after final review fixes:

```sh
python3 -m unittest tests.test_conversation_resilience_runtime tests.test_conversation_resilience_acceptance tests.test_conversation_first_interview tests.test_conversation_provider tests.test_mixed_interview tests.test_interview_review_regressions tests.test_fact_interview
# 102 tests, OK
python3 -m unittest discover -s tests
# 396 tests, OK
python3 -m compileall -q socionics_agent tests
git diff --check
```
