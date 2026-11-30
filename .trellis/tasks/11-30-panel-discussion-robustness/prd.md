# Panel discussion robustness, then re-run the ablation

Child of `11-27-ca6123-course-adaptation`. On 2026-11-30 the owner said 「修吧」 after seeing the T7 result (commit 2e2c475).

## Problem

The T7 run on the frozen 20 documents (2 runs, 4 documents in parallel) had high abstention in discussion round 1:

| Seat | Abstained in round 1 |
|---|---|
| GLM | 87% (27/31) |
| DeepSeek | 32% |
| Qwen | 27% |

This often left two panelists, and 1-1 splits ended as `leaning`. G4 verdict stability was 15%.

Causes, counted from the local cache (`data/calibration/panel-ablation/run-*/g4_panel/*.json`, `outcome.rounds[*][*].error_detail`), across all rounds:

| Cause | Count | Seats |
|---|---|---|
| `RateLimitError 429` | 12 | all GLM |
| `APITimeoutError` | 2 | GLM |
| `APIStatusError 451` | 1 | DeepSeek |
| invalid JSON (「输出不是合法 JSON」) | 16 | DeepSeek 7, GLM 9 |
| 「rebuttals 引用了不存在的理由编号 …」 | 13 | Qwen 7, GLM 6 |
| 「rebuttals 最多 3 条」 | 10 | mostly DeepSeek |
| `changed_because.reason_ref` holding prose or a partial id (「评审C…」, 「B-r」) | 3 | Qwen 2, GLM 1 |
| reasons, quotes or distinct-type limits | ~8 | — |

Some refs were written as `[A-r0-1]`, with brackets.

All of these went through the existing single repair and still failed, or failed at the provider.

## Requirements

- R1 **Transient provider errors.** `PanelistClient` retries 429, timeouts, connection errors and 5xx up to 2 times with backoff before abstaining. Honour `Retry-After` when present, else back off about 2 s and then 6 s; keep the constants in code. Do not retry other 4xx, including 451 (content refusal). The retries are recorded on the turn (`retries`).
- R2 **Lenient normalisation of auxiliary fields only**, applied before semantic validation. Record each adjustment on the turn (e.g. `normalized: ["rebuttals_trimmed", ...]`) so it is visible in `panel.json` and the ablation.
  - Reason ids in `rebuttals[*].reason_ref` and `changed_because.reason_ref`: strip brackets, whitespace and full-width punctuation, and match case-insensitively against the ids actually shown to that panelist.
  - Rebuttals: drop any whose ref is still unknown after normalisation; then keep the first 3.
  - Reasons: keep the first 6. Quotes per reason: keep the first 3. A quote over 200 characters is dropped, not truncated, because quotes must stay verbatim.
  - `changed_because.reason_ref` that is not a known id after normalisation becomes `null`.

  **Core rules stay strict and still go to repair or abstain:**
  - JSON shape;
  - `decision`;
  - `top3`: 3 distinct types, probabilities valid;
  - "a change needs a valid `reason_ref` or an evidence-checked quote";
  - the round-0 schema, apart from the same trimming rules.
- R3 **Invalid JSON: find the cause first.**
  - Classify the failures: `finish_reason == "length"` truncation, trailing or leading junk, code fences, two objects, or forced-tool argument issues.
  - Use the cached details where possible, plus at most 12 live calls on frozen documents.
  - Fix the cause with the smallest change. Examples:
    - a larger discussion-round budget, if the output was truncated;
    - `json.JSONDecoder().raw_decode` on the first object, if junk followed valid JSON. Record it as `normalized: ["json_trailing_text"]`.
  - Do not accept anything that fails the schema.
- R4 **Unknown ids: find the cause.** Check how `protocol.py` presents reason ids to each panelist (~lines 40–60 and the round-k message builder). Possible causes:
  - models cite their own ids;
  - models cite ids from a round they were not shown;
  - the id format invites a variant, e.g. `A-r0-1` vs `A-r0-0` numbering.

  If the presentation is ambiguous, make it explicit: list the citable ids, and say they cannot cite their own. Do not change the protocol itself.
- R5 **Ablation re-run support** (`calibration/panel_ablation.py`, `scripts/evaluate_panel_ablation.py`):
  - The panel arm's cache must be invalidated while the single-model vote cache (G1/G2) is reused. Move the old `g4_panel` caches to `data/calibration/panel-ablation.stale-panel-20261130/` (git-ignored like the rest), or key the panel cache by a `PANEL_PROTOCOL_VERSION`; choose the cleaner option.
  - Results go to `docs/results/panel-ablation.v2.{json,md}`, and v1 stays untouched. The md states that the G1/G2 samples are reused from the v1 run and that the panel arms were re-run after this fix.
  - Add per-seat normalisation counts and retries to the abstention section.
  - Use a panel concurrency of 2 for the re-run, as an option or default.
- R6 **Out of scope:**
  - models and seats;
  - rounds, stop rule, verdict and evidence rules;
  - the substance of the prompts beyond R4's id presentation;
  - guardrail files: another task is editing `socionics_agent/guardrails/judge.py`, `scripts/evaluate_guardrails.py` and `tests/test_guardrail_*`.

## Acceptance criteria

- [ ] Unit tests with fake clients cover:
  - 429 then success → valid, `retries == 1`;
  - 451 → abstain with no retry;
  - each R2 normalisation, with the record;
  - an unknown ref dropped while a valid change survives;
  - a change with no valid evidence still repaired or abstained;
  - the R3 fix for the observed failure shape;
  - G1/G2 cache reuse with the panel arm invalidated.
- [ ] The full suite is green (the flaky `test_turn_trace` may be re-run alone).
- [ ] The report gives the R3 and R4 root causes, with counts or evidence. It does not quote any respondent text.
- [ ] The main session runs the live re-run after review: `--subset frozen --runs 2` with panel concurrency 2.
