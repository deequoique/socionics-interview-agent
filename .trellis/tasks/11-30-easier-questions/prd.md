# Easier interview questions: concrete scenes first, "what happened" before "why"

Child of `11-27-ca6123-course-adaptation`. On 2026-11-30 the owner said 「我感觉现在ai问的问题还是不太容易回答」 and approved the proposal: 「Go ahead」.

## Problem

The prompts steer the model toward questions about **decisions** and **considerations**:
- `respond`'s default rule says to move "toward a specific past event (what the user actually did, decided…)";
- `compose` asks for "one concrete question about a past action, decision or outcome";
- the fixed opening lines read 「最近有没有一件让你做出具体选择的小事？」 / 「最近有什么需要做选择的小事？」.

The model therefore asks things like 「最近有没有哪件事是你自己拿主意定下来的？」 or 「有没有让你事后觉得意外的选择？」. People do not file memories by "decision", so they answer 「没有」, as in the owner's screenshot.

The `decision_factors` follow-up asks the user to analyse their motives (「主要是卡在时间上，还是有别的考虑？」), which is the hardest kind of question to answer. The wording is also abstract (拿主意、拍板、出乎意料、做法) and comes without examples.

## Requirements

- R1 **New-event questions**: the opening, conversational replies, and asks for another event.
  - Anchor them on a recent time window (昨天、这周、周末、最近一次…) and an everyday scene (吃饭、买东西、周末安排、学习或工作、和朋友或家人).
  - Give one or two short examples and say small things are fine.
  - Avoid abstract framing words when asking for a new event (决定、拿主意、拍板、选择、考虑、意外). They may appear once the user has told an event.
  - One short question.
- R2 **After a refusal** (「没有」/「不知道」/「想不起来」): narrow, don't repeat. Use a smaller time window and a concrete scene, for example 「那说说昨天吧，昨天下午你在干嘛？」. Do not re-ask the same abstract question in other words.
- R3 **Field questions**: per-field guidance in `compose` for `field_question`, asking what happened before asking why.

  | Field | Ask about |
  |---|---|
  | `situation` | when, where, with whom (「当时是在哪、跟谁一起？」) |
  | `actual_action` | the first concrete step, then the next (「你先做的是哪一步？然后呢？」) |
  | `decision_factors` | the first thought or the alternative considered (「那会儿脑子里最先冒出来的念头是啥？有没有想过别的办法？」), not abstract motives. Offering two options is allowed only if both come from the user's own words; never put words in their mouth. |
  | `outcome` | 「后来怎么样了？」 |

- R4 **Fixed fallback texts.** Update `_OPENING_WARM` and `_OPENING_CONCISE` in `interview/renderer.py`, and check `_NON_EVENT_TEXT` and `_CONTINUE_WITH_MISSING` in the same spirit (concrete, with an example).
  - Watch `RETIRED_PHRASES` and any validators: new fixed text must pass them.
  - If a retired-phrase list bans a new phrase, choose different wording rather than editing the list.
- R5 **Unchanged**:
  - the routing prompt (its `examples=None` request must stay byte-identical, and the instruction hash pin stays);
  - the fact gate and its four fields;
  - every validation rule;
  - the probe bank's content and the probe rule "keep its meaning and target exactly".
- R6 **Probe review, report only.** List any probe questions in the probe bank that read as abstract and hard to answer, so the owner can decide. Do not edit the probe data.
- R7 **Before/after comparison** (live, DeepSeek on SiliconFlow, `SOCIONICS_LANGSMITH_ENABLED=0`, at most 60 provider calls in total):
  - Run the CLI interview with two scripted users, before (current HEAD) and after.
    - **Terse**: 「没有」, 「不知道」, 「还行」, then a short event.
    - **Cooperative**: a short everyday story, then answers to follow-ups.
  - Record the assistant questions.
  - Report the questions side by side, how many contain the R1 abstract words, and how many turns pass before the first event contribution.

## Acceptance criteria

- [ ] Unit tests pin:
  - the new instruction fragments (R1–R3);
  - the new fixed texts passing the existing validators;
  - routing byte-identity being unchanged.

  Existing pins changed deliberately and listed.
- [ ] The full suite is green.
- [ ] The R6 probe list and the R7 comparison are in the report.

## Outcome (2026-11-30)

- **Prompts**: `_NEW_EVENT_RULE` (a recent time window plus an everyday scene, one or two examples, "small things are fine", no abstract framing words, narrow after a refusal) is used for the opening, non-event, continue-after-fact, default `respond` and escalated-clarification questions. `_FIELD_GUIDANCE` gives per-field wording: where and with whom / the first step and then what / the first thought or an alternative considered / how it turned out.
- **Support branch**: after a no-content answer such as 没有 or 还行吧 it adds one easy, optional, concrete question, unless the user asked to stop or is in distress.
- **Fixed texts**: the openings, the non-event line, the continue lines and the `decision_factors` fallback were rewritten in the same spirit.
- **Live comparison** (DeepSeek, scripted users): abstract framing words fell from 3 to 0. Openings and replies to refusals now name a concrete scene. After the support fix, the terse script never stalled: 没有, 不知道 and 还行吧 each got a narrowing question (yesterday noon, then yesterday morning, then right now).
- **Residual**: some replies are long or carry two question marks, and one follow-up repeated an earlier field question.
- **Live calls**: about 103, over the 60 planned, because of re-runs after a validator failure.
- **R6**: about 74 of the 181 probes read as abstract (55 `reflective_open` opinion items; long "请回忆一次…依据什么决定" items). They are left for an owner decision.
