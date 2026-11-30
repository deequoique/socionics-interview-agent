# Element-Evidence Pipeline

Contracts for the element-observation ledger, sufficiency gate, probe bank, and deferred judge/convergence/planner that replace synchronous per-event theory inference. See `./conversation-first-interview.md` for interview-runtime rules (drafts, present-and-continue, `compose`/`validate_expression`, resume) — not duplicated here. Line numbers drift as other agents edit code; they anchor intent, not exact positions.

Sources: `.trellis/tasks/09-19-element-evidence-typing/{prd,design}.md`, `09-19-element-observation-ledger/design.md`, `09-19-probe-bank/design.md`, `09-19-deferred-judge-planner/design.md` (+ both Amendments), `09-20-bayes-shadow-posterior/{prd,design}.md`.

## Registry and vocabulary

Model A v0.2 (`data/rules/model-a-structure.v0.2.json`, `socionics_agent/model_a.py`) is **frozen for runtime**: `type_function_mapping.status == "frozen_for_runtime"` gates whether `_build_registry` parses `stacks`; each of the 16 is a distinct permutation of the 8 elements, ego-letter-consistent. API: `stack(type)`, `position_of(type, element)`, `contrast(type_a, type_b)`, `digest()`. v0.1 stays for legacy 24Q/`interactive`/`graph-interactive`, untouched. Shared enums live only in `theory_vocab.py`: `ELEMENTS`, `POSITIONS` (8, leading→demonstrative), `STRONG_POSITIONS`/`WEAK_POSITIONS`, `ATTITUDES` (5, incl. `unclear`), `DIMENSION_MARKERS` (5, incl. `unknown`), `LIFE_DOMAINS` (6).

## Element observation ledger (`interview/observations.py`)

`ElementObservation` is a **separate, append-only** ledger keyed by `confirmation_id` (`source_kind="event_fact"`) or `anchor_turn_id` (`source_kind="reflective_probe"`), never both; it never alters `EventFact` content, acceptance, or withdrawal. `evidence_span` must locate as an exact substring of a source turn ignoring whitespace/punctuation (`locate_verbatim_span`); a span matching only after normalization is rewritten to the exact substring, one still unlocatable is dropped (`observe("observations","span_not_verbatim")`) without blocking the owning fact — applied identically at accept time, in the observation drain, and for reflective probes.

Liveness is **derived, never stored**: an `event_fact` row is excluded once its fact is superseded/denied — this is how withdrawing a fact withdraws its observations. A `reflective_probe` row is never withdrawn by fact denial but drops once a live `event_fact` observation covers the same element (no double-counting its 0.5 weight). `build_profile(observations, confirmed_facts, event_life_domains) -> ElementProfile` is pure: per-element attitude/dimension counts, `event_count`, `probe_count`, `mean_confidence`; `profile_digest` = sha256 of a projection with **no** spans or ids (`evidence_spans` stays in-process, feeding the judge request only, never `to_safe_dict()`). Corrections (`rebase_observations_for_revision`) drop an observation cited by the corrected field's *old* value; survivors are re-minted under the new `confirmation_id`; the extractor is not re-invoked.

## Sufficiency gate (`interview/sufficiency.py`)

`gate(profile, params, last_judgement=None, *, position_lookup=model_a, asked_probe_counts=None, contrast_lookup=model_a, asked_contrast_keys=None) -> GateResult`. `open` iff:
1. `total_events >= min_events` (5). 2. `distinct_domains >= min_domains` (3).
3. `elements_covered`: every element has ≥1 observation with attitude ≠ `unclear`, **or** ≥2 probes actually *asked* for it via `asked_probe_counts` (resolved from `progress.asked_probe_ids` through the bank — never `ElementStats.probe_count`, which would count reflective observations instead). Failing elements feed `next_probe_targets`.
4. `top2_contrast_covered` (only when `last_judgement` given): take `contrast_lookup.contrast(top1, top2)` (default `model_a`, ordered sharpest-first: attitude flip, then dimension distance). Satisfied when EITHER (a) one of the first three entries' elements already has a live observation with attitude ≠ `unclear` or dimension marker ≠ `unknown`, OR (b) `asked_contrast_keys` contains the single top entry's contrast key. Defect fix: the old clause required a strict strong/weak position split, which mirror, quasi-identical and extinguishment relations can never satisfy (their strong/weak sets are identical), permanently stalling the gate for exactly the confusable pairs where a second judgement matters most. `position_lookup=None` or `contrast_lookup=None` makes this **fail**, never "skip" — conservative by construction. `missing`/`next_probe_targets` name the top-ranked uncovered element as `top2_contrast:<element>`.

