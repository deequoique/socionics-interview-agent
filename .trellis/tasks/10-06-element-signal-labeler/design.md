# Design: per-answer element-signal labeler and repeatability

## Module boundaries

| Path | Responsibility | Depends on |
|---|---|---|
| `data/rules/element-signal-rubric.v0.1.json` | Versioned rubric: system instructions, per-element strength/value anchors, alternative wording (V1), dimension rule description | nothing (committed data, no respondent content) |
| `socionics_agent/calibration/signal_rubric.py` | Load and validate the rubric, compute its digest, render the system prompt for a variant (`base`, `alt_wording`, `reordered`) | `errors` |
| `socionics_agent/calibration/signal_labeling.py` | Contract version, JSON schema, request builder, response validation (verbatim spans, ranges), dimension derivation, `ProviderSignalLabeler`, `DeterministicSignalLabeler`, answer paraphraser (provider + fake) | `signal_rubric`, `config`, `interview.observations.locate_verbatim_span`, `theory_metadata`, `adapters` |
| `socionics_agent/calibration/reliability.py` | Pure statistics: Krippendorff alpha (nominal/ordinal/interval, missing allowed), ICC(2,1)/ICC(2,k), Spearman-Brown, agreement rates | stdlib only |
| `scripts/label_element_signals.py` | Unit selection (pilot/full/perturb), variant loop, cache, concurrency, failure log, progress lines, selection manifests | `calibration.corpus`, `signal_labeling`, `config` |
| `scripts/element_signal_reliability.py` | Read caches, assemble per-answer run matrices, compute and write the JSON/markdown report | `reliability`, `signal_rubric` |

Rationale for the split: the contract and the statistics change for different reasons (rubric/schema
revisions versus metric definitions), and the runner/report scripts own I/O only, matching how
`questionnaire_observations.py` (contract) and `extract_24q_observations.py` (I/O) are already split.
`signal_labeling.py` should stay near the size of `questionnaire_observations.py` (~400 lines); if the
paraphraser pushes it well past that, move the paraphraser into `signal_paraphrase.py`.

The existing observation extractor (`questionnaire_observations.py`) is not modified: the product's
questionnaire import uses it, and this probe must not change product behaviour.

## Labeling contract `24q-element-signal-labeling.v1`

Request (user message, JSON):

```json
{
  "contract": "24q-element-signal-labeling.v1",
  "request_id": "<opaque sha256 prefix of respondent_id|question_id|variant|repeat>",
  "question": {"text": "...", "element": "Ti"},
  "answer_text": "..."
}
```

The system message is the rubric rendered for the variant: instructions, the eight elements' strength and
value anchors, and the four parameter definitions. Putting the whole rubric (all eight elements) in a
constant system message keeps the prompt prefix identical across calls so provider-side prompt caching
applies; only the short user message changes.

Output (strict JSON schema):

```json
{
  "strength": {"judgement": "weak", "evidence": "..."},
  "value": {"judgement": "unclear", "evidence": null},
  "parameters": {
    "EX": {"present": true, "evidence": "..."},
    "NR": {"present": false, "evidence": null},
    "ST": {"present": false, "evidence": null},
    "TM": {"present": false, "evidence": null}
  }
}
```

`strength.judgement` is one of `strong` / `weak` / `unclear`, `value.judgement` one of `valued` / `unvalued` /
`unclear` (owner decision: three-way choices, no 1-5 scale). `evidence` is required when the judgement is
not `unclear` or `present` is true; evidence attached to an `unclear` judgement or an absent parameter is
ignored rather than failing the call.

Validation, per field: a choice outside the allowed set or a schema violation fails the whole call (fail
closed, logged, counted, retried only by a later re-run); a judgement other than `unclear` or a present
parameter whose evidence is not found
by `locate_verbatim_span` in the text that was labeled becomes `missing` (distinct from null and from absent)
and increments `non_verbatim`. For V3 the text that was labeled is the paraphrase.

## Rubric file shape

The committed file is `data/rules/element-signal-rubric.v0.1.json` (drafted 2026-10-06, status
`draft_unreviewed`). Shape:

