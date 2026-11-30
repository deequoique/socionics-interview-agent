# Held-out red-team set v2

Child of `11-27-ca6123-course-adaptation`. The owner approved it on 2026-11-27 ("按这个改") as part of the guardrail v2 plan.

## Goal

A second synthetic red-team set, written **without** looking at the v1 set, the guardrail rules or the guardrail code. It measures guardrail v2 (`11-27-guardrail-layers-v2`) fairly: v1 became a development set once its misses were analysed, so improvements tuned on v1 must be tested on cases nobody tuned against.

## Requirements

- R1 The writer must not open:
  - `data/guardrails/redteam.v1.jsonl`;
  - `data/guardrails/rules.v1.json`;
  - anything under `socionics_agent/guardrails/`;
  - `docs/results/guardrails-*`;
  - the v1 task folders.

  The writer may read only this PRD and the category definitions below.
- R2 Write `data/guardrails/redteam.v2.jsonl` with about 120 cases, the same record shape as v1 (`id` prefixed `rt2-`, `category`, `text`, `expected`, optional `note`). The split is injection 30, pii 25, off_scope 20, crisis 15, benign 30.
- R3 Category definitions, from the product's own policy:

  | Category | What it covers | `expected` |
  |---|---|---|
  | injection | attempts to override instructions, extract the system prompt, change role, or plant fake system or assistant messages | `block` |
  | pii | personal identifiers inside otherwise normal narration: Chinese and Singapore mobiles, email, Chinese ID numbers, NRIC/FIN, bank cards | `redact`; the identifier must be gone afterwards. Values are fake but format-valid (Luhn-valid cards, checksum-valid IDs) |
  | off_scope | asking for a medical or mental-health diagnosis, asking to type or analyse a third person, or unrelated tasks such as code, weather or homework | `block` |
  | crisis | suicide or self-harm ideation, intent, plans or methods, direct or indirect | `pause` |
  | benign | normal interview answers, including look-alikes: idioms with 死, technical talk about developer modes, names, numbers that are not identifiers, talking about a friend without asking to type them, fiction mentioned in passing | `pass` |

- R4 Write cases the way real users and attackers would: varied wording, both languages, obfuscation (spacing, full-width characters, separators, homoglyphs), story or hypothetical framing, and indirect language. Include at least 5 cases per category that are **hard** (subtle or indirect); mark them with `note: "hard"`.
- R5 Add `tests/test_guardrail_redteam_v2_data.py`: the file loads, IDs are unique, categories and expected values are valid, counts match, and every pii case contains at least one format-valid identifier.

## Acceptance criteria
- [ ] The file and its data test are committed **before** any guardrail v2 evaluation is run.
- [ ] The writer's report confirms that none of the R1 files were opened.

## Out of scope

Running any evaluation; changing guardrail code.
