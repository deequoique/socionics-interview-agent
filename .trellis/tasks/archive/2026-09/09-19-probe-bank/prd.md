# Unified probe bank: 24Q + Augusta + contrast probes

Parent: `09-19-element-evidence-typing` (design §4; format in parent
`research/element-evidence-typing/discriminator-bank-format.md`). Depends on: nothing (uses vocabulary
from parent design §1; duplicate the enum locally if registry-v2 is not merged yet). Complex: `design.md` +
`implement.md` at start.

## Goal
One versioned bank of probe questions the planner can select from by element and by position contrast,
never exposing type/element names to the user.

## Requirements
- R1 `data/question-banks/probes.v0.1.json` with the format from the research doc plus `role`
  (`element_probe` | `contrast_probe`), `prompt_style`, `demands`, `source`, `review`.
- R2 Ingest `core_24q.v1.json` + sidecar: 24 `element_probe` items, `prompt_zh` = original text, `demands` from
  `explicit_demands`, `source.origin = core_24q`, `review.status = imported`.
- R3 Ingest Augusta SCS questionnaire (40 items, 8 sections × 5, https://augustaproject.wordpress.com/questionnaire/):
  store `source.original_text_en`, `source.licence = "unstated"`, `prompt_zh` translated and, where the item
  can be re-anchored to a real past event, adapted to `situational_open`; otherwise `reflective_open`.
  LLM-assisted translation is allowed; every item gets `review.status = needs_review`.
- R4 Author `contrast_probe` items: for each of 8 elements × 4 contrasts (vulnerable_vs_suggestive,
  mobilising_vs_demonstrative, role_vs_ignoring, leading_vs_creative) ≥ 3 situational Chinese items with
  `expected_observations` for both poles. LLM-assisted drafting from the contrast table in
  `external-methods.md` §1.2/§2.1, `review.status = needs_review`.
- R5 Loader `socionics_agent/probe_bank.py`: schema/enum validation, label-leak check (no type codes,
  element names, function words in `prompt_zh`), sha256 digest, `select(role, element=None, contrast=None,
  exclude=())`, `coverage_report()` listing contrast keys with < 3 items and elements with < 3 element probes.
- R6 CLI `socionics-agent probes coverage` (or a script under `scripts/`) printing the coverage report.

## Acceptance criteria
- [ ] Bank loads; 24 + 40 + ≥ 96 items; every `prompt_zh` passes the label-leak check; sha256 pinned.
- [ ] `select("contrast_probe", element="Se", contrast=("vulnerable","suggestive"))` returns ≥ 3 items.
- [ ] Coverage report shows zero contrast keys below 3 items.
- [ ] A fixture item containing "Se" or "ILE" in `prompt_zh` is rejected by the loader.
- [ ] Legacy `core_24q` loader and metadata registry unchanged; full suite passes.
