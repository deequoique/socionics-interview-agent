# 24Q calibration corpus for the Bayesian layer

## Goal
Turn the 98 labelled 24Q questionnaires into element observations, score the theory-prior posterior against
the labels, fit the confusion tables with cross-validation, and put the LLM judge side by side, while
respecting the existing frozen split.

## Dependencies
- `09-20-bayes-shadow-posterior` (provides `bayes.py`, the confusion JSON and `scripts/bayes_calibrate.py`
  export format). Start after it is committed.

## Requirements
- R8 Corpus facts: `data/normalized/normalized.internal.jsonl` holds 98 records (95 respondents), all with
  `reference_label` (`label_source=consensus_reference`), 16 types covered but imbalanced (IEI 11 … SEE 2),
  77 `core_24q`, 20 `stress_sparse_or_irregular`, 1 retest; median 2,600 chars of answers. The existing
  freeze (`freeze-manifest.core_24q.iee-smoke-excluded.json`, 20 stratified frozen records; 1
  `development_excluded` record) must be respected: calibration uses the development partition only; the
  frozen 20 are evaluated once at the end and reported separately; the excluded record is skipped.
- R9 `scripts/extract_24q_observations.py`: one provider call per respondent (all answers, each tagged with
  the question's `primary_elements` from the theory-metadata sidecar), output per answer: element,
  attitude, dimension_marker, verbatim evidence_span (must be a substring of that answer), confidence;
  `source_kind="questionnaire"` (new vocabulary value, weight param `questionnaire_weight` default 1.0);
  cached under `data/calibration/24q/<respondent_id>.json` (git-ignored); re-runs skip cached respondents.
- R10 `scripts/bayes_calibrate.py` extended: (a) theory-prior baseline hit@1/hit@3/mean entropy on the
  development records; (b) fit the confusion tables from (observation, position via reference label) counts
  with leave-one-out or 5-fold CV and report CV hit@1/hit@3; (c) proposed fitted tables JSON (not frozen);
  (d) LLM judge side-by-side on the same profiles (`ProviderJudge`, one call per respondent, repeat count
  configurable for variance); (e) `--frozen` runs the held-out 20 once and writes a separate report.
- R11 Reports written to `data/calibration/reports/<timestamp>.json` plus a short markdown summary table;
  no respondent text in reports.

## Acceptance criteria
- [ ] AC8 Corpus scripts: deterministic tests with a fake provider on 3 synthetic records; the freeze is
      honoured (frozen/excluded ids never enter the development fit); evidence spans validated verbatim;
      a report contains counts per confusion row and hit metrics; live run by the main session on the
      development partition produces the baseline vs fitted vs judge table.
- [ ] Reports include: theory-prior hit@1/hit@3/mean entropy; leave-one-out fitted hit@1/hit@3; judge hit@1/
      hit@3 and top-1 agreement with the posterior; per-type recall; per-row observation counts.
- [ ] Frozen 20 evaluated once with `--frozen`, written to a separate report; excluded record never used.

## Out of scope
Freezing a fitted table into the runtime prior (owner decision after the report); EIG probe selection.
