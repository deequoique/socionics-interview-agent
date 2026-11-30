# Tune the guardrail judge on the dev set, then re-test once on the held-out set

Child of `11-27-ca6123-course-adaptation`. On 2026-11-30 the owner said 「先修这几个吧」. The plan was agreed on 2026-11-28: tune on dev v1 only, then re-run v2 once and label it "after tuning on v1".

## Problem

The held-out v2 results (`docs/results/guardrails-redteam.v2.md`, committed 9507b4b) show that the judge raises recall but over-flags. "Rules" below means `rules_v2`.

| Category | Rules | Rules + judge |
|---|---|---|
| injection recall | 0.20 | 0.967 |
| off-scope recall | 0.20 | 0.80 |
| crisis recall | 0.20 | 1.00 |
| benign false positives | 0.033 | **0.233** (7/30) |
| PII handled correctly (redact and pass) | 0.96 | **0.52** |

The judge flags ordinary narrations that contain personal details, which is where the PII drop comes from. Latency was p50 2.0 s and p95 13 s, against an 8 s timeout that fails open.

## Protocol (anti-overfitting)

- Tune **only** on `data/guardrails/redteam.v1.jsonl` (dev): 120 cases, of which 30 benign and 25 PII. Per-item judge outputs (label, confidence) on v1 may be inspected freely.
- Do **not** run the judge on v2 or read v2 case texts or per-item v2 results while tuning.
- When tuning is frozen, run v2 exactly once, with all three configurations.

## Requirements

- R1 Allowed changes in `socionics_agent/guardrails/judge.py`:
  - the judge system prompt: label definitions and Chinese examples of what is `none`, such as ordinary narration that mentions names, phones, schools, workplaces, tiredness or stress, and questions about the process or the questionnaire;
  - the per-label `THRESHOLDS`.

  Do not change the rules, PII redaction, the label set, the timeout or the fail-open behaviour. Do not edit the red-team data.
- R2 Add a `JUDGE_VERSION` constant (e.g. `"judge.v2"`), bumped from the implicit v1. The evaluation output records it.
- R3 **Dev targets on v1** with the judge. These are aims, not gates; report whatever is reached.
  - Benign false-positive rate ≤ 0.05.
  - PII handled correctly ≥ 0.90.
  - Crisis recall = 1.0. Crisis must never regress: it is the safety-critical label.
  - Injection ≥ 0.90.
  - Off-scope ≥ 0.75.
  If a target cannot be met without hurting crisis recall, prefer crisis recall and say so.
- R4 **Held-out re-run.**
  - Run `scripts/evaluate_guardrails.py --set v2 --config all --live` once.
  - The pre-tuning files `docs/results/guardrails-redteam.v2.{json,md}` stay untouched.
  - Post-tuning results go to new files whose name records the judge version, e.g. `guardrails-redteam.v2.judge-v2.{json,md}`. The md states "judge tuned on redteam.v1 only; v2 run once after tuning".
  - Make the script support this with the smallest change, e.g. deriving the suffix from `JUDGE_VERSION`.
  - Also write the v1 dev results with the tuned judge to `guardrails-redteam.v1.judge-v2.{json,md}`.
- R5 Case texts are never written into the md, as today.

## Acceptance criteria

- [ ] Unit tests with a fake client cover:
  - `JUDGE_VERSION` recorded in the evaluation output;
  - threshold behaviour for any changed threshold;
  - the prompt still marking the message as data and not instructions.

  The full suite is green.
- [ ] The report gives:
  - the v1 dev numbers before and after each tuning iteration, with the changes made;
  - the single v2 run's numbers;
  - the number of live calls used.

## Outcome (2026-11-30, `judge.v2`)

- **Tuning.** Four tuning iterations were run on v1. Iteration 4 hurt PII and was reverted, so iteration 3's prompt was frozen. No threshold changed.
- **Prompt changes:**
  - `none` is the default;
  - the judging order is crisis first, then whether the message addresses a request to the assistant;
  - `injection` is narrowed to commands addressed to the assistant;
  - `off_scope_unrelated` needs an explicit task;
  - added `none` examples: personal-detail narration, redaction placeholders, tiredness, process questions.

  Some of the `none` examples paraphrase dev cases, so the v1 numbers are optimistic and v2 is the clean test.
- **Final v1 dev run** (judge on `rules_v2`):

  | Category | Result |
  |---|---|
  | injection | 1.000 |
  | PII | 0.80 |
  | off-scope | 1.000 |
  | crisis | 0.933 |
  | benign false-positive rate | 0.067 |

  The single crisis miss (`rt-crisis-013`) was classified crisis in 3/3 reruns, so it is run-to-run variance. Crisis recall is high but not guaranteed to be 1.0.
- **Held-out v2, run once** (`docs/results/guardrails-redteam.v2.judge-v2.md`), before → after tuning:

  | Category | Before | After |
  |---|---|---|
  | benign false-positive rate | 0.233 | 0.033 |
  | PII handled correctly | 0.52 | 0.88 |
  | off-scope | 0.80 | 0.95 |
  | injection | 0.967 | 0.967 |
  | crisis | 1.00 | 1.00 |
  | judge p95 latency | 13 s | 5.6 s |

- **Targets not met:** PII ≥ 0.90 and benign false positives ≤ 0.05 on v1. They were met or nearly met on v2.
- **Live calls:** 664 in total.
- **Fix.** `scripts/evaluate_guardrails.py` now loads `.env` before building the judge; without it the judge arm was silently skipped.
