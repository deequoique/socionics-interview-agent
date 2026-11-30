# Design: element-evidence pipeline (parent)

Child designs live in each child; this file fixes the shared contracts.

## 1. Shared vocabulary (frozen in `socionics_agent/theory_vocab.py`, new)

- `ELEMENTS` = Ti Te Fi Fe Ni Ne Si Se (reuse `information_theory.ELEMENTS`).
- `POSITIONS` = leading, creative, role, vulnerable, suggestive, mobilising, ignoring, demonstrative (1–8).
- `ATTITUDES` = acted_with, sought_from_others, avoided, silent_competent, unclear.
- `DIMENSION_MARKERS` = precedent_only, cites_norms, situational_adaptation, temporal_framing, unknown.
- `STRONG_POSITIONS` = {leading, creative, ignoring, demonstrative}; weak = the other four.
- `LIFE_DOMAINS` = work, relationships, health_body, money_things, plans_time, other.

## 2. Registry v0.2 (`data/rules/model-a-structure.v0.2.json`)

Adds `type_function_mapping.stacks: {TYPE: [e1..e8]}` for all 16 types (standard Model A order
1 leading … 8 demonstrative), `status: frozen_for_runtime`, `sources: [...]`. v0.1 stays for legacy.
Loader `socionics_agent/model_a.py`: `stack(type) -> tuple[str,8]`, `position_of(type, element) -> str`,
`contrast(type_a, type_b) -> tuple[(element, pos_a, pos_b), ...]` sorted by position distance, `digest`.

## 3. Element observation ledger

`ElementObservation` (frozen dataclass, `socionics_agent/interview/observations.py`):
`observation_id`, `confirmation_id`, `element`, `attitude`, `dimension_marker`, `evidence_span` (verbatim
user text, must appear in a source turn of the fact), `confidence` (0–1), `source_kind`
(`event_fact` | `reflective_probe`), `probe_item_id` (nullable), `extraction_version`.
Storage: `InterviewState.element_observations: tuple[ElementObservation, ...]`, persisted by the private
store with restore validation (span ∈ source turn text; `confirmation_id` known). Withdrawal/supersession of a
fact marks its observations `withdrawn` (kept for audit, excluded from aggregation).

Extraction: `FACT_EXTRACTION_JSON_SCHEMA` gains optional `element_observations[]` per candidate and
`life_domain`; the extractor instruction gains the marker catalogue (Chinese examples for each attitude and
dimension marker) and the rule "write every field in the user's language, close to their wording".
Deterministic extractor returns none unless a fixture supplies them.

Aggregation (`ElementProfile`, pure function): per element → counts by attitude, by dimension marker,
distinct events, distinct domains, mean confidence, span list. `profile_digest` for cache keys.

Coverage gate (`sufficiency.py`, pure function, parameters in one dataclass with defaults):
`min_events=5`, `min_domains=3`, `elements_covered`: every element has ≥1 observation with attitude ≠
unclear OR `probe_count[element] ≥ 2`; `top2_contrast_covered`: if a previous judgement exists, take the
top-2's `model_a.contrast(top1, top2)` ordering (sharpest discriminator first) and check EITHER (a) one of
its first three elements already has a live observation with attitude ≠ unclear or dimension marker ≠
unknown, OR (b) a contrast probe was asked for the single top contrast entry (`asked_contrast_keys`). A
strong/weak position split is no longer required: for mirror, quasi-identical and extinguishment relations
the strong/weak sets are identical, which made the old clause unsatisfiable and stalled the gate forever.
Returns `GateResult(open: bool, missing: tuple[reason,...], next_probe_targets: tuple[element,...])`,
`missing`/`next_probe_targets` naming the top-ranked uncovered contrast element as `top2_contrast:<element>`.

## 4. Probe bank

`data/question-banks/probes.v0.1.json` (format in `research/.../discriminator-bank-format.md`, extended):
each item has `role` ∈ {`element_probe`, `contrast_probe`}, `element`, nullable `contrast`, `prompt_zh`,
`prompt_style` (`situational_open` | `reflective_open`), `expected_observations`, `demands` (EX/NR/ST/TM from
24Q sidecar where available), `source` (24Q id / Augusta section-letter / authored), `review`.
24Q items enter as `element_probe` with their sidecar metadata; Augusta items enter translated and adapted
(reflective → situational where possible; otherwise `reflective_open`). Contrast probes are authored
LLM-assisted from the contrast table (8 elements × 4 contrasts: vulnerable_vs_suggestive,
mobilising_vs_demonstrative, role_vs_ignoring, leading_vs_creative) and human-reviewed.
Loader `probe_bank.py`: schema + enum + label-leak validation + sha256; `select(role, element, contrast,
exclude_ids)`; coverage report CLI listing contrast keys with < 3 items.

## 5. Judge contract v2 and execution

Request: `element_profile` (compact), fact summaries (situation/action/outcome, ≤ 40 chars each), frozen
stacks digest + position properties, `previous_judgement` (nullable). Static theory tables first (prefix
cache). Response schema (strict): `top3: [{type, score}]`, `pairwise: [{a, b, distinguishing_element,
contrast: {pos_a, pos_b}, evidence_observation_ids}]`, `confidence: 0–1`, `undecided_between: [types]|null`,
`cited_observation_ids: [..]`, `notes_zh: str` (never shown raw). Validation: types ∈ 16, observation ids ∈
active ledger, ≥1 citation, contrast consistent with the frozen stacks.

Execution: `JudgeRunner` with a single-worker `ThreadPoolExecutor`; `submit(state_digest)` when the gate
opens or a contrast probe answer is accepted; `poll()` at the start of the next turn stores
`Judgement` into `InterviewState.judgements` (append-only) and audits `judgement_recorded`. Failure →
`judgement_failed` audit, silent to the user, retried at next trigger. On resume with a pending trigger and
no result, re-submit. The synchronous `_run_inference` path is removed from the interview flow;
`InferenceState`/theory adapter v1 stay for legacy callers.

Convergence (`convergence.py`, pure): `concluded` when the last two judgements share the leader, margin
(top1 − top2) ≥ 0.15, and either no contrast probe exists for the top-2 or the last probe answer changed the
margin by < 0.03; `undecided` when events ≥ `max_events=12` or the leader changed > 3 times; else
`continue` with `next_probe = contrast(top1, top2)` first element whose contrast is uncovered.

Planner priority per turn: open draft field → (gate closed) element probe for `next_probe_targets` →
(gate open, judgement present, not concluded) contrast probe for top-2 → generic forward question.
The probe's `prompt_zh` reaches `compose` as `ExpressionIntent(kind="probe", notice=prompt_zh,
requested_field=None)`; validation forbids type/element names as today.

Final report (`:finish` review after closing): concluded type or `undecided_between`, per-element summary
(attitude and dimension counts), uncovered contrasts, all judgements; never shown before the user ends.

## 6. Data flow per turn

```
user text → route → extract(fact + observations + domain) → accept fact → append observations
        → gate(profile) → [open or probe answered] JudgeRunner.submit (async)
        → planner(gate, last judgement, convergence) → compose(intent) → commit
next turn start: JudgeRunner.poll → store judgement → planner sees it
```

## 7. Compatibility and rollback

Additive state fields with defaults; old checkpoints load with empty ledgers. Legacy 24Q untouched.
Rollback per child = revert that child's commit; the parent integration commit is last.