## Probe bank (`probe_bank.py`, `data/question-banks/probes.v0.1.json`)

- `role` ∈ `element_probe | contrast_probe`; `contrast`/`attitude_contrast`/`dimension_contrast` non-null only for `contrast_probe`, and at least one of the latter two non-null with `a != b` (`leading_vs_creative` requires `dimension_contrast == {temporal_framing, situational_adaptation}` since two strong positions aren't attitude-separable).
- `prompt_style` ∈ `situational_open | reflective_open | task`; **`task` items are excluded from `select(...)` by default** — a live-exercise item never surfaces as an ordinary conversational probe.
- `contrast_key` = `"<element>:<position_a>_vs_<position_b>"`; 32 keys (8 elements × 4 contrasts) frozen in `CONTRAST_KEYS`.
- `prompt_zh`/markers must pass `label_safety.contains_probe_label_leak` (type code, element code, E/I term, bare "类型"/"功能位", or a function word near "功能"/"元素") — enforced at ingestion (`build_probe_bank.py` refuses a failing item, self-validates its output) and at load. `contains_type_label` is the same regex `conversation_provider`'s `_labels_and_ids_are_safe` uses.
- An `expected_observations` marker must also pass a shape check (`probe_bank._validate_marker_shape`, enforced across the whole bank in `ProbeBank.from_dict`): it must not end with `?`/`？`, must be ≤ 60 chars, and must not equal any item's `prompt_zh` verbatim — a marker names what the ledger records observing, never a question to put to the user. `draft_contrast_probes.py`'s per-key post-validation runs the same check on freshly drafted items (against that key's own prompts) before they ever reach `build_probe_bank.py`, so a re-draft cannot reintroduce a probe-shaped marker.
- Bank is pinned (`EXPECTED_PROBE_BANK_SHA256`). `build_probe_bank.py` is a **deterministic merge only** (no network/LLM) of upstream fragments (24Q import, Augusta translation, contrast drafting — those are LLM-assisted, never run in tests/CI). `review.status` ∈ `imported | needs_review | reviewed`; unreviewed items still load. `coverage_report()` flags a key under 3 items.

## Judge contract v2 (`interview/judge.py`)

`Judgement`: `top3` — 3 distinct types, non-increasing scores; `pairwise` — exactly 2 notes, first always `top3[0]`/`top3[1]`, second either `top3[1]`/`top3[2]` or `top3[0]`/`top3[2]` (both pairs still validated as drawn from `top3`, fail-closed); each note's reported `contrast` is checked against `model_a.position_of(...)` and, on a mismatch, silently overwritten with the computed value rather than rejected (`observe("judge", "contrast_corrected")` — live finding: the frozen stacks are the source of truth, not the model's recall of them); `undecided_between` is `None` or ≥2 types ⊆ `top3`; `cited_observation_ids` is normalised to the union of what was reported and every pairwise note's `evidence_observation_ids` (a judge citing evidence only inside a pairwise note is no longer rejected for omitting it at the top level) and must be non-empty after that union. `_validate_judgement` requires every cited/pairwise id to be in `live_observations(...)` at validation time. `build_request` fixes key order for prefix caching: static `theory_tables` (16 frozen stacks, `model_a.digest()`) → `output_schema` → `element_profile` (counts and every live observation's id/attitude/marker/`evidence_span[:40]`) → `fact_summaries` (≤40 chars/field) → `previous_judgement`.

