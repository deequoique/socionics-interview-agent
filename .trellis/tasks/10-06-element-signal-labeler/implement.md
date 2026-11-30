# Implementation plan: per-answer element-signal labeler and repeatability

Implementation is delegated to Sonnet sub-agents in sequential, reviewable chunks; the main session reviews
each diff and reruns the tests before the next chunk. No live provider call happens inside any chunk.

## Ordered checklist

1. Rubric v0.1 (main session drafts the content; no owner review before the pilot, PRD R3)
   - `data/rules/element-signal-rubric.v0.1.json`: instructions (base + alt wording), strength/value scale
     meanings, per-element Chinese anchors at 1/3/5, dimension rule.
2. `socionics_agent/calibration/reliability.py` + `tests/test_reliability.py`
   - Krippendorff alpha (nominal/ordinal/interval, missing allowed), ICC(2,1)/ICC(2,k), Spearman-Brown,
     all-agree and k-1-agree rates.
   - Reference tests: Shrout & Fleiss (1979) ICC(2,1) .2898, ICC(2,4) .6201 (verified 2026-10-06);
     Krippendorff (2011) worked example after confirming the reference values.
3. `socionics_agent/calibration/signal_rubric.py` + `signal_labeling.py` + tests
   - Rubric loader/validator/digest and variant rendering (`base`, `alt_wording`, `reordered`).
   - Contract `24q-element-signal-labeling.v1`: schema, request builder, validation (ranges, verbatim spans
     to `missing`), dimension raw/strict derivation, provider labeler, deterministic labeler, answer
     paraphraser (provider + deterministic).
   - Tests: request contents (AC1), verbatim/missing and fail-closed behaviour (AC2), dimension cases (AC3).
4. Configuration
   - `config.py`: `signal_repeats()` (1-10, default 5), `signal` stage in `_STAGE_EFFORT_ENV`,
     `signal_alt_model()`; `.env.example` entries with comments; `tests/test_config.py` cases.
5. `scripts/label_element_signals.py` + `tests/test_label_element_signals.py`
   - Stages `pilot`/`full`/`perturb`; seeded selections and manifests; cache with atomic writes and resume;
     worker pool; progress lines and failure log without respondent text; V4 skipped when no alt model.
   - Tests with the deterministic labeler on synthetic records and a synthetic freeze manifest (AC4, AC6).
6. `scripts/element_signal_reliability.py` + `tests/test_element_signal_reliability.py`
   - Build per-field run matrices from the cache, compute all R8 metrics overall, per question and per
     variant; write `<ts>-element-signal-reliability.{json,md}`; state which reliability threshold is met.
   - Tests on synthetic caches with known agreement patterns.
7. Spec: add an "Element-signal probe" section to `.trellis/spec/backend/element-evidence-pipeline.md`
   (contract, rubric versioning, cache layout, privacy rules) during Phase 3.

## Review gates

- G1 After chunks 2-6: main session reviews diffs, runs the validation commands, and reports to the owner.
- G2 Owner go-ahead required for the pilot stage (AC7). Main session runs it on rubric v0.1, reports
  per-field and per-question reliability, failure counts and cost per call, then stops.
- G3 Rubric review (AC8): main session publishes a review page listing every anchor and the dimension rule
  next to the pilot reliability of the fields and questions it affects, with per-item pass /
  needs-improvement controls and a notes field persisted for read-back. Main session revises the rubric
  into a new version (or confirms v0.1), then stops.
- G4 Separate owner go-ahead required for the full and perturb stages (AC9). Then stop and hand over to the
  owner's decision on `10-06-element-signal-analysis`.

## Validation commands

```bash
python3 -m pytest tests -q
python3 -m compileall -q socionics_agent scripts
python3 scripts/label_element_signals.py pilot      # only after G2
python3 scripts/element_signal_reliability.py
```

## Rollback points

Each chunk is additive and committed separately; reverting a chunk's commit removes it cleanly. Caches
under `data/calibration/element-signal/` are git-ignored and can be deleted to force a fresh run.

## Pilot results (G2, 2026-10-06)

Owner decisions during the pilot: model `gpt-6-luna` via the new `SOCIONICS_SIGNAL_MODEL` (product keeps
`SOCIONICS_OPENAI_MODEL`); run the pilot at both reasoning efforts to see whether effort changes
repeatability ("再让low和high测几次，结果相同么"). Caches: `data/calibration/signal-pilot-{low,high}/`
(git-ignored); reports under each `reports/`. 10 respondents (10 distinct types), 237 answers, k=5,
1,185/1,185 runs per effort after gap-fill passes. Operational note: 8+8 concurrent workers overloaded the
OpenAI-compatible endpoint (HTTP 500/429, hangs); 3-6 workers per run worked. Failed calls leave no cache
file and are refilled by re-running the stage.

| field | alpha low / high | all-5-agree low / high | ICC(2,5) low (coverage) | ICC(2,5) high (coverage) | unclear low / high |
|---|---|---|---|---|---|
| strength | .615 / .505 (judged-only .713 / .694) | .489 / .519 | .933 (53%) | .920 (60%) | 25% / 16% |
| value | .662 / .651 (judged-only .840 / .909) | .599 / .599 | .974 (49%) | .997 (32%) | 32% / 48% |
| EX | .690 / .773 | .738 / .835 | .918 | .944 | - |
| NR | .776 / .793 | .857 / .882 | .944 | .952 | - |
| ST | .679 / .747 | .667 / .759 | .920 | .939 | - |
| TM | .280 / .210 (present 2.2% / 0.6%) | .928 / .983 | .658 | .572 | - |
| dimension raw | .668 / .794 | .477 / .650 | - | - | - |

Pre-registered verdict for both efforts: not reliable overall, only because TM fails; strength, value,
EX, NR, ST pass through the 5-vote ICC route, but for strength/value that ICC covers only the 32-60% of
answers with no `unclear` run. About a third of answers flip between a judgement and `unclear` across runs
(both efforts).

High vs low (majority per answer): strength agreement .741 (alpha .537; 15 answers high=weak/low=strong,
none the other way), value .793 (alpha .648; low turns many high `unclear` into `valued`), EX/NR/ST about
.90. Label-free skews (Model A makes every attribute about 50% true in this corpus by construction):
strength strong only 15% (high) / 26% (low); value unvalued only 10-12%; TM almost never present.
Per-question strength alpha is low in both efforts for q14, q12, q13, q01, q06 (n = 10 per question).
Tokens per run: about 3.1k input (83% cached), output 243 (low) / 615 (high); median latency 9 s / 18 s.
Not done on purpose: no comparison with type labels before the rubric review (keeps the review independent
of validity on 10 people).
