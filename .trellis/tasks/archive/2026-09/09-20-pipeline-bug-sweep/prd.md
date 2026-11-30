# Interview pipeline bug sweep

## Goal
Close the small known defects left by the interview and element-evidence tasks, then finish and archive the
paused task `09-19-natural-interview-flow`.

## Background
Sources: `.trellis/spec/backend/element-evidence-pipeline.md` "Known gaps",
`.trellis/tasks/09-19-natural-interview-flow/implement.md` "Pause state" and the trellis-check notes.
Independent of the configuration and Bayesian tasks; may run in parallel with the configuration task
(different files: natural_flow / extractor retry count / probe_bank / store tests vs cli / config).

## Requirements
- B1 Final review: while `awaiting_final_review`, a conversational reply may be statement-only; the appended
  review question is the single question of the turn.
- B2 `_bounded_retry_count` clamps to 1 while validating 0–5: validate 0–1 and document the env var, or
  honour up to 5; pick honour (the clamp was an undocumented latency workaround) with a warning observe when
  > 1.
- B3 Denial with an out-of-range `target_index` refuses (clarification question) instead of falling back to
  the newest fact.
- B4 Probe bank loader: markers must not end with `?`/`？`, must be ≤ 60 chars, must not equal any
  `prompt_zh`; re-draft `leading_vs_creative` (main session runs the live script), rebuild, repin.
- B5 Regression test for the drain commit-failure trade-off (store.save raising during a drain leaves state
  unchanged and the pending id re-submits on resume).
- B6 `12` from the paused task (inference deferral) is obsolete (no synchronous inference); close it in the
  paused task's notes. Resume and finish the paused task `09-19-natural-interview-flow` (its defects 1 and 2
  are already resolved, 3 is B1) and archive it.
- B7 Spec: remove resolved items from "Known gaps"; add regression suites to the list.

## Acceptance criteria
- [ ] AC6 B1–B5 each covered by a test; paused task archived; full suite passes;
      `python3 -m compileall -q socionics_agent scripts` clean.
- [ ] Probe bank rebuilt and digest repinned after the main session's live re-draft; coverage report clean.

## Out of scope
New features; judge calibration; configuration moves.