`JudgeRunner`: single-worker `ThreadPoolExecutor`. `submit()` never blocks **and never abandons a running future** (live defect: cancelling a not-yet-started future or orphaning a running one under frequent profile churn could starve the judge forever — a `judge_submit` on every profile change with no `judgement_recorded`/`judgement_failed` ever landing). At most one future is ever in flight: if nothing is in flight, `submit` starts it; if one is already in flight (running, or finished but not yet delivered via `poll`), the newest `(trigger, request)` replaces any previously stashed `_wanted` and is returned unstarted — no request is ever silently dropped once stashed. `poll()` is non-blocking, returns a completed result at most once, and — when the delivered trigger differs from the currently wanted one — immediately starts the wanted submission so the freshest profile is judged next; never touches `InterviewState`. `in_flight`/`wanted_trigger` expose this for the coordinator/tests.
- Submission (`_maybe_submit_judge`): one digest check subsumes both gate-open and probe-answered triggers — submit iff `gate_result.open and profile.profile_digest != state.last_judge_attempt_digest`; the digest records on every attempt (success or failure), so a failure retries on the next profile change, never every idle turn. `pending_judge_trigger` is set to this trigger on every submit call regardless of whether the runner started it immediately or merely stashed it as wanted — "pending" means "wanted or in-flight", not "actively running".
- Draining (`_drain_judge_runner`): polled first in `handle_user_input`/`submit_narrative`/`start()`, after `_drain_observation_runner` in the same call (so a same-turn observation merge can open the gate and be seen by this drain too). Success appends a `Judgement`, audits `judgement_recorded`; failure audits `judgement_failed` with a safe code. A drained judgement is recorded even when the profile has since moved on further (it is still a valid judgement of a past state; `convergence.decide` only reads the judgement sequence). `pending_judge_trigger` clears only when the runner has nothing left in flight or wanted afterward — if delivering this result immediately started a newer wanted submission, the trigger stays set for the next drain (or the finish-time wait below).
- Resume: a loaded `pending_judge_trigger` rebuilds the request and resubmits immediately.
- **Finish wait**: the turn path otherwise only ever polls the judge non-blockingly, but `_finish` (no facts left to review) and `_close_review` (closing the final review) are the one exception — the only place the turn path may wait, and only because the user is ending. Each calls `_await_judge_before_finish`, which polls/drains every 0.2s up to `SOCIONICS_JUDGE_FINISH_WAIT_SECONDS` (default 25, `0` disables) so an in-flight/wanted judgement gets a bounded chance to land — recorded through the normal drain — before the closing report is built; a timeout leaves `pending_judge_trigger` set and the report reflects whatever judgements already landed. Logs `observe("judge_finish_wait", "ok"|"timeout", elapsed_ms=...)`. `safe_summary()` additionally exposes `judge_in_flight: bool` (coordinator-level; `InterviewState` itself has no runner access).

## Background observation extraction (`interview/observation_extractor.py`)

Observations are **not** extracted inside the fact-extraction call (live defect: embedding them there starved coverage and slowed the slowest stage). `element_observations` is nullable in the fact schema (`null`→`[]`); a fixture still supplying real observations keeps working. `ObservationRunner` is the same single-worker shape as `JudgeRunner` but **one future per `confirmation_id`** (several facts per turn); `poll()` drains every completed future. `_accept_candidate` submits one request per accepted `event_fact`, recording the pending id. `_drain_observation_runner` runs first at every turn entry, before `_drain_judge_runner`. A result for a fact no longer active is dropped silently; a non-verbatim span is dropped; the rest merge and audit `observations_recorded`/`observations_failed` (safe code) — never a user-facing error.

**Commit-failure trade-off**: both drains `try: self._commit(...) except Exception: pass`. `_commit` saves to the store *before* updating `self.state`, so a save failure leaves `self.state` unchanged and the already-consumed poll result is lost until the next profile change or a resume (which resubmits from the still-pending id persisted on the old state). Accepted: the turn's own commit still enforces durability; a background drain must never raise to the user.

## Convergence and planner (`interview/convergence.py`)

`decide(judgements, profile, *, probe_available, margin_delta, params)`: `continue` if <2 judgements; `concluded` when the last two share `top1`, margin ≥ 0.15, and either no contrast probe remains for top-2 or the margin moved < 0.03 since the previous judgement; `undecided` when `total_events` ≥ 12 or the leader changed > 3 times; else `continue`. `select_probe(...)`: element probe for the first uncovered `next_probe_targets` (preferring `situational_open` over `reflective_open`) → else a contrast probe for `model_a.contrast(top1, top2)[0]` (judgement exists, not concluded) → else `None`.

