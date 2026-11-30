# Natural interview flow: remove templates, lighter confirmation, fix theory format

## Goal

Make the fact-gated interview (`socionics-agent interview --adapter openai`) feel like a
conversation with a curious interviewer instead of a form: no canned template sentences,
far fewer explicit confirmation stops, replies that always push toward the next concrete
past event, and no misleading `[状态] 操作未完成` lines when nothing actually failed.

User-reported symptoms (session 2026-09-18, checkpoint `interview_20260918_234536`):

- Every event ends in a full read-back plus "这样理解准确吗？有不对的地方可以直接改。"
- After "是的" the CLI prints `[状态] 操作未完成：theory_provider_error`.
- A second "是的" gets a therapist-style mirror ("明白。你现在的方向很清晰…") with no
  follow-up question, plus `[状态] 操作未完成：confirmation_target_required`.
- Overall tone is "人机", too cautious, never drives the conversation forward.

## Confirmed facts (repository evidence)

- F1 `theory_provider_error` is deterministic, not transient. `_call_provider` sends the raw
  JSON schema as `text.format` ([theory.py:254](../../../socionics_agent/interview/theory.py:254));
  the Responses API rejects it with `400 Invalid value: 'object'` (verified live against the
  configured base URL). The extractor wraps correctly
  ([extractor.py:269](../../../socionics_agent/interview/extractor.py:269)). Consequence:
  inference has never succeeded with the openai adapter, so the planner-driven next question
  ([orchestrator.py:588](../../../socionics_agent/interview/orchestrator.py:588)) never appears
  and the flow falls back to the opening prompt after each confirmation.
- F2 The confirm itself is committed before inference
  ([orchestrator.py:539-553](../../../socionics_agent/interview/orchestrator.py:539)); the
  user-facing text "当前操作未完成，请按当前步骤继续。" from `_error_result`
  ([orchestrator.py:810](../../../socionics_agent/interview/orchestrator.py:810)) is wrong for
  this path. Existing tests use fake theory clients that accept any request shape, so F1 is
  untested.
- F3 A stray assent with no bound candidate is answered as a normal conversation reply but
  tagged `confirmation_target_required`
  ([natural_flow.py:66-69](../../../socionics_agent/interview/natural_flow.py:66)); the CLI
  prints the status line whenever `error_code` is set
  ([cli.py:696](../../../socionics_agent/cli.py:696)), even when `response.kind != "error"`.
- F4 All user-visible wording outside free conversation is hard-coded in
  [renderer.py](../../../socionics_agent/interview/renderer.py): opening request, draft field
  questions (4 fixed sentences, optional "你提到“…”。" anchor), confirmation read-back, the
  inference question template "为了{goal}，我想先确认一个具体部分：{missing}…不需要给自己贴人格
  标签，也不用迎合任何预设。", non-event nudge, support/end texts. Extra fixed strings live in
  [draft_flow.py](../../../socionics_agent/interview/draft_flow.py) (declined/unknown/revised
  notices) and [natural_flow.py](../../../socionics_agent/interview/natural_flow.py)
  (clarification budget, mixed fallback).
- F5 `QuestionPlanner.plan` emits near-constant English placeholders
  (`goal="obtain a user-confirmed event fact"`, `preferred_context="a recent comparable
  situation"`, [inference.py:440-459](../../../socionics_agent/inference.py:440)); only
  `missing_fact` carries signal (first unresolved theory question). The template then splices
  English into Chinese prose.
- F6 The provider expression prompt ([conversation_provider.py:112-121](../../../socionics_agent/interview/conversation_provider.py:112))
  says "Acknowledge uncertainty/refusal without pressure" and "Ask at most one grounded
  question if useful", which yields mirroring without a question.
