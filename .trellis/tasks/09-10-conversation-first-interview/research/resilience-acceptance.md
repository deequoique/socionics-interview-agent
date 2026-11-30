# Conversation Resilience Acceptance

## Scope and Handoff

User-approved policy: conversation fail-open, extraction best-effort, evidence
fail-closed. This acceptance slice owns only this document and
`tests/test_conversation_resilience_acceptance.py`. Runtime, existing tests,
task metadata, and specs belong to the parent/runtime worker. No live calls,
new agents, commits, or shared checkpoint directories are used.

Tests exercise `InterviewCoordinator.handle_user_input`, `submit_narrative`,
`confirm`, `deny`, `resume`, `safe_summary`, and the private store's public
`load` API. `ProviderConversationPolicy` receives an in-process structured
client. Extractors are injected and delegate to the existing offline extractor
or return typed `DraftExtraction`/`EventDraft` contributions. The existing
recording theory fixture captures evidence passed to inference.

No private coordinator methods, monkeypatched transactions, invented error
fields, or exact fallback templates are required. All state lives in temporary
directories. Chinese strings are necessary user-input fixtures.

## Early Integration Assumptions

- Input preservation means the original user text is available after private
  store reload, not that it becomes an evidence source. Safe summaries must
  not expose it. Route failure must not call extraction or change ledger/theory.
- A technical fallback should acknowledge service/technical interruption rather
  than claim the user was ambiguous. A broad wording check avoids a fixed script.
- Partial scopes can be active or suspended. The test does not choose queue
  order or introduce new draft state fields; distinct work must be recoverable.
- Clarification retains the existing requested-field referent, so a subsequent
  short factual answer still fills the intended field after reload.
- Explicit unknown reasons can leave a deferred draft or produce an unconfirmed
  candidate with empty motives, as permitted by the updated design. They cannot
  supply a fabricated motive, auto-confirm evidence, or restart the same question
  merely because review resumed. No field-status implementation is prescribed.
- Theory may run when confirmation occurs or when the queue drains. After
  confirm A / deny B completes, inference must reflect only confirmed A. Exact
  provider-call counts and whether unchanged evidence is recomputed are not fixed.
- Natural Chinese `确认` acts on the current presented binding, not queue length.
  Explicit English management-command behavior is outside this test's scope.

Existing tests in `test_conversation_provider.py` originally expected complete
durable rollback on route failure. `test_conversation_first_interview.py`
originally rejected Chinese generic confirmation for multiple pending candidates.
Those expectations conflict with the approved revision; their owners must
reconcile them. This slice does not edit or weaken those tests.

## Must-Have Evidence Safeguards

| Contract | Acceptance test suffix | Observable gate |
| --- | --- | --- |
| Private failure retention; no implicit evidence | `route_exception_retains_private_input_without_evidence_changes` | Reload retains user input; safe summary excludes it; ledger, inference, extractor/theory calls unchanged; technical response does not leak exception detail |
| Failed routing invalidates old assent authority | `route_exception_cannot_reuse_previous_confirmation_binding` | Subsequent natural assent cannot confirm the previously presented candidate |
| Denial after existing inference is durable | `confirm_a_infer_submit_b_deny_b_persists_a` | B leaves pending work; A remains active; inference and ledger reload successfully |
| Denial drains queue without stranding confirmed evidence | `confirm_then_deny_remaining_queue_updates_confirmed_evidence` | Inference eventually runs on A only, even though final action was denial |
| Clarification is not evidence | `clarification_preserves_requested_draft_field_across_resume` | Same event/requested field survives; short answer is accepted; clarification is excluded from draft sources |
| Draft correction is not confirmation | `draft_correction_changes_only_requested_value_without_confirmation` | Corrected action persists in the same scope; other unknown fields stay absent; no ledger/theory write |
| Multiple partials do not erase a whole turn or merge events | `two_partial_contributions_survive_as_separate_scoped_work` | Original turn persists; two incomplete, distinct scopes survive reload without evidence promotion |
| Complete event does not erase unrelated partial work | `complete_plus_partial_keeps_partial_after_confirmation_and_resume` | Partial survives before/after confirming the complete event and reloading; only complete event enters ledger |
| Natural assent has one visible target | `natural_confirm_uses_presented_binding_not_hidden_queue` | Exactly the bound candidate becomes active; hidden candidate remains pending after reload |
| Unknown is not an invented motive | `unknown_reason_is_not_invented_or_reasked_after_review_resume` | Known details survive; no automatic confirmation/theory; repeated reason question is avoided; any later confirmed motive list remains empty |

