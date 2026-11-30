# Implementation plan

1. `data/rules/bayes-confusion.v0.1.json` + `bayes.py` (pure) + `tests/test_bayes.py` (AC1).
2. State fields, `SubstitutionHint`, detection, `_recompute_shadow`, safe summary, final report,
   `--reveal-type`, env kill-switch (AC2, AC3, AC5) + tests in `tests/test_shadow_posterior.py`.
3. Calibration export, `--reference-type`, `:label`, `scripts/bayes_calibrate.py`, `.gitignore` (AC4).
4. Harness metrics + seeds (AC5).
7. Spec: extend `element-evidence-pipeline.md` (shadow posterior contract, hints, calibration export) and
   update Known gaps; `conversation-first-interview.md` regression list.
8. Live smoke (main session) for AC7; commit; archive.

Validation: `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent scripts`;
`python3 scripts/evaluate_typing.py`; `python3 scripts/bayes_calibrate.py data/calibration` (export only in this task).

Risky files: `orchestrator.py` drain transaction (keep single `_commit`); `models.py` validation of new fields;
`natural_flow.py` final review path (B1). Rollback points: after step 2 and after step 5.

## Status (main session, 2026-09-20)

Batches 1–2 committed (`80b644b`, this commit); check passed (803 tests) and fixed the `primary` refusal gap.
AC7 (live smoke with shadow posterior in the final report) is pending: two live attempts hit the provider
proxy's `503 auth_unavailable` (account pool exhausted). Re-run `scratchpad/smoke_judge.py` when the pool is
back; expected: `shadow` populated after the first observation merge, `judge_vs_shadow` in the final report,
one calibration file under data/calibration/. Follow-up noted by the checker: the evaluation seeds give every
element the same attitude/marker, so the shadow posterior stays uniform on them; vary the fixtures so the
shadow metrics are meaningful (small test-data change).

Live smoke (third attempt, provider degraded: 55–116 s turns, one 503): AC7 shadow part met — the shadow
posterior appeared after the first observation merge and tracked the ledger (ESI 0.31 → 0.47 → 0.28 as
observations grew to 24; entropy 2.9 → 2.2 → 2.75), the final report carried `shadow_posterior`, one
calibration file was exported (24 observations, 10 snapshots, no spans). The judge failed twice
(`judge_provider_error` = provider 503; `judgement_invalid` = our validation rejected the model output
with no recorded detail), so `judge_vs_shadow` stayed null. Follow-up: record a safe `detail` on
`judgement_failed` and re-check the citation rule against request-time live ids.
