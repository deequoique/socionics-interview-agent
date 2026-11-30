# Deferred judge, convergence rule and probe planner

Parent: `09-19-element-evidence-typing` (design §5–§6). Depends on: registry-v2, element-observation-ledger,
probe-bank. Complex: `design.md` + `implement.md` at start.

## Goal
Judge the type only when the gate opens, off the turn path, with citations; drive the next question from the
gate and the judgement; conclude honestly, including "undecided".

## Requirements
- R1 Judge contract v2 (`socionics_agent/interview/judge.py`): request/response per parent design §5,
  strict JSON schema, validation (types, cited observation ids, contrast consistent with frozen stacks).
  Deterministic judge for tests.
- R2 `JudgeRunner` (single worker thread): submit on gate-open or contrast-probe answer; poll at turn start;
  `Judgement` appended to `InterviewState.judgements`; audits `judgement_recorded` / `judgement_failed`;
  failures silent to the user; resume re-submits a pending trigger. Static theory tables first in the prompt.
- R3 Remove the synchronous per-acceptance `_run_inference` call from the interview flow; keep
  `InferenceState`/theory adapter v1 importable for legacy callers and `:retry` mapped to "re-submit judge".
- R4 `convergence.decide(judgements, profile, probes_answered) -> concluded | undecided | continue(next_probe)`
  with parent §5 thresholds as parameters.
- R5 Planner priority: open draft field → element probe for `GateResult.next_probe_targets` → contrast probe
  for top-2 → generic forward question. Probe prompts reach `compose` as `ExpressionIntent(kind="probe")`;
  a probe is marked answered when the next accepted fact (or reflective answer) yields an observation on its
  element.
- R6 Reflective probe answers (`prompt_style=reflective_open`) may yield `ElementObservation`s with
  `source_kind=reflective_probe` and weight 0.5 in the profile, but never an `EventFact`.
- R7 Final report on completion: concluded type or `undecided_between`, per-element attitude/dimension
  counts, uncovered contrasts, judgement history; user-facing closing text still label-free unless the owner
  enables `--reveal-type`.

## Acceptance criteria
- [ ] Deterministic run: no judge call before the gate opens; judge called once when it opens; its result
      is visible to the planner on the following turn; a contrast probe for top-2 is asked next.
- [ ] Judge failure → `judgement_failed` audit, reply is still a question, retried on next trigger.
- [ ] Two identical leaders with margin 0.2 and no available probe → `concluded`; leader flipping 4 times →
      `undecided`; 12 events without conclusion → `undecided_between` in the final report.
- [ ] No user-visible text contains type codes or element names (existing validator tests extended).
- [ ] Turn path never waits on the judge thread (test with a judge that sleeps 5 s: turn returns < 1 s with
      deterministic fixtures).
- [ ] Full suite passes.
