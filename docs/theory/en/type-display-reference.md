# Type display names (draft, owner review pending)

Source data: `data/rules/type-display.v0.1.json` (`status: "draft_for_owner_review"`).
Loader: `socionics_agent/report/type_display.py`. Consumed only by the report
card (`socionics_agent/report/builder.py`) -- never by the interview runtime
itself, which stays label-free throughout the conversation.

## Why these names exist

The report card needs a human-readable label next to a bare three-letter type
code (`LII`, `ILE`, ...). The data file carries a Chinese name and one-line
description (`name_zh`, `one_line_zh`) and an English pair (`name_en`,
`one_line_en`); the loader returns the pair for the current language.

## Construction rule

The Chinese names are derived mechanically from each type's **frozen Model A
leading and creative function pair** (`data/rules/model-a-structure.v0.2.json`,
`socionics_agent/model_a.py`): positions 1 (leading) and 2 (creative) are the
two Ego-block elements that describe how a type shows up, and each element maps
to one fixed two-character domain word.

| Element | Domain word meaning | English domain word |
|---|---|---|
| Ne | generating new possibilities | Envisioning |
| Ni | reading trends and implications | Foreseeing |
| Se | asserting control over the immediate situation | Driving |
| Si | maintaining comfort and stability | Comforting |
| Te | organizing facts and efficiency | Organizing |
| Ti | building structural and logical accounts | Reasoning |
| Fe | actively shaping the emotional atmosphere | Inspiring |
| Fi | judging relationships and personal ethics | Empathizing |

The English names follow the same rule: each element has one fixed English
domain word (table above), and a type's name joins its leading and creative
words, e.g. ILE (Ne leading, Ti creative) is the "Envisioning–Reasoning type".
No existing nickname set is used in either language. Each English one-line
description spells out the same leading and creative pair as the Chinese one,
naming both elements and their two-letter codes, so a reader can connect the
label back to Model A without the sentence ever naming a type code.

## What this is not

- Not a validated or literature-sourced nickname set; the labels are
  deterministic and derived from already-frozen structural data, in both
  languages.
- Not final: `status: "draft_for_owner_review"` in the JSON file is
  load-bearing documentation, not just a comment. The loader enforces only that
  all 16 codes are present with non-empty strings.

## Sources

- `data/rules/model-a-structure.v0.2.json` (frozen leading and creative
  function per type) and `socionics_agent/model_a.py` (stack construction).
- `socionics_agent/theory_vocab.py` (`ELEMENTS`, `POSITIONS`) for element and
  position vocabulary.
