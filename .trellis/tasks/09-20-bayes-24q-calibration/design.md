# Design: 24Q calibration corpus

## 1. Components
- Reader: `socionics_agent/calibration/corpus.py` loads `normalized.internal.jsonl`, joins
  `freeze-manifest.core_24q.iee-smoke-excluded.json` (frozen ids) and `development-exclusions.json`;
  partitions: `development` (default), `frozen`, `excluded`; retest records keep only the first per
  respondent for fitting.
- Extraction request per respondent: `[{question_id, primary_elements, text}]` with the same attitude /
  dimension catalogue as `ObservationExtractor` and the rule "evidence_span verbatim from that answer";
  strict schema `{"observations":[{question_id, element, attitude, dimension_marker, evidence_span,
  confidence}]}`; validation drops non-verbatim spans (`locate_verbatim_span`).
- Fitting: for each dev respondent with label T, for each observation on element e: row =
  block(position_of(T, e)) for attitude, level(position_of(T, e)) for dimension; add `confidence` to the cell
  count. Fitted row = prior pseudo-counts + counts (Dirichlet posterior mean). CV: leave-one-respondent-out
  (98 fits are cheap; pure Python). Metrics: hit@1, hit@3, mean entropy, mean margin, per-type recall.
- Judge side-by-side: build the same `ElementProfile` from questionnaire observations and call `ProviderJudge`
  through `judge.build_request` (fact summaries empty, allowed); repeat `--judge-repeats` (default 1) for
  variance.
- Vocabulary: `source_kind` gains `questionnaire`; `ElementObservation` for corpus rows uses
  `anchor_turn_id=question_id` and `confirmation_id=None` (same shape as reflective rows) — corpus rows never
  enter an interview state.


## 2. Cost and runs
Development partition ≈ 76 extraction calls + 76 judge calls (× repeats); frozen 20 once. Cached per respondent;
re-runs are free. Reports never include respondent text.

## 3. Rollback
Scripts and a reader module only; no runtime behaviour changes.