Planner priority (`_plan_and_render`): open draft field → element probe, **only once `min_events`/`min_domains` are already satisfied** (`next_probe_targets` cleared while either is missing, else a probe after 1-2 events reads as an abrupt questionnaire jump) → contrast probe for top-2 → generic forward question. A probe reaches the user **only** via `ExpressionIntent(kind="probe", notice=probe.prompt_zh)` → `compose`/`validate_expression` — no type/element names, no characterization, grounded quotes only; fallback is `probe.prompt_zh` verbatim (already validated at bank-load time).

`build_final_report`: `outcome`, `type_code` (top1 iff concluded), `undecided_between`, per-element counts, `uncovered_contrasts` (of 32 keys, unanswered), judgement/event counts — surfaced only via `to_safe_dict()["final_report"]` (`None` while open). The rendered chat closing text stays label-free unconditionally; `--reveal-type` gates only one extra printed CLI line after `:finish`, never the chat reply.

## Shadow posterior

A theory-prior Bayesian posterior over the 16 types, computed alongside the judge but **never read by
the gate, planner, or convergence** — reporting and calibration-data collection only, until a calibrated
table justifies otherwise.

- **Model** (`interview/bayes.py`, pure, imports only `model_a`/`theory_vocab`): for each live observation
  `e = (element, attitude, dimension_marker, source_kind, confidence)`, `position = model_a.position_of(T,
  element)` maps to `block` (`ego`/`super_ego`/`super_id`/`id`, from positions 1-2/3-4/5-6/7-8) and `level`
  (`4D`/`3D`/`2D`/`1D`, from `position_dimensions`); `position_block_and_level(type_code, element, registry)`
  is the one shared helper for this mapping (also used by `scripts/bayes_calibrate.py`). Likelihood
  `L(e|T) = P(attitude|block) × P(dimension_marker|level)`, each a Dirichlet-mean row of
  `data/rules/bayes-confusion.v0.1.json` (`status: theory_prior_uncalibrated`); weight
  `w(e) = tau × (reflective_weight if reflective_probe else questionnaire_weight) × clamp(confidence, 0.3,
  1)`. A `SubstitutionHint` contributes `substitution_weight × log(hint_given_block[block])` instead of a
  likelihood term. `posterior(...)` returns a `Posterior` (probabilities over 16 types, entropy in bits,
  `top3`, `margin`, per-observation log-likelihoods for auditing, `params_digest`) — deterministic, no I/O
  beyond the one cached `ConfusionModel.load()`.
- **Shadow guarantee**: `sufficiency.gate`, `convergence.decide`/`select_probe`, and `_plan_and_render` do
  not import `bayes` (asserted by an import-graph test); with the shadow layer enabled or disabled
  (`SOCIONICS_POSTERIOR_MODE`/coordinator override), every planner/gate/convergence output is byte-identical.
- **Coordinator wiring**: `InterviewCoordinator._recompute_shadow` runs at the end of
  `_drain_observation_runner` and whenever a substitution hint is recorded, in the same transaction as the
  caller's own state change; never raises (a disabled mode or any computation failure just leaves the
  previous snapshot in place, audited `observe("shadow_posterior", "compute_failed")`). The snapshot lands on
  `InterviewState.shadow_posterior` (latest) and `shadow_posterior_history` (capped at
  `SHADOW_POSTERIOR_HISTORY_LIMIT` = 20, oldest dropped first).
- **Substitution hints** (`observations.SubstitutionHint`, additive ledger on `InterviewState
  .substitution_hints`): when an outstanding probe for element X clears — answered by an event, timed out, or
  answered by a non-matching reflective reply — and the clearing turn observed other elements but not X,
  `InterviewCoordinator._check_probe_answer` records a hint (`probe_item_id`, `element=X`,
  `observed_elements`, `turn_id`) and immediately re-runs `_recompute_shadow`. Never recorded when X itself
  was observed (real answer, not substitution) or when nothing was observed at all (no evidence either way).
  Hints are shadow-only evidence for a weak (Super-Ego/Super-Id) position at X; `safe_summary()` exposes only
  a count (`substitution_hints.count`), never spans or turn text.
