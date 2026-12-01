# Demo personas

Three synthetic personas for the demo notebook (`notebooks/CA6123_demo.ipynb`, driven by `socionics_agent/demo.py`). Everything is written in English and nothing comes from a real participant. Only the user side is stored here: the models answer live.

| File | Persona | Shows |
|---|---|---|
| `persona-1-hiker.json` | video demo A: second-year data science student who organises hikes | an improvising, action-first leaning; a tap answer; a PII line (`13800138000`, `test@example.com`); a review removal and a typed correction |
| `persona-2-product.json` | video demo B: product worker testing the guardrails | an injection line, an off-topic line and a crisis line; `:continue` after the crisis pause |
| `persona-3-nurse.json` | a nurse who plans carefully and watches the team's mood | a contrasting leaning |

Each file holds `background` (questionnaire-style answers), `interview` (the user turns in order; `answer_kind: "choice"` means a tap on an offered option) and `review` (a typed correction and/or the number of an item to remove). Persona 2 also has `guardrail_lines`.
