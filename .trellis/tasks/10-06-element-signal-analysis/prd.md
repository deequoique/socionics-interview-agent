# Element-signal validity, specificity and aggregation

Child of `10-06-element-signal-probe`. Read the parent `prd.md` first. Depends on
`10-06-element-signal-labeler`: planning beyond this draft (design.md, implement.md) starts only after the
owner has reviewed the labeler's full reliability report and decided to continue (parent S3). If the
labeler is judged not reliable, this task is re-scoped or closed per the parent decision table.

## Goal

Using the labeler's cached runs and type-derived hidden labels, establish whether the per-answer element
signal is valid (related to the consensus type), element-specific (tied to the element the question asks
about rather than to overall writing style) and strong enough after aggregation to support stable person-
level decisions; compare it with a deterministic embedding control; map the outcome to one row of the
parent's decision table.

## Requirements (draft)

- R1 Hidden labels per answer from `reference_label` via `model_a.position_of` (v0.2): strong, valued,
  high-in-block, dimension, ring. Computed only inside this child's analysis code.
- R2 Validity per bit: AUC for binary attributes, Spearman for dimension; single run versus mean of k runs;
  null = person-level permutation (types shuffled across respondents, answers kept together, 1,000 times).
- R3 Bias check: label output base rates versus the true 50% split per attribute.
- R4 Element specificity, per Jungian/quadra bit: (a) the vote share on elements theoretically tied to the bit
  versus (b) the same vote share on elements whose attribute is independent of the bit (for logic/ethics
  strength: T/F questions versus N/S questions); 95% person-resampled bootstrap CI of AUC(a) - AUC(b).
- R5 Structural check without labels: the observed correlation matrix of per-person vote shares across elements
  versus the matrix Model A predicts (for example Ti strength vs Fe strength -1, Ti strength vs Ne strength 0),
  to detect halo or acquiescence.
- R6 Aggregation: per-person bit scores from the relevant answers with the element's sign; split-half
  consistency (random halves, repeated, Spearman-Brown to full length) as a single-session estimate of
  retest agreement; person-level bit accuracy against the consensus type; 16-type composition through
  Model A compared with B0 (8/20 on the frozen set, reported as context only) and the old observation route
  (hit@1 0.129).
- R7 Deterministic control: answer-text embeddings plus logistic regression, person-grouped
  cross-validation, same labels and the same permutation null.
- R8 Final decision report naming the decision-table row with the numbers behind each threshold.

## Acceptance criteria (draft)

- [ ] AC1 Synthetic tests with planted signal recover it, and with shuffled labels fall inside the null.
- [ ] AC2 Permutation and bootstrap resample persons, never single answers (tested).
- [ ] AC3 Report carries no respondent text and records the labeler contract and rubric digest it read.
- [ ] AC4 Final report maps to exactly one decision-table row.

## Deferred decisions (non-blocking for the labeler child)

- Embedding backend for R7: a local Chinese embedding model (new heavy dependency, fully offline) or an
  embeddings endpoint behind the existing OpenAI-compatible base URL (no new dependency, depends on what the
  endpoint offers).
- Primary dimension measure: `dimension_raw` or `dimension_strict`, informed by the labeler's reliability
  report.

## Out of scope

Fine-tuning or distillation; product changes; the frozen 20.