- F7 Current spec ([conversation-first-interview.md](../../../.trellis/spec/backend/conversation-first-interview.md))
  forbids provider-authored wording on the draft-question path ("no provider-authored question
  can enter this path") and requires explicit natural assent bound to one presented candidate
  before a fact enters inference. Both rules are revised by R4/R5 (see design.md §1, §3).
- F9 No code path sets `status="completed"`; the CLI only exits on `:quit`
  ([cli.py:698-706](../../../socionics_agent/cli.py:698)). `FactVerifier.confirm` requires only
  an identifier for `response_turn_id` plus source turns
  ([fact_verification.py:307-335](../../../socionics_agent/fact_verification.py:307)), so a
  system verification turn can carry default acceptance without changing `facts.py`.
- F8 Test coupling to exact template text is small: 5 assertions in
  `tests/test_mixed_interview.py`; ~27 other `response.text` equality checks exist across
  `tests/` and need review when wording becomes provider-authored.

## Requirements

- R1 Fix the theory provider request format (F1) and add a test that asserts the request shape
  reaching `responses.create` (`text.format.type == "json_schema"`).
- R2 A theory/inference failure after a successful confirm must not surface as an error to the
  user; the fact stays committed, the assistant continues the conversation, and inference is
  retried automatically at the next inference trigger (F2).
- R3 The CLI prints the status line only for `response.kind == "error"`; conversational
  replies never carry an error code (F3).
- R4 Remove template sentences from the user-facing flow (F4, F5): opening, draft field
  questions, read-back, post-inference question, non-event nudge, revision notices are
  provider-authored, contextual, colloquial Chinese. Deterministic wording remains only as the
  protected fallback when the provider call fails or fails validation, and for the crisis
  support pause.
- R5 Present-and-continue acceptance (user decision B, 2026-09-19): a complete event enters
  the ledger and inference as soon as it is extracted; the assistant reflects at most one short
  clause of it inside its next question and does not wait for assent. The user can object at any
  time ("不对，其实是…" / "那件事不是这样"): a correction creates an accepted revision that
  supersedes the earlier fact, a bare denial withdraws it and the assistant asks what actually
  happened. Objections may target any of the last 3 told events, not only the newest.
- R5a Final review before completion: when the user signals they want to stop (natural wording
  or `:finish`), the assistant recaps all accepted events in prose and asks once whether any
  is wrong; corrections are handled as in R5, then the interview reaches `completed`. Today the
  interview has no completion path at all (nothing sets `status="completed"`), so this also
  defines completion.
- R5b The explicit programmatic verification API (`verify`, `:confirm/:deny/:correct`) and
  resume of pre-change checkpoints holding pending candidates keep working unchanged.
- R6 Every non-support assistant turn ends with exactly one concrete forward question aimed at a
  specific past action/decision/outcome; pure mirroring replies are not acceptable (F6).
- R7 Safety invariants that stay: no socionics type labels or rankings in wording, no private
  IDs, no invented user facts in questions, crisis pause behavior unchanged, extraction still
  uses only user turns, ledger never written by routing/expression.

## Acceptance Criteria

- [ ] AC1 With a fake `responses.create` that rejects any `text.format` lacking
      `type: json_schema`, confirming a complete event yields `inference_status == "ready"`.
- [ ] AC2 With a theory adapter that raises, confirming a complete event returns
      `response.kind != "error"`, `error_code is None`, the fact is in `confirmed_facts`, and a
      later confirm re-runs inference.
- [ ] AC3 Assent with no bound candidate returns a conversational reply with `error_code None`;
      `cli._interview` prints `[状态]` only when `response.kind == "error"`.
- [ ] AC4 No response text in a full openai-adapter scripted run contains any of the retired
      template sentences (list enumerated in design.md); offline/deterministic adapter still
      produces stable fallback wording so existing regression suites pass.
- [ ] AC5 Every assistant turn with `kind in {question, conversation, narrative_request}`
      ends with a question mark (`?`/`？`) unless the route is support/crisis.
- [ ] AC6 Wording validation rejects type labels, private IDs, and empty text; on rejection the
      deterministic fallback is used and a diagnostics `observe` event is recorded.
- [ ] AC7 In a scripted run with two complete events, a correction to the first event, and
      「差不多了」: zero assistant turns of kind `fact_confirmation` are produced on the natural
      path; both facts are active after turn 2; the correction supersedes the first fact (audit
      `candidate_revised` + `fact_accepted_by_default`) and clears then re-runs inference; the
      finish turn yields one `final_review` reply and the following non-objecting reply ends with
      `status == "completed"`. Explicit `:confirm` on a pre-seeded pending candidate still
      confirms it.
- [ ] AC8 Spec `conversation-first-interview.md` updated for the new provider-wording and
      confirmation rules; all tests under `tests/` pass.

## Out of Scope

- Legacy 24Q `interactive` / `graph-interactive` paths.
- Changing extraction schema, theory contract, inference ranking logic, or the ledger
  contract in `facts.py` (`verification_status` values stay; default acceptance is recorded in
  audit events and the safe summary instead).
- Reducing per-turn provider latency (route + extract + inference + compose can reach 4 calls);
  tracked as a follow-up.
- English-language UX.
