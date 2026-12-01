# Panel ablation on the 24Q corpus

Child of `11-27-ca6123-course-adaptation`. Owner decisions D2 and D6 apply. Metric priority follows the project direction: cold retest stability first, agreement with reference labels second.

## Goal

Answer "does the discussion actually help?" with a controlled comparison on the local 24Q questionnaire corpus. The result is the evaluation table for the course's Learn section.

## Ordering

Needs `11-27-review-panel`.

## Requirements

- R1 Data: the 77 respondents in `data/normalized` (agent-visible answers and evaluator labels). The data stays local. Documents are built with `context/build_questionnaire.py` and rendered with the panel render (question text kept, element tags removed, type codes masked). All groups use the same documents.
- R2 The groups:

  | Group | Method |
  |---|---|
  | 1 | GPT, 1 sample |
  | 2 | GPT, 5 samples with a vote |
  | 3 | Panel round 0 only, majority vote, at no extra cost |
  | 4 | Full panel with discussion |
  | Baseline | Always predict the most frequent type |

  Group 1 is taken from group 2's first sample. Reusing `data/calibration/24q_direct` for group 2 is allowed only if its prompt and model match; record the decision.
- R3 Metrics:
  - **Stability**: run groups 2 and 4 twice, independently; report the verdict-agreement rate (headline).
  - **Discussion dynamics**: number of position changes, wrong→right and right→wrong changes, agreement before and after discussion.
  - **Reference agreement**: exact 16-type agreement and top-3 hit rate, overall only, never per type, because several types have a single respondent.
- R4 Cost control: a per-invocation option limits the run to the 20-respondent frozen subset. Progress and failures are logged. Interrupted runs resume without repeating completed calls.
- R5 Outputs: aggregate JSON and a markdown table committed under `docs/results/`. Raw per-respondent outputs stay under the git-ignored calibration directory. A test asserts that the committed aggregates contain no answer text and no respondent IDs.
- R6 Live runs need the owner's approval.

## Acceptance criteria

- [ ] Offline, fake panelists on synthetic documents produce the full aggregate format, including discussion dynamics.
- [ ] The resume test passes: a second invocation after an interruption issues no duplicate calls.
- [ ] The privacy test on the committed aggregates passes.

## Out of scope

Prompt tuning on this corpus; per-type analysis; MBTI data.
