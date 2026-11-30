# Design: natural interview flow

Task: `.trellis/tasks/09-19-natural-interview-flow`. Requirements and acceptance live in
`prd.md`; this file records how the runtime changes.

## 1. Acceptance model: present-and-continue

Today a complete `EventDraft` becomes a pending candidate, the renderer reads it back, and the
fact enters the ledger only after natural assent bound to that presentation
(`orchestrator.verify`, `natural_flow.handle_user_input` assent branch). Under decision B the
application accepts a complete candidate immediately and keeps talking.

- New coordinator helper `_accept_candidate(state, verifier, candidate, *, reason)`:
  1. append a `ConversationTurn(speaker="system", turn_kind="verification",
     text="[fact_verification] accepted_by_default <candidate_id>")` and use its `turn_id` as
     `response_turn_id` for `FactVerifier.confirm` (the verifier only requires an identifier
     and source turns, `fact_verification.py:307-335`);
  2. append `InterviewAuditEvent(event_type="fact_accepted_by_default", status="confirmed",
     candidate_ids=(candidate_id,), resulting_fact_ids=...)`;
  3. leave `pending_candidate_ids` untouched (natural path never enqueues), set
     `progress.recent_candidate_id`, clear `progress.confirmation`.
- Callers: `submit_narrative` (complete candidates from extraction) and
  `draft_flow.finish_draft_turn` (draft completed by a field answer) call `_accept_candidate`
  for every complete `event_fact` candidate in the turn, then `_run_inference`, then compose one
  reply (section 3). Multiple complete candidates in one turn are all accepted; the reply
  mentions at most the newest one.
- Ledger contract stays `facts.py` as-is: the accepted fact carries
  `verification_status="user_confirmed"` and `action="confirm"`. Trade-off: the ledger cannot
  distinguish explicit from default acceptance; the audit event type and
  `safe_summary()["acceptance_counts"]` (`explicit`/`by_default`) carry that information.
  Changing `FACT_VERIFICATION_STATUSES` is out of scope (PRD).
- Explicit API (`verify`, `:confirm/:deny/:correct`, `awaiting_confirmation` status,
  `ConfirmationBinding`) is retained for programmatic callers and for resuming pre-change
  checkpoints that still hold pending candidates. Natural assent/denial with no bound candidate
  is routed as `conversation` (no error code).

## 2. Objection and correction after acceptance

- Route context (`ProviderConversationPolicy._call`) adds `recent_facts`: up to 3 most recent
  active facts as `{index, situation, actual_action, decision_factors, outcome}`, newest first,
  no IDs. The coordinator keeps the `index -> candidate_id` map for the turn.
- `_ROUTE_SCHEMA` gains `target_index: integer|null`. Instruction: for `correction`/`denial`
  that refers to an already-told event, set `target_index`; default null means "the most
  recent". Deterministic fixture always returns null.
- `natural_flow._revise_candidate` generalises: target = bound pending candidate, else the
  active fact at `target_index`, else `recent_candidate_id`. The revision is created exactly as
  today (new candidate id, revision+1, audit `candidate_revised`, deny of the old active fact
  in the same transaction) and then passed to `_accept_candidate` instead of being enqueued for
  assent. Inference state is cleared and re-run.
- `denial` with a resolvable target and no replacement: deny the active fact (withdrawal turn as
  today), clear inference, compose a `withdrawal_question` reply asking what actually happened.
- `draft_flow.revise_draft` unchanged (drafts are not yet accepted).

## 3. Expression layer replaces templates

`renderer.py` keeps ownership of *what* is said (intent) and delegates *how* to a composer.

- New frozen dataclass `ExpressionIntent` in `models.py`:
  `kind` ∈ {`opening`, `field_question`, `continue_after_fact`, `non_event`, `revision_notice`,
  `withdrawal_question`, `final_review`, `closing`}; optional `requested_field`,
  `anchor_quote`, `fact` (accepted fact fields as plain dict), `missing_fact` (first theory
  `unresolved_questions` entry or None), `facts_for_review` (tuple of fact dicts), `style`.
- `ConversationRenderer(style, composer=None)`. Every public render method builds an
  `ExpressionIntent`, calls `composer.compose(intent, state)` when a composer exists, validates,
  and falls back to the local wording on `None`, exception or validation failure
  (`observe("expression", "fallback:<kind>")`). `render()` for `QuestionIntent` maps to
  `continue_after_fact` with `missing_fact=question_intent.missing_fact`; the planner's
  constant English `goal`/`preferred_context` are no longer rendered.
- `ProviderConversationPolicy.compose(intent, state)`: one `responses.create` call with
  `_EXPRESSION_SCHEMA`. Instruction (fixed, English): colloquial Chinese, 1–3 short sentences,
  speak like a curious interviewer not a counsellor; for question kinds end with exactly one
  concrete question about a past action, decision or outcome; for `field_question` the question
  must ask for `requested_field` and nothing else; for `continue_after_fact` reflect at most one
  short clause of `fact` and, when `missing_fact` is present, steer the question toward it; never
  ask the user to confirm or judge accuracy, never invent details, no personality labels or
  rankings, no disclaimers, no IDs. `DeterministicConversationPolicy.compose` returns `None`.