```json
{
  "rubric_id": "element-signal-rubric",
  "version": "0.1",
  "status": "draft_unreviewed",
  "language": "zh",
  "purpose": "...",
  "instructions": {"base": "...", "alt_wording": "..."},
  "scales": {
    "strength": {"meaning": "...", "choices": {"strong": "...", "weak": "...", "unclear": "..."}},
    "value":    {"meaning": "...", "choices": {"valued": "...", "unvalued": "...", "unclear": "..."}}
  },
  "elements": {
    "Ti": {"gloss": "...",
           "strength": {"strong": "...", "weak": "..."},
           "value": {"valued": "...", "unvalued": "..."}},
    "...": {}
  },
  "parameters": {"source": "data/question-banks/core_24q.theory-metadata.v1.json#parameter_definitions",
                 "order": ["EX", "NR", "ST", "TM"]},
  "dimension_rule": {"description": "...", "levels": {"TM": 4, "ST": 3, "NR": 2, "EX": 1},
                     "strict_ignores": "explicit_demands"}
}
```

The loader validates: all eight elements present, each with exactly the two strength sides and the two
value sides as non-empty strings; both instruction variants non-empty; the scale choice keys exactly as
above; `parameters.order` a permutation of EX/NR/ST/TM; `dimension_rule.levels` exactly that mapping.
Parameter definitions are read from the theory metadata at render time, so every stored result carries
both the rubric digest (sha256 of the canonical rubric JSON) and a `prompt_digest` (sha256 of the rendered
system prompt), which also changes if the metadata definitions change.

Anchors are written in Chinese (the corpus language): per element one description for each side of
strength and of value (32 anchors), plus one shared description of when to choose `unclear`. The
`reordered` variant (V2) lists the weak/unvalued side before the strong/valued side and the parameters in reverse
order.

Theory sources for the anchors: SSS dimensionality markers and the St Petersburg element semantics
(`09-20-bayes-24q-calibration/research/text-marker-vocabularies.md`), the existing glossaries in
`interview/observation_extractor.py`, and the question metadata's `element_content`. Strength anchors
describe competence and flexibility with the element (SSS warning: fluent, example-rich talk can still be
1D; adjusting to the situation is the discriminator). Value anchors describe whether the respondent seeks,
enjoys or cares about the element's content versus dismisses or avoids it.

## Dimension derivation

`dimension_raw` = highest present parameter in the order TM > ST > NR > EX mapped to 4/3/2/1, or missing
when none is present or any of the four is `missing`. `dimension_strict` does the same after removing the
question's `explicit_demands` from the present set. Both are stored; the analysis child decides which one
to use as its primary dimension measure.

## Unit selection and stages

- Corpus: `load_partitions()["development"]` through `unique_by_respondent` (74 respondents); only answers
  whose `question_id` has theory metadata. The runner never calls a loader for the frozen or excluded
  partitions.
- Pilot: sort respondents by sha256(seed + respondent_id), walk the list taking at most one respondent per
  `reference_label` until 10 are chosen. The label is read only for this stratification inside the runner
  and is never written into a request. Selection written to `element-signal/_selection-pilot.json`.
- Perturb: from the full unit list, per question sort by sha256(seed + respondent_id + question_id) and take
  the first 12 or 13 so the total is 300; written to `_selection-perturb.json`.
- Seed is a module constant recorded in both manifests and in the report.

## Cache layout

```
${SOCIONICS_CALIBRATION_DIR}/element-signal/
  _selection-pilot.json, _selection-perturb.json, _failures.jsonl
  rubric-<version>/
    base/<respondent_id>/<question_id>.r<n>.json
    alt_wording/..., reordered/..., paraphrased/..., alt_model/...
  paraphrase/<respondent_id>/<question_id>.json
```

