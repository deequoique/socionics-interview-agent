# Clarification limit: count consecutive clarifications, never a canned dead end

Child of `11-27-ca6123-course-adaptation`. Owner go-ahead 2026-11-30 (「Fix both」), after reviewing a web interview whose replies read as robotic.

## Problem

`interview/natural_flow._conversation_reply` (~lines 231–244) has a clarification budget:
- When `route.kind == "clarification"` and `progress.clarification_key` equals the current key, it skips the model and returns the fixed notice 「这部分可以先放下，不需要反复解释。你可以直接补充想说的内容，或换个话题。」.
- The key is `draft.scope_id + ":" + requested_field`, or the constant `"unbound_conversation"` when there is no draft.

The key is only cleared by a topic change (natural_flow ~line 222) or by `orchestrator.py` ~line 648. So before any event is drafted, one early clarification arms the budget for the rest of that phase. Any later message the router classifies as a clarification then gets the canned line, even many turns later and even when it is a fresh question.

Observed 2026-11-30 (owner screenshot):
1. 「？啥叫事后意外的决定」 is a clarification, answered by the model.
2. Two 「没有」 turns follow.
3. 「有啊，挺多的，你问哪方面」 is classified as a clarification and gets the canned line.
4. 「啥意思」 gets the canned line again.

## Requirements

- R1 **Count consecutive clarifications**, not one sticky key.
  - Replace the key mechanism with a consecutive count of clarification turns about the same open question: the latest assistant question the user is reacting to. Store it in `progress`, e.g. `clarification_streak: int` plus the anchoring assistant `turn_id`.
  - Any user turn routed to a kind other than `clarification` resets the streak to 0, as does any new assistant question that is not itself a clarification answer.
  - Old checkpoints carrying `clarification_key` must still load. Read and ignore it, or migrate it, with no crash.
- R2 **Escalate, don't stonewall.**
  - Streaks 1 and 2 get a normal model reply, as today.
  - From streak 3, the model is still called, with an added instruction: the person still doesn't follow, so restate the question in the simplest words, give one short concrete example, and say they can skip it or tell their own example instead.
  - The output goes through the same validation as other replies.
  - The fixed notice is used only as the fallback if the model call fails or its output is invalid.
  - Put the instruction text in the conversation provider next to the other respond instructions, not in the web layer.
- R3 Keep the rest unchanged:
  - the router;
  - the clarification semantics;
  - support and topic-change handling;
  - the fact gate and its follow-up budgets, a separate mechanism (`follow_up_counts`).
- R4 Trace: add `observe("response", "clarification_streak:<n>")` on clarification turns. Keep the `clarification_budget_exhausted` observation only for the fallback case.

## Acceptance criteria

- [ ] Unit tests with fake policies cover:
  - the screenshot sequence: clarify → other → other → clarify → clarify, where no turn gets the canned line;
  - three consecutive clarifications on the same question, where the third request carries the escalation instruction;
  - the fallback when the escalated call raises;
  - a reset after a non-clarification turn;
  - an old checkpoint with `clarification_key` loading.
- [ ] Existing tests pass, with any pinned canned-line expectations updated deliberately and listed.
- [ ] The spec `conversation-first-interview.md` describes the new rule.

## Outcome (2026-11-30)

- **Streak rule**: `progress.clarification_streak` plus `clarification_turn_id`. A clarification continues the streak only if the previous user turn was the recorded clarification, so any other turn restarts it.
  - Streaks 1 and 2 get a normal model reply.
  - From streak 3 the model gets the escalation instruction: the simplest restatement, one example, and an offer to skip.
  - The canned notice is only the fallback when that call fails.
  - Old `clarification_key` checkpoints load (the field is ignored).
- **Follow-up**: `respond` had no second chance on our own validation (most likely a missing trailing question mark). One live replay had 2 of 4 clarification turns fall back to the technical reply.
  - `respond` now makes one repair call that names the violated rule, traced `repair:<kind>`. A second failure is traced `invalid:<msg>` and falls back as before.
- **Live CLI replays of the owner's screenshot conversation** (×2 after both fixes):
  - no canned line, no technical fallback;
  - the third consecutive clarification produced the escalated restatement with an example;
  - two narrative turns extracted cleanly.
- **Pinned expectations changed**: `test_repeated_clarification_has_one_expression_attempt_per_issue` now counts 4 calls instead of 2. `test_responses_sdk_receives_structured_contract_and_store_false` now uses fixture text ending with "?".
- **Suite**: 1703 passed.
