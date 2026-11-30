# Element observation ledger, aggregation and sufficiency gate

Parent: `09-19-element-evidence-typing` (design §3). Depends on: `09-19-model-a-registry-v2` (strong/weak
lookup in the gate). Complex: needs `design.md` + `implement.md` (to be derived from parent design §3 at start).

## Goal
Every accepted event contributes element-level observations to a separate ledger; a deterministic gate
says when evidence is sufficient and which elements still need probing.

## Requirements
- R1 `ElementObservation` dataclass and `element_observations` state field with private-store persistence
  and restore validation (span must be a substring of one of the fact's source turns; `confirmation_id` must
  exist). Withdrawn/superseded facts mark their observations withdrawn (kept, excluded).
- R2 Extraction schema and prompt: optional `element_observations[]` per candidate (element, attitude,
  dimension_marker, evidence_span, confidence) and `life_domain`; instruction includes a Chinese marker
  catalogue (≥2 examples per attitude and per dimension marker, from `external-methods.md` §1) and "write all
  fields in the user's language". Deterministic extractor: observations only from fixtures.
- R3 Observations from a fact are appended in the same transaction as acceptance; a correction that
  supersedes a fact re-extracts observations for the revision (or copies with the new confirmation id when the
  corrected field is not cited by the span).
- R4 `ElementProfile` aggregation and `profile_digest`.
- R5 `sufficiency.gate(profile, params, last_judgement) -> GateResult` with the four clauses from parent
  design §3 and defaults (5 events, 3 domains).
- R6 `safe_summary()` gains `element_profile` counts (no spans) and `gate`.
- R7 No user-visible behaviour change in this child: the interview keeps today's flow; the ledger fills
  silently. (Planner integration is the judge child.)

## Acceptance criteria
- [ ] Provider fixture returning two observations for one event → both stored, keyed to the accepted
      `confirmation_id`; checkpoint reload validates spans; a tampered span fails restore.
- [ ] Withdrawing the fact (denial with `target_index`) excludes its observations from `ElementProfile`.
- [ ] Gate stays closed with 4 events; opens at the 5th event when domains ≥ 3 and all elements covered;
      `missing` names the uncovered elements otherwise; `top2_contrast_covered` clause is evaluated only when
      a judgement is supplied.
- [ ] Extraction fixture with English field text is flagged by a new validator warning `non_user_language`
      (observed, not rejected) — covers the smoke defect found in the paused task.
- [ ] Full suite passes.