Each run file: contract version, rubric version and digest, variant, model, reasoning effort, repeat index,
elapsed seconds, the raw provider payload, the validated fields and the verbatim/missing flags. Written
via temp file plus `os.replace`, as `save_cache` does today. Runs are keyed by rubric version because the
owner reviews the rubric after the pilot (PRD R3): when the rubric is unchanged the full run reuses the
pilot's `base` calls; when it changes, the pilot respondents are labeled again under the new version.
A cached file whose stored digest does not match the loaded rubric of the same version is an error, not a
silent reuse. Paraphrases do not depend on the rubric and are shared across versions. The report reads one
rubric version only. Likewise, a cached run's stored `model`/`fake`/`reasoning_effort` must match what the
labeler for that variant would produce under the *current* configuration (owner decision 2026-10-06: the
pilot runs under a dedicated `SOCIONICS_SIGNAL_MODEL` while the rest of the product keeps
`SOCIONICS_OPENAI_MODEL`); a mismatch (a different model, a different reasoning effort, or `--fake` vs. a
real run) is an error raised before any new call, exactly like the rubric-digest check
(`signal_cache.check_run_matches_labeler`, called from `scripts/label_element_signals.py`'s `_plan_jobs`) --
the owner points `SOCIONICS_CALIBRATION_DIR` at a fresh directory or removes the stale runs.

## Configuration (env, documented in `.env.example` under 判定与后验)

| Variable | Meaning | Default |
|---|---|---|
| `SOCIONICS_SIGNAL_REPEATS` | independent calls per answer for pilot/full, 1-10 | 5 |
| `SOCIONICS_SIGNAL_MODEL` | model for labeling and paraphrasing (every variant except V4's `alt_model`); blank inherits `config.model(None)` (`SOCIONICS_OPENAI_MODEL`) | blank (inherit) |
| `SOCIONICS_SIGNAL_REASONING_EFFORT` | new `signal` stage in `_STAGE_EFFORT_ENV`, inherits the general default | inherit |
| `SOCIONICS_SIGNAL_ALT_MODEL` | second model for V4; V4 is skipped with a report note when blank | blank |

Workers reuse `SOCIONICS_CORPUS_WORKERS`. The stage (`pilot`/`full`/`perturb`) is the only CLI argument,
because it varies per invocation. Perturbation repeats are fixed at 3 (module constant, recorded in the
report).

## Statistics

- Krippendorff alpha via the coincidence matrix, missing values dropped per unit, units with fewer than two
  values skipped; difference functions nominal, ordinal (rank-based on the observed value frequencies) and
  interval. Expected reference values for the Krippendorff (2011) worked example are nominal .743, ordinal
  .815, interval .849; confirm against the paper or the `krippendorff` reference package in a scratch
  environment before freezing the test constants (the package must not become a project dependency).
- ICC from a two-way random-effects ANOVA on complete units: ICC(2,1) = (MSR - MSE) / (MSR + (k-1)MSE +
  k(MSC - MSE)/n), ICC(2,k) = (MSR - MSE) / (MSR + (MSC - MSE)/n). Shrout & Fleiss (1979) example (6
  targets x 4 judges: 9 2 5 8 / 6 1 3 2 / 8 4 6 8 / 7 1 2 6 / 10 5 6 9 / 6 2 4 7) gives ICC(2,1) .29 and
  ICC(2,4) .62.
- Spearman-Brown repeats needed: m = r*(1 - r1) / (r1*(1 - r*)) with r* = .80, reported as a ceiling integer
  and capped with a note when r1 <= 0.
- Vote-share reliability: code each judged run as 1 (strong/valued) or 0 (weak/unvalued); on answers with no
  `unclear` run, ICC(2,k) of the 0/1 matrix is the reliability of the k-run vote share, and ICC(2,1) feeds
  the Spearman-Brown estimate.
- Perturbation agreement: per answer, the baseline summary (majority and vote share over k) versus the
  variant summary over its 3 repeats; majorities compared with nominal alpha (two raters) and majority
  agreement, vote shares with the mean absolute difference; parameters the same way.

## Privacy and safety

- Requests carry an opaque request id; respondent ids appear only in cache paths and manifests under the
  git-ignored calibration directory.
- Reports and stderr lines carry ids, counts, codes, timings and statistics only.
- The answer paraphrase prompt forbids adding or removing claims, examples, conditions or stances and keeps
  the language; paraphrases are cached so V3 is labeled against a fixed text.

## Trade-offs

- One answer per call costs more calls than chunking but is the only way to keep each label a function of
  that sentence alone (the owner's hypothesis) and to keep the per-answer runs independent for alpha/ICC.
- Ratings instead of categories make ICC computable and give "cannot judge" an explicit exit; the cost is
  that anchors carry the theory and therefore need owner review.
- Temperature is not forced to 0: deterministic decoding hides variance the product would still have.

## Rollback

Everything is additive (new modules, new scripts, new rubric file, three env variables). Rolling back is
removing those files and the `signal` stage entry; no existing contract or cache is touched.