- `respond()` instruction (free conversation) changes: drop "Acknowledge … without pressure"
  for non-support routes and replace "Ask at most one grounded question if useful" with "End
  with exactly one concrete question that moves toward a specific past event"; support and
  mixed keep their current rules.
- Validation (`_validate_wording` + new `_validate_expression`): existing label/ID checks;
  ≤ 300 chars; question kinds must end with `?`/`？`, `closing` must not; reject any retired
  phrase. Retired phrases (also the AC4 list): 「这样理解准确吗」「有不对的地方可以直接改」
  「不需要给自己贴人格标签」「也不用迎合任何预设」「我这样理解你刚才说的事」「先说你实际做了什么即可」
  「这段内容更像自我评价」「为了obtain」「我想先确认一个具体部分」「请按当前步骤继续」.
- Local fallback wording is rewritten once (plain, short, no disclaimers, no confirmation
  solicitation) and stays deterministic so offline suites can assert on it. Crisis
  `support_pause` and `end` texts stay local-only (never composed).
- Fixed strings in `draft_flow.py` (declined / unknown prefix / side-correction notice) and
  `natural_flow.py` (clarification budget, mixed fallback) route through the same composer with
  kinds `revision_notice` / `non_event` and local fallbacks.

## 4. Inference and failure handling

- `_run_inference(state, verifier)` runs synchronously after acceptance in the same turn
  (the follow-up question wants `unresolved_questions`). On success: `inference_status="ready"`,
  `question_intent` set. On any exception: commit `inference_status="failed"`,
  `inference_error_code=<safe code>`, audit `inference_failed`, and **continue** composing the
  reply with `missing_fact=None`. No `_error_result`. The next acceptance re-runs inference
  because `inference_state is None`. `:retry` still works.
- `theory._call_provider` wraps the schema:
  `text={"format": {"type": "json_schema", "name": "socionics_theory_inference",
  "strict": False, "schema": THEORY_OUTPUT_JSON_SCHEMA}}` (`strict` false because the schema
  has open `object` properties and empty `required`).
- `InterviewResult.error_code` is set only when `response.kind == "error"`; `cli._interview`
  prints `[状态]` under the same condition.

## 5. Final review and completion

- `RouteKind` gains `finish` (user signals ending). Provider instruction: choose `finish` only for
  an explicit wish to stop or wrap up. Deterministic fixture: regex 「结束|就到这|差不多了|
  不聊了|finish|that's all」. CLI command `:finish`.
- New status `awaiting_final_review` in `INTERVIEW_STATUSES`. On `finish` with active facts:
  compose `final_review` (prose recap of accepted facts, one question "有哪件不对吗？"), fallback
  numbered list. On `finish` without facts: `closing`, status `completed`.
- In `awaiting_final_review`: `correction`/`denial` behave as section 2 then re-present the
  review; `assent`, `conversation`, or `finish` → `closing` response (kind `end`), status
  `completed`. `event_contribution` leaves review and is processed normally.
- `_response_for_state` handles the new status on resume by re-rendering the review.

## 6. Data flow per user turn (natural path)

```
user text
 └─ route (provider, 1 call; context += recent_facts)
     ├─ conversation/support/topic/finish → respond/compose (1 call) → commit
     ├─ correction/denial → revise or withdraw → accept → inference (0–1) → compose (1) → commit
     └─ event_contribution/mixed → extract (1 call)
          ├─ draft incomplete → compose field_question (1) → commit
          └─ complete → accept → inference (0–1) → compose continue_after_fact (1) → commit
```
Worst case 4 provider calls per turn (route, extract, inference, compose); today's worst case
is 3. Acceptable for now; noted as a follow-up item.

## 7. Compatibility

- Old checkpoints: `awaiting_confirmation` with pending candidates still resumes through the
  explicit path; `progress.confirmation` bindings validate as before; new audit event type and
  status are additive. `adapter_identity.renderer` stays `ConversationRenderer`.
- Public API: `InterviewCoordinator.verify/confirm/deny/correct/retry_inference` unchanged.
- Tests coupled to template text (`tests/test_mixed_interview.py` ×5, ~27 other equality
  checks) are updated to the new fallback wording or to structural assertions (`kind`, ends
  with question mark, referent present).

## 8. Rollback

Single task commit; `git revert` restores the assent-gated flow. No data migration: checkpoints
written under the new flow contain only additive fields, so reverting the code still loads them
(`awaiting_final_review` would fail `INTERVIEW_STATUSES` validation on resume; acceptable for a
rollback of an interactive tool, documented in the commit message).
