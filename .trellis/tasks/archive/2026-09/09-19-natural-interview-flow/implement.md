# Implementation plan: natural interview flow

Order matters: steps 1–3 are independent bug/UX fixes and land first; steps 4–7 change the
acceptance model and wording; step 8 closes with spec and tests.

## Checklist

1. **Theory request format** — `socionics_agent/interview/theory.py:254`: wrap
   `THEORY_OUTPUT_JSON_SCHEMA` in `{"type": "json_schema", "name": ..., "strict": False, "schema": ...}`.
   Test: fake `responses.create` that raises unless `text["format"]["type"] == "json_schema"`;
   assert `inference_status == "ready"` after acceptance. (AC1)
2. **Error-code hygiene** — `natural_flow._conversation_reply`: remove the `error_code`
   parameter path for the no-target assent/denial branch; `cli._interview`: print `[状态]` only
   when `result.response.kind == "error"`. Test both. (AC3)
3. **Inference failure is silent to the user** — extract `_run_inference` from
   `orchestrator.verify`; on failure commit `failed` state and continue with a normal reply.
   Keep `_error_result` for persistence/API errors only. Test with a raising theory adapter
   (AC2), and that the next acceptance retries.
4. **ExpressionIntent + composer plumbing** — `models.py` dataclass; `renderer.py` takes
   `composer`, each method builds an intent, validates, falls back. Rewrite fallback wording
   (no disclaimers, no confirmation solicitation). `orchestrator.__init__` passes
   `conversation_policy` as the composer when it has `compose`. `DeterministicConversationPolicy.compose`
   returns `None`. Add `_validate_expression` and the retired-phrase list in
   `conversation_provider.py`. Tests: fallback used on exception/invalid output with `observe`;
   provider output validated; question kinds end with `？`. (AC4–AC6)
5. **Present-and-continue acceptance** — `orchestrator._accept_candidate`; call it from
   `submit_narrative` and `draft_flow.finish_draft_turn`; then `_run_inference`; compose
   `continue_after_fact` with `missing_fact`. Natural assent/denial without target → conversation.
   `safe_summary` gains `acceptance_counts`. Tests: complete narrative → fact active, no
   `awaiting_confirmation`, reply is a question; explicit `:confirm` path still works on a
   pre-seeded pending candidate. (AC7)
6. **Correction / withdrawal of accepted facts** — route schema `target_index`; `recent_facts`
   in route context; generalise `_revise_candidate` to accepted facts and auto-accept the
   revision; `denial` with target → withdraw + `withdrawal_question`. Tests: correcting the
   2nd-most-recent fact supersedes the right one, inference cleared and re-run; withdrawal
   removes the fact and asks a question. (AC7, AC8)
7. **Final review and completion** — `RouteKind` `finish`, `:finish` command, deterministic
   regex, `awaiting_final_review` status, `final_review`/`closing` intents,
   `_response_for_state` resume handling. Tests: finish with facts → review then completed;
   correction inside review re-presents; finish without facts → completed. (AC7)
8. **Spec + regression sweep** — update
   `.trellis/spec/backend/conversation-first-interview.md` (acceptance by default, provider
   wording under referent + validation + fallback, finish/review, error-code rule); update
   template-coupled tests; run full suite. (AC8)

## Validation commands

```bash
python3 -m pytest tests -q
```

```bash
python3 -m pytest tests/test_conversation_first_interview.py tests/test_conversation_provider.py tests/test_mixed_interview.py tests/test_fact_interview.py tests/test_interview_review_regressions.py tests/test_conversation_resilience_runtime.py tests/test_conversation_resilience_acceptance.py -q
```

Manual smoke (needs `.env`): `python3 -m socionics_agent.cli interview --adapter openai --run-id smoke-$(date +%s)`;
tell one complete event, one partial event, one correction of an earlier event, then 「差不多了」.
Expect: no `[状态]` lines, no retired phrases, every reply ends with a question until the closing.

## Risky files and rollback points

- `orchestrator.py` (verify/submit_narrative restructuring) — commit after step 3 and again
  after step 5 so the assent-gated path can be restored independently of wording changes.
- `conversation_provider.py` route schema change — `strict: True` schema means the new
  `target_index` key must be in `required`; forgetting it breaks every route call.
- `models.py` `INTERVIEW_STATUSES` — additive only.

## Before `task.py start`

- [ ] User approved the final planning summary in a message after it was presented.
- [ ] `implement.jsonl` / `check.jsonl` hold real spec entries (done in planning).

## Pause state (2026-09-19)

Paused by the owner after steps 1–8 plus five smoke-test fixes landed (462 tests passing). A `trellis-check`
pass was running at pause time; keep its comment/test-only fixes. Not committed yet — the working tree also
holds unrelated leftovers from task `09-10`; commit scope still needs the owner's decision.

Open defects found by the second live smoke (`scratchpad/smoke2.out`), to fix on resume:
1. **Resolved** (`cb16b3d`). Extractor writes fact fields in English ("Last year, the user's roommate developed
   a 39°C fever…"), so the `final_review` recap validator (`_fact_is_reflected`) can never match composed
   Chinese text → local fallback with mixed English/Chinese lines. Fixed by the extractor instruction change and
   `_fact_is_reflected` hardening landed in `cb16b3d` (judge pipeline hardening from live smoke runs).
2. **Resolved** (`f88458d`). Inference intermittently failed with `fact_gate_rejected`/`theory_output_invalid` on
   early turns. Superseded by the deferred judge/convergence/planner redesign (`f88458d`): there is no more
   synchronous per-acceptance theory call to fail this way.
3. **Fixed by `09-20-pipeline-bug-sweep` B1.** In `awaiting_final_review`, the conversational reply is forced to
   end with a question before the appended review question, producing two questions. `natural_flow._continue_review`
   now passes `statement_only=True` to `conversation_policy.respond(...)`, which relaxes the question-mark
   requirement for that one reply so the appended review question stays the turn's single question. Test:
   `tests.test_pipeline_bug_sweep.FinalReviewStatementOnlyTests`.

trellis-check (2026-09-19) informational items:
(a) **Resolved by `09-20-pipeline-bug-sweep` B2.** `extractor._bounded_retry_count` no longer clamps every
    validated value above 1 down to 1; the full documented 0–5 range is honoured, with
    `observe("provider", "retries_gt_1")` logged above 1.
(b) **Resolved by `09-20-pipeline-bug-sweep` B3.** An out-of-range `target_index` on a denial now refuses
    (asks for clarification) instead of falling back to `recent_candidate_id`/the newest active fact.
(c) A turn that yields a complete other-scope candidate plus an open draft still defers inference by one turn —
    obsolete: there is no synchronous per-turn inference left to defer (deferred judge/convergence/planner,
    `f88458d`); not applicable and not tracked further.
(d) `conversation_provider.draft_follow_up` remains a tested-but-unused legacy shim; still not fixed, out of
    this sweep's scope.
Check pass fixed unused imports in `orchestrator.py`, `models.py`, `extractor.py`.

## Resumed and closed (09-20-pipeline-bug-sweep)

Item 12 from the original checklist ("inference deferral") is obsolete: the deferred judge/convergence/planner
redesign (`f88458d`) already removed all synchronous per-acceptance theory inference from the turn path, so
there is nothing left to defer. With defects 1–3 and check items (a)/(b) resolved as above, and (c)/(d) noted as
obsolete/out-of-scope, this task is closed and archived by `09-20-pipeline-bug-sweep` B6.
