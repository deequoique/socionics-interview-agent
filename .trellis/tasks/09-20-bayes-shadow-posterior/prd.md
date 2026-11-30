# Bayesian shadow posterior and pipeline bug sweep

## Goal

Add a theory-prior Bayesian posterior over the 16 types, computed from the element observation ledger
after every observation merge, running in **shadow mode**: stored, reported and exported, never used by the
planner or convergence. Start collecting the data needed to calibrate it (per-interview observation export
with an optional trusted type label). 

User value: an auditable, per-observation account of which types the evidence supports, a continuous
sufficiency/convergence signal to compare against the LLM judge, and a dataset that makes calibration
possible later (owner estimate: 20–30 labelled interviews for a first fit).

## Background

- Decision D2 (2026-09-19) deferred the Bayesian layer until ledger data exists; the owner now wants it built
  and run in shadow mode to start that data collection.
- Inputs already exist: `ElementObservation` rows (element, attitude, dimension_marker, source_kind,
  confidence), frozen stacks (`socionics_agent/model_a.py`), vocabulary (`theory_vocab.py`), the safe summary
  and final report (`interview/convergence.py`, `models.py`), the evaluation harness
  (`scripts/evaluate_typing.py`).
- Research grounding: `.trellis/tasks/archive/2026-09/09-19-element-evidence-typing/research/element-evidence-typing/external-methods.md`
  §3 (tempered posterior, entropy, EIG).
- Known gaps recorded in `.trellis/spec/backend/element-evidence-pipeline.md` and the paused task
  `09-19-natural-interview-flow/implement.md`.

## Dependencies
- `09-20-interview-config-consolidation` must land first: `SOCIONICS_POSTERIOR_MODE` is added through its `config.py`.
- The 24Q corpus work is the separate task `09-20-bayes-24q-calibration`, which depends on this one.

## Requirements

### Bayesian shadow layer
- R1 Confusion model as data: `data/rules/bayes-confusion.v0.1.json` with two tables, `attitude_given_block`
  (4 blocks × 5 attitudes) and `dimension_given_level` (4 levels × 5 markers), each row a Dirichlet prior
  (pseudo-counts, theory-set, documented rationale per row), plus `tau` (default 0.7), `reflective_weight`
  (0.5), `substitution_weight` (0.5), `status: theory_prior_uncalibrated`. Block/level of a position come from
  Model A v0.2 (`position_dimensions` and the valued/ring properties).
- R2 `socionics_agent/interview/bayes.py`: pure function `posterior(observations, hints, params, registry)`
  → `Posterior(probabilities: 16, entropy, top3, margin, per_observation_log_likelihoods)`; likelihood of an
  observation under type T = table lookup via `position_of(T, element)`; tempering `tau`; reflective rows
  weighted; deterministic and fully unit-tested (hand-computed small cases).
- R3 Shadow integration: after each observation merge (`_drain_observation_runner`) compute and store
  `InterviewState.shadow_posterior` (latest snapshot: probabilities rounded to 4 dp, entropy, top3, margin,
  observation count, params digest) in the same transaction; append to `shadow_posterior_history` capped at
  the last 20 snapshots. Never read by the planner, gate or convergence.
- R4 Substitution hints: when a probe targeted element X and the next accepted event/reflective answer
  yields observations on other elements but none on X, record `SubstitutionHint(probe_item_id, element=X,
  observed_elements, turn_id)` in state (additive ledger). The Bayesian layer uses hints as weak evidence for
  X being in a weak (Super-Ego/Super-Id) position with `substitution_weight`. Hints are exported and shown in
  the safe summary as counts only.
- R5a `SOCIONICS_POSTERIOR_MODE` (`shadow` | `advisory` | `primary`, default `shadow`): `advisory` adds the posterior's top-2 and entropy to the undecided final report; `primary` is refused with a configuration error naming the calibration report path until that report exists.
- R5 Reporting: `safe_summary()["shadow_posterior"]` (top3, entropy, margin, n_observations);
  `final_report["shadow_posterior"]` and `final_report["judge_vs_shadow"]` (agreement@1, agreement@3);
  CLI `--reveal-type` prints both. No type codes in user-facing conversation text.
- R6 Calibration dataset: on `completed`, write `data/calibration/<run_id>.json` (git-ignored directory) with
  observations (no evidence spans), hints, judgements, shadow snapshots, and `reference_type` (null unless
  supplied). CLI flag `--reference-type <TYPE>` and command `:label <TYPE>` set it (owner-only tool for
  labelled interviews; never shown to the user as a conclusion). `scripts/bayes_calibrate.py` reads the
  directory and prints per-row counts and a refitted table proposal (does not overwrite the frozen prior).
- R7 Evaluation: harness gains `shadow_agreement_at_1`, `shadow_entropy_trajectory`, and the deterministic
  seeds include observations sufficient to compute a posterior.

## Acceptance criteria
- [ ] AC1 Unit tests: a single observation "Se acted_with situational_adaptation" raises the posterior of
      types with Se in leading/creative above types with Se in vulnerable/suggestive by the ratio implied by
      the table (hand-computed); tempering tau=1 vs 0.5 changes entropy monotonically; reflective rows and
      hints weighted as configured; posterior sums to 1 within 1e-9.
- [ ] AC2 Deterministic coordinator run: `shadow_posterior` updates only when observations merge, history
      capped at 20, planner/gate/convergence outputs identical with the shadow layer enabled or disabled.
- [ ] AC3 Substitution hint recorded when a probe for X is followed by an answer with observations only on
      other elements; not recorded when X is observed; hint count appears in the safe summary.
- [ ] AC4 On completion the calibration file exists, contains no evidence spans or raw text, and
      `--reference-type LIE` / `:label LIE` fill `reference_type`; `scripts/bayes_calibrate.py` runs on the
      seeds' outputs.
- [ ] AC5 `final_report["judge_vs_shadow"]` present when both exist; harness metrics computed for the seeds.

- [ ] AC7 Live smoke (main session): shadow posterior present in the final report next to the judge result;
      no change in user-visible text; no new `[状态]` lines.

## Out of scope
- Using the posterior to drive planning, gating or conclusions (explicitly shadow only).
- Fitting the confusion table from data (script proposes; freezing a fitted table is a later decision).
- Expected-information-gain probe selection (needs the calibrated posterior first).