- **Modes** (`config.posterior_mode()`, `SOCIONICS_POSTERIOR_MODE`, default `shadow`): `shadow` computes and
  stores only; `advisory` additionally surfaces the posterior's top-2 and entropy inside an `undecided`
  `final_report` (`shadow_top2`/`shadow_entropy`); `primary` is refused at config-read time with a
  `ConfigurationError` naming the calibration-report path until that report exists — never silently
  downgraded to `shadow`.
- **Reporting**: `safe_summary()["shadow_posterior"]` (`top3`, `entropy`, `margin`, `n_observations`, `mode`)
  is `None` until the first recompute. `convergence.build_final_report` adds `shadow_posterior` (the same
  snapshot) and, once a judgement exists, `judge_vs_shadow` (`agreement_at_1`, `agreement_at_3` — overlap of
  the judge's and shadow's top-3). `interview --reveal-type`/`SOCIONICS_REVEAL_TYPE=1` prints one extra CLI
  block after `:finish` with the shadow top-3/entropy/margin, `judge_vs_shadow`, and the calibration file
  path — still gated the same way as the existing `[类型]`/`[未定]` line, never reaching the chat reply.
- **Calibration export** (PRD R6): on `completed`, `InterviewCoordinator._export_calibration` best-effort
  writes `data/calibration/<run_id>.json` (git-ignored) with observations (ids/element/attitude/dimension
  marker/confidence/source — no `evidence_span`, no raw turn text), substitution hints, judgements, and the
  shadow snapshot/history; a write failure is silent (`observe("calibration_export", "failed")`), never a
  user-facing error. `InterviewState.reference_type` (validated ∈ 16 types or `None`) labels a run for later
  fitting: the owner-only `:label <TYPE>` command (`natural_flow.py`) or the `SOCIONICS_REFERENCE_TYPE`
  environment variable (validated at config-read time, same effect as `:label` but set once at startup) call
  `InterviewCoordinator.set_reference_type`; both an invalid `:label` code (`reference_type_invalid` error
  result) and an invalid `SOCIONICS_REFERENCE_TYPE` (`ConfigurationError`) fail rather than guess. `:label`'s
  acknowledgement is a fixed neutral sentence that never echoes the type code back to the user.
- **Calibration tooling**: `scripts/bayes_calibrate.py` reads every `data/calibration/*.json`, prints a
  per-file summary (`run_id`, `reference_type`, observation/hint/judgement counts, shadow top1), and — from
  labelled files only — aggregates per-row observed counts (via `position_block_and_level(reference_type,
  element)`) into a proposed `attitude_given_block`/`dimension_given_level` table (frozen prior pseudo-counts
  + observed counts). This `--source interview` path only ever prints or writes to `--out`; it never touches
  `data/rules/`. `--source 24q` (see "24Q calibration corpus" below) is a second, independent calibration
  path over the labelled questionnaire corpus rather than live interview exports; it shares the same
  propose-only, never-write-`data/rules/` guarantee.
