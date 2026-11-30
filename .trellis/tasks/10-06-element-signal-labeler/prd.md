# Per-answer element-signal labeler and repeatability

Child of `10-06-element-signal-probe`. Read the parent `prd.md` first: source requirements S1-S3, the Model A
bit decomposition, shared constraints C1-C5 and the pre-registered decision table all apply here.

## Goal

Answer the owner's question "can the LLM produce the same element signal for the same answer repeatedly?"
on the 24Q development partition. Build a labeler that reads one answer at a time and rates how the
respondent handles the question's element, run it several independent times per answer and under
controlled perturbations, and report reliability per field and per question. This child does not look at
type labels at all; validity belongs to `10-06-element-signal-analysis`.

## Requirements

- R1 Unit of labeling: one development-partition answer (respondent x question) whose question has theory
  metadata. The provider receives only the question text (`core_24q.v1`), the question's element X (first
  entry of `primary_elements`), the answer text and the fixed rubric. Never a type, a label, a respondent id,
  a file name or another answer by the same respondent.
- R2 Output fields per answer, under a versioned strict-JSON contract:
  - strength: one of strong / weak / cannot judge, against anchored descriptions;
  - value: one of valued / unvalued / cannot judge, against anchored descriptions;
  - parameters EX / NR / ST / TM: present or absent, using the definitions in
    `core_24q.theory-metadata.v1.json` `parameter_definitions`;
  - a verbatim evidence span for every strength/value judgement other than cannot judge and for every
    present parameter.
  A span that is not verbatim (checked with `locate_verbatim_span`) turns that field into missing, never
  into a value, and is counted. Owner decision (2026-10-06): "如果5分制的话会不会很难一致。只评价强弱和无法判断三个方向就行吧"
  — three-way choices replace 1-5 ratings, for value as well as strength; graded information comes back as
  the vote share across the k repeats (for example 3 of 5 runs say strong).
- R3 The rubric (instructions, per-element anchors for strength and value, an alternative wording for the
  paraphrase perturbation, and the dimension rule) is a versioned, committed data file with a digest that is
  stored with every result. Owner decision (2026-10-06, "先跑试点再审"): the main session drafts v0.1 and
  the pilot runs on it unreviewed; the owner then reviews every anchor and the dimension rule with the
  pilot's per-field and per-question reliability in hand, on a review page with per-item pass /
  needs-improvement controls and notes that the main session can read back. The full and perturb stages
  run on the reviewed rubric (a new version when anything changed), so cached runs are keyed by rubric
  version and pilot runs under an older version are never mixed into a newer report.
- R4 Dimension is derived in code, never asked of the model: the highest present parameter (TM 4D, ST 3D,
  NR 2D, EX 1D, none = missing). Two variants are stored: `raw` (all present parameters) and `strict`
  (parameters in the question's `explicit_demands` ignored, so the question's own demand is not counted as
  the respondent's dimension).
- R5 Repeat runs: k independent calls per answer (default 5, from env), same model, reasoning effort and
  temperature as the product configuration; resumable cache, concurrency and failure log in the style of
  `scripts/extract_24q_observations.py`; no respondent text in logs.
- R6 Stages, each a separate owner-approved invocation that stops when done:
  - pilot: 10 development respondents chosen by a fixed seed, at most one per type, all their answers;
  - full: all development respondents;
  - perturb: a fixed seeded subset of 300 answers stratified by question, 3 repeats per variant.
- R7 Perturbation variants: V1 rubric reworded with equivalent meaning; V2 anchor order and parameter order
  reversed/shuffled; V3 answer text paraphrased once by the provider (meaning-preserving, same language,
  cached) and then labeled; V4 a second model named in env, skipped with a note when unset.
- R8 Reliability report (JSON + short markdown) under the calibration reports directory, with no respondent
  text. Per field (strength, value, each parameter, dimension raw/strict), overall and per question:
  - Krippendorff alpha with the runs as raters and missing allowed (nominal for strength, value and
    parameters; ordinal for dimension);
  - share of answers where all k runs agree, and where at least k-1 agree;
  - reliability of the k-run vote share (ICC(2,k) on the 0/1 votes of complete answers, with the number of
    answers used) and the Spearman-Brown estimate of the repeats needed to reach .80;
  - cannot-judge rate, abstention inconsistency (some runs cannot judge, others judge) and non-verbatim rate;
  - output distribution (share of each choice, parameter presence rate).
  Per perturbation variant: majority-vote agreement with the baseline, nominal alpha with the variant's
  and the baseline's majority as two raters, and the mean vote-share difference. The report records the
  contract version, rubric version and digest, model, reasoning effort, k, stage and unit counts, and states
  which reliability threshold of the parent's decision table is met.
- R9 Reliability statistics are a small pure-Python module with no new dependency and no I/O.
- R10 New configuration lives in env with comments in `.env.example`: repeat count, labeling reasoning
  effort (a new stage that inherits the default), optional second model. Worker count reuses
  `SOCIONICS_CORPUS_WORKERS`.

## Acceptance criteria

- [ ] AC1 Deterministic tests with a fake provider: a labeling request contains only the contract, question
      text, element, rubric and answer text; no type, label, respondent id or other answer appears in it.
- [ ] AC2 A non-verbatim span makes its field missing and increments the non-verbatim count; a choice
      outside the allowed set or a malformed payload fails closed for that call and is logged without respondent text.
- [ ] AC3 Dimension derivation: unit tests cover every highest-parameter case, the empty case, and the
      strict variant ignoring `explicit_demands`.
- [ ] AC4 Re-running a stage skips every cached (rubric version, answer, variant, repeat); an interrupted
      run resumes; a cached run whose rubric digest differs from the loaded rubric of the same version is
      an error; the failure log carries ids, codes, exception class and timings only.
- [ ] AC5 Krippendorff alpha (nominal, ordinal, interval) reproduces the worked example in Krippendorff
      (2011) and ICC(2,1)/ICC(2,k) reproduce the Shrout & Fleiss (1979) example, within 1e-3.
- [ ] AC6 The frozen and excluded records are never loaded by the runner (test with a synthetic manifest).
- [ ] AC7 Pilot stage on rubric v0.1, after owner go-ahead: produces a reliability report for the 10 pilot
      respondents, then stops; the main session reports results and the measured cost per call.
- [ ] AC8 Rubric review: the owner's per-anchor verdicts are recorded and read back; the rubric is revised
      into a new version (or v0.1 is confirmed unchanged) before any full-stage call.
- [ ] AC9 Full and perturb stages on the reviewed rubric, after a separate owner go-ahead: produce the
      development-partition reliability report including every configured perturbation variant; no run
      from another rubric version enters it.
- [ ] AC10 `python3 -m pytest tests -q` and `python3 -m compileall -q socionics_agent scripts` pass.

## Out of scope

Comparing labels with types (analysis child); the embedding control (analysis child); changing the existing
observation extractor, the interview runtime or the product report; interview transcripts.
