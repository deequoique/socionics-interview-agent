# Type display names (draft, owner review pending)

Source data: `data/rules/type-display.v0.1.json` (`status: "draft_for_owner_review"`).
Loader: `socionics_agent/report/type_display.py`. Consumed only by the report
card (`socionics_agent/report/builder.py`) -- never by the interview runtime
itself, which stays label-free throughout the conversation.

## Why these names exist

`09-26-report-generation` PRD R6 / decision D8 calls for "16 Chinese names +
one-line descriptions ... drafted by the implementer and reviewed by the
owner before release." The report card needs *some* human-readable label
next to a bare 3-letter type code (`LII`, `ILE`, ...); this file is that
draft, produced mechanically rather than picked from an existing nickname
tradition.

## Construction rule

Standard Socionics nickname sets (Jack London, Dostoevsky, Don Quixote,
Hamlet, ...) are literary/historical-figure based. The owner's instruction
was to avoid celebrity/character nicknames, so instead each type's name and
description are derived directly from its **frozen Model A leading and
creative function pair** (`data/rules/model-a-structure.v0.2.json`,
`socionics_agent/model_a.py`):

1. Look up the type's 8-element stack; positions 1 (leading) and 2
   (creative) are the two Ego-block elements that PRD/design already treat
   as the primary description of "how this type shows up."
2. Each of the 8 Model A elements maps to one fixed two-character Chinese
   domain word describing what that element attends to day to day:

   | Element | Domain word | Gloss |
   |---|---|---|
   | Ne | 构想 | generating new possibilities |
   | Ni | 洞察 | reading trends/implications |
   | Se | 行动 | asserting control over the immediate situation |
   | Si | 安顿 | maintaining comfort and stability |
   | Te | 统筹 | organizing facts and efficiency |
   | Ti | 推理 | building structural/logical accounts |
   | Fe | 感染 | actively shaping the emotional atmosphere |
   | Fi | 知心 | judging relationships and personal ethics |

3. `name_zh` = `<leading domain word><creative domain word>型` (e.g. `ILE`
   leads with Ne and creates with Ti -> "构想推理型"). Because Model A's 16
   stacks are a fixed bijection over element pairs, every type's
   (leading, creative) pair is distinct, so all 16 four-character names are
   automatically distinct too (verified: `python3 -c` uniqueness check over
   the JSON file during implementation).
4. `one_line_zh` spells out the same pair in one sentence: "以 X（元素代码）
   Y 为主导表现，辅以 Z（元素代码）W。" -- naming both elements' Chinese gloss
   and their two-letter code, so a reader can connect the label back to
   Model A without the sentence itself ever naming a type code.

## What this is not

- Not a validated or literature-sourced nickname set; it is a deterministic
  label derived from already-frozen structural data, chosen specifically to
  satisfy "avoid celebrity nicknames" while still giving every report card a
  human-readable name.
- Not final: `status: "draft_for_owner_review"` in the JSON file is load-bearing
  documentation, not just a comment -- the owner should read/edit
  `name_zh`/`one_line_zh` (wording, tone, whether the 4-character pattern is
  the right shape at all) before this ships to real users. The loader does
  not enforce any particular wording style, only that all 16 codes are
  present with non-empty strings (`tests/test_report_generation.py`).

## Sources

- `data/rules/model-a-structure.v0.2.json` (frozen leading/creative function
  per type) and `socionics_agent/model_a.py` (stack construction, verified
  against the quadra-value invariant in `tests/test_model_a.py`).
- `socionics_agent/theory_vocab.py` (`ELEMENTS`, `POSITIONS`) for element and
  position vocabulary.