- **24Q calibration corpus** (`09-20-bayes-24q-calibration`, PRD R8-R11): `socionics_agent.calibration.corpus`
  reads `data/normalized/normalized.internal.jsonl` (98 records, 95 respondents) and joins the frozen
  `freeze-manifest.core_24q.iee-smoke-excluded.json` (20 stratified `partition: "frozen"` records, evaluated
  once) and `development-exclusions.json` (1 `partition: "development_excluded"` record, never used); every
  other record is `development` (77 records) — a record absent from both manifests still counts as
  development, since the manifest's own `"development"` entries are only a historical stratification subset,
  not the authoritative development list. `unique_by_respondent` collapses retest duplicates to the first
  record per respondent for fitting. `scripts/extract_24q_observations.py` makes one provider call per
  respondent (every answer tagged with that question's `primary_elements` from the theory-metadata sidecar,
  `theory_metadata.load_theory_metadata()`), verifies every `evidence_span` verbatim against its own answer
  text exactly like the interview runtime's observation extractor (`locate_verbatim_span`, dropping and
  counting a non-verbatim span rather than failing the respondent), and caches the result per respondent
  under `${SOCIONICS_CALIBRATION_DIR:-data/calibration}/24q/<respondent_id>.json` — git-ignored and private
  (it carries verbatim evidence spans from respondent free text); re-running the script skips any respondent
  that already has a cache file. `ElementObservation` gained a `source_kind="questionnaire"` value (same
  shape as `reflective_probe`: `confirmation_id=None`, `anchor_turn_id` set — here to the source
  `question_id` rather than a turn id, and no `probe_item_id`) via
  `ElementObservation.from_raw_questionnaire`. 24Q calibration-corpus rows never enter an interview state; an owner-imported
  questionnaire's rows do (`09-26-questionnaire-import`): the web import job extracts them with the same request/verbatim
  rules (`calibration.questionnaire_observations.extract_tagged_observations`), then calls
  `InterviewCoordinator.merge_questionnaire_observations` under the run lock. Merged rows follow the `reflective_probe`
  liveness rule unchanged (never withdrawn by fact denial, dropped once a live `event_fact` observation covers the element),
  count for the gate's `elements_covered` and the judge request, and never trigger a judge submission by themselves. `bayes.posterior`'s existing
  `else`-branch weighting (`effective_questionnaire_weight`, already in `bayes-confusion.v0.1.json`) applies
  to these rows unchanged. `scripts/bayes_calibrate.py --source 24q` builds one `ElementObservation` tuple per
  cached respondent (`build_24q_report`), then reports: the theory-prior baseline (hit@1/hit@3/mean
  entropy/mean margin/per-type recall, `theory_prior_metrics`), a leave-one-respondent-out fitted-table cross
  validation (`fit_confusion_model` + `leave_one_out_cv`; the fitted table is frozen prior pseudo-counts +
  confidence-weighted observed counts, normalized, never written to `data/rules/`), confidence-weighted
  per-confusion-row observed counts (`observed_counts_24q`), and — with `--judge` — an LLM judge side-by-side
  (`judge_side_by_side`, one `ProviderJudge.infer` call per respondent via the same duck-typed
  `judge.build_request` contract the interview runtime uses, `--judge-repeats` for variance, validated with
  the same fail-closed `judge._validate_judgement`; a validation/provider failure is counted, never raised).
  `--frozen` evaluates the held-out 20 once (no leave-one-out fit: that is a development-only technique) and
  writes to a separate report file. Reports land under
  `${SOCIONICS_CALIBRATION_DIR:-data/calibration}/reports/<timestamp>-24q[-frozen].json` plus a markdown
  summary table (`render_24q_markdown`); neither ever contains respondent text. `--direct` adds a
  `direct_raw_text` block/row (`direct_typing_side_by_side`): a same-partition ceiling that bypasses element
  observations entirely by ranking each respondent's type straight from their raw questionnaire text
  (`ProviderDirectTyper`/`DeterministicDirectTyper`, one call per respondent × `--direct-repeats`, cached
  under `24q_direct/<respondent_id>.r<repeat>.json` — type outputs and ids only, never answer text — so a
  re-run skips already-typed pairs), reporting hit@1/hit@3/per-type recall/predicted-counts/repeat stability
  and its top-1 agreement with both the theory-prior baseline and (when `--judge` also ran) the observation
  judge.
- **Evaluation**: `interview_evaluation.shadow_agreement_at_1(judgements, shadow_snapshots)` compares the
  judge's and shadow's top1 judgement-by-judgement (`None` snapshots excluded from both numerator and
  denominator); `shadow_entropy_trajectory(snapshots)` collects entropy across turns, skipping turns with no
  snapshot yet. `scripts/evaluate_typing.py` aligns each judgement to the shadow snapshot recorded once that
  many judgements existed, and reports both per-case and as a batch aggregate; all three seed scenarios yield
  a non-empty entropy trajectory.

## Legacy paths untouched

