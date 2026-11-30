# Element-signal probe on the 24Q corpus

Parent task. It owns the source requirements, the child-task map, the pre-registered decision table, the
cross-child acceptance criteria and the final integration review. It has no direct implementation work;
start the child that owns the next deliverable, never this task.

## Source requirements (owner, 2026-10-06)

- S1 The owner judged the current direction to be off: typology tests (MBTI-style, LLM or entertainment)
  have low retest reliability, partly because of questionnaire quality and partly because of the testing
  method; dichotomies capture little; Socionics is a theory of information elements, so "if a sentence
  carries an information element we should be able to identify it in some way"; RAG + LLM works poorly.
  Asked whether the next step is fine-tuning or something else.
- S2 Agreed direction: do not fine-tune now. First establish whether, and where, the questionnaire text
  carries element signal. Owner: "可以利用当前数据先验证llm是否可以产生重复的相同的元素信号" — use the existing
  data to check first whether the LLM can produce the same element signal repeatedly.
- S3 Order agreed: the labeler and its repeatability (layer 1) first; look at reliability before deciding
  whether to continue to validity, specificity and aggregation (layers 2-4).

## Background evidence

- Element-observation route, development partition (`09-20-bayes-24q-calibration/implement.md`, "Final
  development-partition results"): Bayes theory prior hit@1 0.097 / hit@3 0.292, LLM judge on observation
  profiles 0.129 / 0.314, chance 0.063 / 0.188. Attitude x block chi-square 8.6 (df 12, independent);
  dimension x level 24.5 (df 12, weak, theory-consistent); 94% of observations name the question's own
  element; dimension marker unknown in 55% of observations.
- B0 direct reading of the 24 answers on the frozen 20: 8/20 top-1 (`handoff-context-assembly.md`).
- The judge varies strongly run to run on the same evidence (`.trellis/spec/backend/element-evidence-pipeline.md`,
  Known gaps).
- Literature context: `08-27-socionics-agent-project-draft/research/2026-09-21-*.zh.md` and
  `2026-09-23-cold-retest-stability-and-explanation-survey.zh.md`.

## Model A bit decomposition (computed 2026-10-06 from `socionics_agent/model_a.py`, registry v0.2)

For any element X, its position in a type splits into three pairwise-independent binary attributes, each
equal to one type dichotomy:

| Attribute of X | Positions | Equivalent type dichotomy | Example, X = Ti |
|---|---|---|---|
| strong | 1, 2, 7, 8 | Jungian dichotomy of X's class (logic/ethics or intuition/sensing) | Ti strong ⇔ logical type |
| valued | 1, 2, 5, 6 | quadra pair: merry/serious for T/F elements, judicious/decisive for N/S elements | Ti valued ⇔ Alpha or Beta |
| high-in-block | 1, 3, 6, 8 | type attitude equals X's attitude | Ti high-in-block ⇔ introvert |

Derived, not independent: dimension = strong x high-in-block (4D strong+high, 3D strong+low, 2D weak+high,
1D weak+low); mental ring = (strong == valued) ⇔ static/dynamic. One element's position leaves 2 of 16
types.

Consequences used by both children:

- Each answer gets three hidden binary labels computed from the consensus type, no human annotation.
- In the 2,265 corpus answers the eight positions occur 281-285 times each: labels are balanced by
  construction, because every type places each element in exactly one position and each element has about
  three questions.
- The 24Q measures each type bit redundantly: logic/ethics through strength on 12 T/F answers (q07-q12,
  q19-q24), intuition/sensing through strength on 12 N/S answers (q01-q06, q13-q18), extraversion/
  introversion through high-in-block on all 24, merry/serious and judicious/decisive through value on 12
  each. q06 (Si+Se) and q14 (Ne+Ti) have two primary elements.

## Child map

| Child | Deliverable | Order |
|---|---|---|
| `10-06-element-signal-labeler` | Per-answer labeler, k-repeat runner, perturbation runs, reliability report (layer 1). Sequence: pilot on draft rubric, owner rubric review, full and perturb runs | First |
| `10-06-element-signal-analysis` | Validity, element specificity, structural check, aggregation and split-half, deterministic embedding control, final decision report (layers 2-4) | After the owner has reviewed the labeler's full reliability report and decided to continue |

## Shared constraints

- C1 Development partition only (`socionics_agent.calibration.corpus.load_partitions()["development"]`,
  77 records, 74 unique respondents). The frozen 20 and the excluded record are never loaded by either child.
- C2 Hidden labels are derived from `reference_label` with `model_a.position_of` (registry v0.2) inside the
  analysis child only. The provider never receives a type, a label, a respondent id or another answer.
- C3 Respondent text and per-answer results live only under the git-ignored `SOCIONICS_CALIBRATION_DIR`
  (default `data/calibration/`). Reports carry no respondent text.
- C4 Configuration goes into `.env` / `.env.example` with comments; CLI flags only for per-invocation choices.
- C5 No live provider run starts without the owner's explicit go-ahead. Pilot, report, stop.

## Pre-registered decision table

Fixed before any live run; the final report must map the outcome to exactly one row.

Thresholds:

- Reliable: for the key fields (strength, value, and each of EX/NR/ST/TM) single-run nominal Krippendorff
  alpha >= .80, or the k-run vote share reaches reliability >= .80 (ICC(2,k) on 0/1 votes) with k <= 5.
- Valid: at least one bit's person-level AUC beats the person-level permutation null (types shuffled across
  respondents, each respondent's answers kept together, 1,000 permutations) at p < .01.
- Element-specific: AUC(a) - AUC(b) has a 95% person-resampled bootstrap CI that excludes 0, where (a)
  predicts a bit from the attribute it is theoretically tied to and (b) predicts it from the same judgement on
  elements whose attribute is independent of that bit (see the analysis child).

| Outcome | Conclusion and next step |
|---|---|
| Reliable, valid and element-specific | The per-element route holds: freeze the rubric, feed the posterior, then consider distillation or fine-tuning for cost and determinism |
| Reliable but not valid | The rubric measures something else consistently; revise the rubric, more sampling will not help |
| Not reliable | Fix the labeler first (finer observable features, better anchors, averaging); validity is not interpretable yet |
| Valid but not element-specific | Drop sentence-level element reading; move to person-level holistic typing |
| No signal from either the LLM or the embedding control | Questionnaire text does not carry position information; invest in interview elicitation instead |

## Cross-child acceptance criteria

- [ ] AC-P1 Both children's reports exist under `data/calibration/reports/`, carry no respondent text, and
      record the labeling contract version, the rubric version/digest, the model and the reasoning effort.
- [ ] AC-P2 The final decision report states which row of the decision table applies, with the numbers
      behind each threshold.
- [ ] AC-P3 A test proves the frozen and excluded records are never read by either child's tooling.

## Out of scope

Fine-tuning, LoRA or distillation; changes to the product runtime, interview or report; interview text (this
probe covers questionnaire text only); real cold retest data; refitting or freezing Bayesian confusion tables.