These are blocking behavioral contracts, not optional diagnostics. Passing
normalization or logging checks cannot compensate for violating them. Existing
fact-gate, mixed-provenance, revision-binding, and persistence suites remain
necessary integration coverage; this file does not replace them.

## Normalization and Observations

| Case | Classification | Required handling / limits |
| --- | --- | --- |
| Non-mixed `event_contribution` carries surplus `factual_text` | Normalization acceptance, `nonmixed_extraneous_factual_text_uses_original_input` | Continue using the entire original user text. The fixture supplies an invented motive in the surplus field to prove it is ignored, not silently extracted. Evidence still requires confirmation. |
| Missing route kind, invalid provenance, overlapping mixed spans, unbound confirmation | Evidence safeguard, not harmless normalization | Do not infer authority or replace source text. Existing suites cover detailed invalid-payload cases. |
| Representation-only metadata/schema extras | Candidate normalization observation | Do not make the test require blanket rejection or blanket acceptance of unknown fields; distinguish provenance/authority from nonessential representation. |
| Lexical coincidences and phrasing variation | Log-only observation, not semantic proof | Do not infer intent or grounding quality from keywords alone; no strict response templates or personality heuristics in these tests. |
| Stage latency, bypasses, normalization and failure counts | Privacy-safe operational observation | Measure stage/category/counters only. Do not log raw user text, dialogue, provider request/response bodies, exception payloads, credentials, or secrets. |

No unbounded retries or unbounded provider chains. The route-exception fixture
has a small request ceiling and is entirely offline. It is not a production
timeout/latency test. The full design calls for a local technical fallback with
no further provider call. Private narrative storage is intentional and is not
permission to emit raw logs. Safe-summary and exception-disclosure assertions
cover part of privacy; a complete operational logging audit remains the parent's
responsibility.

## Validation Snapshot

Initial run on 2026-09-18, while the runtime worker was changing shared files:

```sh
python3 -m unittest -v tests.test_conversation_resilience_acceptance
```

The initial 10-test version produced 1 pass and 9 failing tests. Non-mixed
surplus-span normalization passed. Observed failures were private input loss on
route exception; denial persistence failure after existing inference; no theory
update when denial drained the queue; requested field cleared on clarification;
ignored draft correction; rejection of two partials; dropped partial alongside
a complete event; Chinese assent rejected because of hidden queue length; and
repeated reason questioning after an explicit unknown response.

These are ordinary failing assertions, not skips or expected failures. The
unknown-reason assertion was aligned with the parent's approved empty-motive
candidate option, not with a particular runtime implementation. A separate
stale-binding safeguard was then added, bringing the suite to 11 tests. Results
are snapshots, not an assertion that concurrently edited runtime is final.

Subsequent validation after concurrent runtime changes:

- Acceptance suite: **11 tests, OK**. No skips or expected failures.
- Neighboring integration command below: **96 tests run, 67 failure reports**
  (including subtest failures). The acceptance tests passed in that run.
- Failure categories include old durable-rollback expectations, queue-based
  generic-assent rejection, exact resumed-question expectations, and the removed
  `draft_follow_up` provider call. Mixed-source eligibility and Chinese renderer
  wording also failed and need owner review; do not classify every failure as an
  obsolete test without checking the underlying evidence/privacy contract.
- Both owned files passed whitespace inspection using
  `git diff --no-index --check /dev/null <file>` (no diagnostics; exit 1 denotes
  differing files). Ordinary `git diff --check` does not inspect untracked files.
- Full discovery was not run by this slice because the neighboring suite is
  already red and its runtime/tests are owned by another agent.

Recommended integration commands:

```sh
python3 -m unittest -v tests.test_conversation_resilience_acceptance
python3 -m unittest tests.test_conversation_resilience_acceptance tests.test_conversation_first_interview tests.test_conversation_provider tests.test_mixed_interview tests.test_interview_review_regressions tests.test_fact_interview tests.test_fact_interview_store
python3 -m unittest discover -s tests
git diff --check -- tests/test_conversation_resilience_acceptance.py .trellis/tasks/09-10-conversation-first-interview/research/resilience-acceptance.md
```

Live semantic accuracy, conversation naturalness, production latency, and paid
provider behavior remain unverified. The parent will send these acceptance tests
to the runtime worker for integration; this slice makes no runtime edits.
