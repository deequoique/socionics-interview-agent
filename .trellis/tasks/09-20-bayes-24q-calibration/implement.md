# Implementation plan

1. `socionics_agent/calibration/corpus.py` reader with partitions + tests on synthetic records.
2. `scripts/extract_24q_observations.py` with fake-provider tests; verbatim span validation; cache.
3. `scripts/bayes_calibrate.py`: prior baseline, LOO fit, judge side-by-side, reports (JSON + markdown).
4. Main session: live extraction on development partition, judge side-by-side, then `--frozen` once.
5. Spec: record results in `element-evidence-pipeline.md` Known gaps / calibration status.

Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`.

## Live-finding fix (step 2 follow-up, 2026-09-20)

The first live development-partition run processed 0/77: each respondent's single
24-answer request (~9,000 chars) at the inherited `high` reasoning effort exceeded the
120s timeout, retried once, and failed silently (only the final JSON summary printed).
Fixed in `scripts/extract_24q_observations.py`:

- Chunking: a respondent's answers are split into `SOCIONICS_CORPUS_CHUNK_ANSWERS`-sized
  chunks (new `socionics_agent.config` variable, default 8, validated 1-24), one provider
  call per chunk, merged back together; a chunk that times out (`APITimeoutError`, detected
  by class name whether raw or wrapped as an `AdapterError.__cause__`) is halved and retried
  once per level down to a single answer before the respondent is counted failed.
- Concurrency: `SOCIONICS_CORPUS_WORKERS` (new config variable, default 2, validated 1-8)
  drives a `ThreadPoolExecutor` over respondents (`run_extraction`); `save_cache` now writes
  via a per-respondent temp file + `os.replace` for atomicity under concurrent workers.
- Diagnostics: one `[24q] i/N <respondent> ok <elapsed>s obs=<n> dropped=<n>` or
  `... FAIL <elapsed>s <code> <exception_class>` line per respondent to stderr as it
  completes; failures also append to `<calibration_dir>/24q/_failures.jsonl` (id, code,
  exception class, elapsed, chunk sizes -- never respondent text). `main()` prints a start
  banner (effective model, reasoning effort, timeout, chunk size, worker count) before
  extraction begins.
- Both new variables are documented in `.env.example` under 判定与后验 and covered by
  `tests/test_config.py`; chunking/merge, timeout-halving, worker-pool cache parity, the
  failure log, and the start banner are covered by `tests/test_extract_24q_observations.py`.

Next: main session re-runs the development extraction with
`python3 scripts/extract_24q_observations.py --partition development`.

## Live results (main session, 2026-09-20)

Extraction: development partition 72/74 unique respondents cached (2 sparse records fail schema), ~23
observations each at reasoning effort `low` (the inherited `high` default timed out; see hardening commit
`7111f90`). Observation stats: element == question's primary element for 94%; attitude ≠ unclear 58%,
dimension ≠ unknown 45%, both 26%; self-reported confidence median 0.95.

Report on 60 respondents (first pass): theory prior hit@1 0.100 / hit@3 0.267 (chance 0.063 / 0.188);
permutation test p = 0.31 / 0.23 → not distinguishable from shuffled labels. Leave-one-out fits are at or
below the prior (both tables 0.067/0.150; dimension-only 0.083/0.267; prior ×20 0.083/0.300). Chi-square
attitude × block = 8.6 (df 12, independent); dimension × level = 24.5 (df 12, weak, theory-consistent
direction). Interpretation: the LLM-labelled attitudes carry no position information on reflective
questionnaire text; dimension markers carry a weak signal; the element channel is question-driven. The
bottleneck is measurement (observation labelling), not the Bayesian model. Judge side-by-side running.
Candidate next experiments: end-to-end LLM typing from raw questionnaire text (ceiling), human relabelling
of a 100-observation sample (label accuracy), questionnaire-specific attitude vocabulary.

Final development-partition results (72 respondents, after the judge citation/contrast normalisation `3e7ec20`+):
| method | n | hit@1 | hit@3 |
|---|---|---|---|
| chance | – | 0.063 | 0.188 |
| Bayes theory prior | 72 | 0.097 | 0.292 |
| Bayes leave-one-out fit | 72 | 0.069 | 0.222 |
| LLM judge on the same observation profiles | 70 (2 validation failures) | 0.129 | 0.314 |
Judge vs prior top-1 agreement 0.19. Judge predictions concentrate on ESI 12 / SEE 11 / EIE 9 / EII 8 (40 of 70
in four ethical types). The judge is modestly above chance (binomial p ≈ 0.03 / 0.01); the Bayesian prior is
not (permutation p ≈ 0.3). Frozen 20 deliberately NOT run: nothing worth a one-shot test yet.
Decision pending (owner): end-to-end LLM typing from raw questionnaire text as a ceiling; human relabelling of
~100 observations for label accuracy; questionnaire-specific attitude vocabulary.
