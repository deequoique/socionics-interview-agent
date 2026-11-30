# Implementation plan (parent)

The parent has no direct code work except the final integration review. Execute children in this order;
each child is started, implemented (Sonnet `trellis-implement`), checked, and committed on its own.

1. `09-19-model-a-registry-v2` — registry v0.2 + loader + tests.
2. `09-19-element-observation-ledger` and `09-19-probe-bank` — independent; may run in parallel worktrees.
3. `09-19-deferred-judge-planner` — after 1 and 2.
4. `09-19-typing-evaluation` — after 3.
5. Parent integration: live smoke with the openai adapter (script in scratchpad pattern from the previous
   task), PA1–PA5 evidence, spec update (`.trellis/spec/backend/` new guide `element-evidence-pipeline.md`
   + index row), commit.

Validation commands (every child): `python3 -m pytest tests -q`; `python3 -m compileall -q socionics_agent`.

Commit ordering note: the working tree carries the paused `09-19-natural-interview-flow` changes plus older
`09-10` leftovers. Before starting child 1, decide with the owner whether to commit the natural-flow work
first (recommended: yes, as its own commit) so child commits stay reviewable.

## Integration record (main session, 2026-09-19)

Commits: registry v0.2 `0360412`; ledger `c32f6d5`; probe bank `a6c9a91` + `bc607d9`; judge/planner `f88458d`,
`cb16b3d`, `8bde9a6`; evaluation + cross-child fixes `9af2e73`. Suite: 697 tests.

Cross-child acceptance evidence:
- PA1 (no judge call before the gate, one call per trigger): `tests/test_deferred_judge_planner.py`
  (`JudgeFailureTests`, `MirrorTopTwoSecondJudgementTests`, `RapidProfileChangeNeverStarvesTheJudgeTests`);
  live smokes 4–6 show `judge_submit` only after `gate_open=True`.
- PA2 (latency): live smokes 4 and 5, per turn 15–26 s with provider ping 2.5–4.5 s; stage medians
  routing 4.0 s, extraction 11.7–12.5 s, expression 2.8–4.1 s; no judge/observation call on the turn path
  (`judge_poll`/`observation_poll` medians 0 ms). Earlier baseline (natural-flow smoke 2, same provider):
  13–45 s per turn. Within the 1.2× bound at the median; provider variance dominates (smoke 3 ran 3× slower
  across all stages including unchanged routing).
- PA3 (honest undecided): smoke 4 final report `undecided_between ["ILI","LIE"]`; evaluation seed
  `insufficient` → `undecided`, `judgement_count=0`; `uncovered_contrasts` listed in the final report.
- PA4: `python3 -m pytest tests -q` → 697 passed; `python3 -m compileall -q socionics_agent scripts` clean.
- PA5 (X1–X5): checked per child by `trellis-check` reports with file:line evidence; spec guide
  `.trellis/spec/backend/element-evidence-pipeline.md` records the contracts and known gaps.

Open follow-ups (tracked in the spec guide "Known gaps"): probe paraphrase quality for 24Q reflective items;
commit-failure trade-off in background drains has no regression test; one corrupt contrast item
(`probe_authored_ti_leading_vs_creative_01`) pending a marker-shape loader rule and re-draft; Bayesian
posterior deferred by decision D2.

Sixth live smoke (after `9af2e73`): gate opened at 9 events / 22 observations with all eight elements observed;
judge submitted three times under rapid profile changes, two judgements recorded and none lost
(LIE 0.78 / LSE 0.15 / EIE 0.07, then LIE 0.43 / SEE 0.35 / LSE 0.22); the second landed through the finish
wait (13 ms). Leader stable but margin 0.08 < 0.15 → `undecided_between ["LIE","SEE","LSE"]`. Per turn 17–36 s,
provider ping 2.0–2.2 s. New known gap: judge run-to-run variance is large (smoke 4 ranked ILI first on the
same stories; smoke 6 LIE 0.78 then 0.43 with one extra observation). The two-judgement convergence rule
prevents premature conclusions, but conclusion quality needs calibration work (repeat sampling, score
calibration, or the deferred Bayesian layer).