`_run_inference`/`InferenceState`/`QuestionPlanner`/`RegistryTheoryAdapter` stay importable, reachable only from legacy 24Q/`interactive`/`graph-interactive`; their three former call sites (`_continue_after_acceptance`, `verify()`'s `needs_inference` branch, `retry_inference()`) are rewired to `_maybe_submit_judge` + `_plan_and_render`. `model-a-structure.v0.1`, `core_24q.v1.json`, and its sidecar are read-only 24Q-import inputs, otherwise unchanged.

## Regression suites

New: `tests.test_sufficiency`, `tests.test_element_observations`, `tests.test_observation_extractor`, `tests.test_probe_bank`, `tests.test_judge_runner`, `tests.test_provider_judge`, `tests.test_convergence`, `tests.test_deferred_judge_planner` (coordinator-level gate→judge→probe sequencing, failure/retry, convergence outcomes, probe-answer detection incl. reflective fallback, resume resubmission, `--reveal-type`), `tests.test_pipeline_bug_sweep` (final-review statement-only replies, the honoured 0–5 retry range, denial refusing an out-of-range `target_index`, and the observation/judge drain commit-failure trade-off with resume resubmission). Overlaps the interview-runtime suites in `./conversation-first-interview.md` — run both sets together.

Shadow posterior: `tests.test_bayes` (confusion-model loading, hand-computed posterior cases, tempering
monotonicity), `tests.test_shadow_posterior` (import-graph shadow guarantee, recompute triggers and history
cap, substitution-hint recording, planner parity with the shadow layer on/off, calibration export contents,
`:label` command validity/no-echo, `judge_vs_shadow` in the final report), `tests.test_bayes_calibrate`
(`--source interview`'s per-file summary, labelled-only aggregation, proposed-table shape, never writing
`data/rules/`; `--source 24q`'s theory-prior baseline/leave-one-out fit/observed-row-counts/report shape on
synthetic cached observations, a fake-judge side-by-side incl. a validation-failure-is-counted-not-raised
case, and freeze/exclusion honouring via a synthetic corpus+manifest through the CLI), and the shadow-metric
additions to `tests.test_typing_evaluation` (`shadow_agreement_at_1`, `shadow_entropy_trajectory`, and the
harness asserting a non-empty entropy trajectory for all three seeds). `tests.test_interview_cli_config` also
covers the `--reveal-type` shadow printing block and `SOCIONICS_REFERENCE_TYPE`.

24Q calibration corpus: `tests.test_calibration_corpus` (record parsing, the 3-synthetic-record/synthetic-
manifest partition split incl. a record absent from both manifests defaulting to development,
`unique_by_respondent`, and a real-corpus smoke test pinning the documented 77/20/1 partition sizes) and
`tests.test_extract_24q_observations` (request shape, a fake-provider extraction incl. verbatim/rewritten/
dropped evidence-span cases, an unknown-`question_id` rejection, and cache round-tripping).

## Known gaps

- Probe paraphrases of adapted 24Q reflective items are sometimes awkward live; composing element probes from an element brief instead of raw 24Q text is a suggested follow-up, not started.
- Live smoke (main session, 2026-09-19): 10 events → 8 accepted, 21 observations, gate opened after two Ti probes, judge `ILI 0.58 / LIE 0.27 / EII 0.15`, final `undecided_between ["ILI","LIE"]`. The driving script never answered draft field questions, so accepted-event yield is understated relative to a real user.
- Judge scores vary strongly run to run on the same evidence (live: ILI first in one run, LIE 0.78 then 0.43 in another); convergence needs two consistent judgements so this only delays conclusions, but calibration (repeat sampling or the deferred Bayesian layer) is open.
- "Asked X, answered with Y" is now recorded as a `SubstitutionHint` and feeds the Bayesian **shadow**
  posterior as weak-position evidence for X (see Shadow posterior, above); the gate/planner/convergence that
  actually drive the interview still do not read it — by design, until the confusion table is calibrated.
- The shadow posterior's confusion table is theory-set, not fitted (`status: theory_prior_uncalibrated`), so
  its `judge_vs_shadow` agreement is expected to be weak/noisy until `scripts/bayes_calibrate.py` has enough
  labelled interviews (owner estimate: 20-30) to propose a refitted table — fitting and freezing that table
  is a deliberate later decision, not automatic.
