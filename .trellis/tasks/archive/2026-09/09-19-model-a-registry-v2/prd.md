# Model A registry v0.2: freeze 16 function stacks

Parent: `09-19-element-evidence-typing` (design §1–§2). Depends on: nothing. Lightweight (PRD-only).

## Goal
Make the standard Model A function stacks a versioned runtime dependency so element observations can be
related to positions and types.

## Requirements
- R1 `data/rules/model-a-structure.v0.2.json`: copy v0.1 `position_dimensions`; add
  `type_function_mapping = {"status": "frozen_for_runtime", "sources": [...], "stacks": {TYPE: [8 elements]}}`
  for all 16 types in position order 1–8 (standard Model A, e.g. ILE = Ne Ti Se Fi Si Fe Ni Te). Keep
  `interpretation_rules`; replace the "not included" constraint with a versioning note. v0.1 file untouched.
- R2 `socionics_agent/model_a.py`: `load_registry(version="0.2")`, `stack(type)`, `position_of(type, element)`,
  `contrast(a, b) -> tuple[(element, pos_a, pos_b), ...]` sorted by |dimension distance| then by
  valued/unvalued flip, `STRONG_POSITIONS`/`WEAK_POSITIONS`, `digest`. Validation: each stack is a permutation
  of the 8 elements; each type's stack is unique; leading/creative pair matches the type code semantics
  (e.g. `xLE` has Te or Ti in position 1 or 2 — encode as: the two Ego elements match the letters).
- R3 `socionics_agent/theory_vocab.py` with the shared enums from parent design §1.
- R4 Legacy paths keep loading v0.1 (grep `model-a-structure.v0.1` and leave them).

## Acceptance criteria
- [ ] Loader rejects a fixture with a duplicated element in a stack and a fixture with 15 types.
- [ ] `contrast("LII","ILI")` includes `("Se","vulnerable","suggestive")` and `("Fe","suggestive","vulnerable")`
      before any 2D/3D contrast; `contrast("LII","LSI")` includes the Ne/Se and Fe/Fi pairs with quadra flip.
- [ ] `position_of("ESI","Fi") == "leading"`, `position_of("ESI","Ne") == "vulnerable"`.
- [ ] Existing suites pass; theory request in `interview/theory.py` is unchanged in this child.
