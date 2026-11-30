# Design: deferred judge, convergence rule, probe planner

Parent: `.trellis/tasks/09-19-element-evidence-typing/design.md` §1, §3, §5, §6; PRD X1-X5, PA1-PA5.
Depends on (landed): `model_a.py` (registry v0.2), `interview/observations.py` + `interview/sufficiency.py`
(ledger + gate), `probe_bank.py` (unified bank, pinned digest). This child adds the judge, its background
runner, convergence, the probe planner, and the final report; it removes the synchronous per-acceptance
theory call from the new interview flow.

## 1. Judge contract v2 (`socionics_agent/interview/judge.py`, new)

```python
class JudgeProvider(Protocol):          # mirrors TheoryProvider/FactExtractionProvider
    model_version: str
    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str: ...

@dataclass(frozen=True, slots=True)
class PairwiseNote:
    a: str; b: str                                     # SOCIONICS_TYPES
    distinguishing_element: str                          # ELEMENTS
    contrast: tuple[str, str]                             # (position_of(a,element), position_of(b,element))
    evidence_observation_ids: tuple[str, ...]             # >=1

@dataclass(frozen=True, slots=True)
class Judgement:
    judgement_id: str
    top3: tuple[tuple[str, float], ...]        # exactly 3, unique types, scores in [0,1], non-increasing
    pairwise: tuple[PairwiseNote, ...]         # exactly 2: (top3[0],top3[1]), (top3[1],top3[2])
    confidence: float
    undecided_between: tuple[str, ...] | None   # None or >=2 distinct types, subset of top3's types
    cited_observation_ids: tuple[str, ...]      # non-empty, superset of union(pairwise[*].evidence_observation_ids)
    notes_zh: str                                # 1..500 chars; never reaches compose()/validate_expression
    source_profile_digest: str                   # ElementProfile.profile_digest at request time (not model-supplied)
    created_at: str
    # top1/top2 properties = top3[0][0]/top3[1][0], satisfying sufficiency.PreviousJudgementLike
```

**Request** (`build_request(state, profile, last_judgement)`), key order fixed for prefix caching, static
tables first (`external-methods.md` §5; parent design §5): `contract` -> `theory_tables` (constant across a
run: `POSITIONS`/`ATTITUDES`/`DIMENSION_MARKERS`/`STRONG_POSITIONS`/`WEAK_POSITIONS`, all 16
`model_a.stack(type)`, `position_dimensions`, `model_a.digest()`) -> `output_schema` (below, static) ->
`element_profile` (per element: `attitude_counts`, `dimension_counts`, and every *live* observation as
`{observation_id, attitude, dimension_marker, source_kind, evidence_span[:40]}` — via
`observations.build_profile`'s live filter, not `models._element_profile_safe_dict`, which drops ids/spans
by design) -> `fact_summaries` (`confirmation_id` + `situation`/`actual_action`/`outcome` each truncated to
40 chars) -> `previous_judgement` (`null` or `{top3, pairwise, confidence, undecided_between}`).

**Response schema** `JUDGE_OUTPUT_JSON_SCHEMA` (`strict: True`, `_EXPRESSION_SCHEMA`-style): `top3:
[{type,score}]` (len 3), `pairwise: [{a,b,distinguishing_element,contrast:{pos_a,pos_b},
evidence_observation_ids}]` (len 2), `confidence`, `undecided_between: [string]|null`,
`cited_observation_ids: [string]`, `notes_zh: string`.

**Validation** `_validate_judgement(value, *, live_observation_ids, source_profile_digest) -> Judgement`
(raises `SchemaError`/`ValidationError`, never a bare exception): 3 unique types in `top3`, non-increasing
scores; `pairwise` covers exactly `top3`'s two adjacent pairs (`{a,b}` match, order-insensitive); for each,
recompute `pos_a/pos_b = model_a.position_of(a/b, distinguishing_element)` and require the reported
`contrast` equals that pair exactly (fail closed — "contrast consistent with `model_a.contrast`");
`evidence_observation_ids` non-empty, `⊆ live_observation_ids`; `confidence` in `[0,1]`;
`undecided_between` `None` or `>=2` types `⊆ {t for t,_ in top3}`; `cited_observation_ids` non-empty,
`⊆ live_observation_ids`, `⊇` union of both pairwise citation lists (X3); `notes_zh` 1..500 chars. Any
failure is treated by `JudgeRunner`'s caller exactly like an exception from `judge.infer(...)`.

**`DeterministicJudge`** ships in `judge.py` (mirrors `DeterministicTheoryAdapter`: `responses=` or
`function=`) for deterministic tests, injected as `InterviewCoordinator(judge=DeterministicJudge([...]))`.
A **sleeping** judge for the latency AC is *not* shipped: a 4-line local fixture in
`tests/test_judge_runner.py` implementing `JudgeProvider.infer` (sleep, return a canned dict), only to
prove `submit()` never blocks the caller.

## 2. `JudgeRunner`

```python
class JudgeRunner:
    def __init__(self, judge: JudgeProvider, *, max_workers: int = 1) -> None: ...
    def submit(self, trigger: str, request: Mapping[str, Any]) -> None: ...  # replaces any not-yet-started submission
    def poll(self) -> tuple[str, Mapping[str, Any] | Exception] | None: ...   # non-blocking
    def close(self) -> None: ...
```

Single-worker `ThreadPoolExecutor(max_workers=1)`. `submit` keeps one outstanding slot: a not-yet-started
`Future` is cancelled and replaced (a fast burst of triggers judges only the freshest profile, never
backlogs); an already-running one queues behind (at most two futures ever exist). `poll()` is non-blocking
(`future.done()`), returning the most recently completed `(trigger, raw_result_or_exception)` once, then
`None`. **The runner never touches `InterviewState`** — only the turn path builds/validates `Judgement`s
and mutates state.

**Submission rule** (subsumes both PRD triggers — gate-open and contrast-probe-answered — into one digest
check, run from `_maybe_submit_judge(state)`, called wherever `_run_inference` used to be called, §3):
```python
profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
last = state.judgements[-1] if state.judgements else None
gate_result = sufficiency.gate(profile, last_judgement=last)
if gate_result.open and profile.profile_digest != state.last_judge_attempt_digest:
    trigger = f"judge:{profile.profile_digest}"
    judge_runner.submit(trigger, judge.build_request(state, profile, last))
    state = replace(state, pending_judge_trigger=trigger, last_judge_attempt_digest=profile.profile_digest)
```
`last_judge_attempt_digest` (new, tracked independently of `judgements`) is set on every *attempt*,
success or failure — this is what makes a failure "retried on next trigger" rather than every idle turn:
any new accepted fact or answered probe changes `profile.profile_digest`, re-opening the check; an
unchanged profile never resubmits. Since any accepted event or probe answer changes the profile, "gate
opens" and "probe answered" both reduce to "profile changed while gate is open."

**Poll integration**: `_drain_judge_runner()` (new), called first inside `handle_user_input`,
`submit_narrative`, and `start()` ("poll() at turn start"). On a result: validate; success appends a
`Judgement` and audits `event_type="judgement_recorded", operation_id=judgement.judgement_id,
status="ready"`; failure audits `event_type="judgement_failed", status="failed",
error_code=_safe_code(exc,"judgement_invalid")` and appends nothing. Either way clears
`pending_judge_trigger=None` and commits before the rest of the turn runs, so a judgement that arrived
between turns is visible to this turn's planner (§5) at no extra latency.

**Resume**: after `self.state = self.store.load()`, if `pending_judge_trigger is not None`, rebuild the
request from the loaded state and `submit()` again immediately — the crashed process's in-flight
computation is gone; this is the only path needing the persisted trigger across a process boundary (PRD R2).

## 3. Removing the synchronous theory call from the interview flow

`_run_inference` (`orchestrator.py:883-931`) is **not deleted** — `InferenceState`/`InferenceEngine`/
`QuestionPlanner` and `RegistryTheoryAdapter`/`DeterministicTheoryAdapter` stay importable for legacy 24Q/
`interactive`/`graph-interactive` callers (X5). Its three call sites in the new flow are rewired:

| Call site | Old | New |
|---|---|---|
| `_continue_after_acceptance` (`orchestrator.py:852`) | sync `_run_inference`, render `question_intent` or fall back | `_maybe_submit_judge` (fire-and-forget) then `_plan_and_render` (§5) |
| `verify()`'s `needs_inference` branch (`orchestrator.py:570`) | same sync call | identical rewire |
| `retry_inference()`/`:retry` (`orchestrator.py:647-672`) | sync re-run, `_error_result` on failure | force a fresh submission **ignoring** the digest dedup (`trigger=f"retry:{digest}"`), then `_plan_and_render` — still one-turn lag |

`question_intent`/`InferenceState` fields stay on `InterviewState` for compatibility (§7) but the new flow
never populates them going forward; `_response_for_state`'s `question_intent is not None` branch
(`orchestrator.py:985-986`) becomes dead code for new sessions, kept only for a resumed pre-migration
checkpoint. The existing `fact_state` reset (`orchestrator.py:843-847`, clearing `inference_status`/
`inference_error_code`) is kept verbatim since `to_safe_dict()` still reads it.

## 4. `convergence.py` (new, pure)

```python
@dataclass(frozen=True, slots=True)
class ConvergenceParams:
    margin: float = 0.15
    probe_margin_delta: float = 0.03
    max_events: int = 12
    max_reversals: int = 3

def decide(
    judgements: Sequence[Judgement], profile: ElementProfile, *,
    probe_available: bool, margin_delta: float | None, params: ConvergenceParams = ConvergenceParams(),
) -> Literal["concluded", "undecided", "continue"]: ...
```
`continue` when fewer than 2 judgements exist. `concluded` when the last two share `top1`,
`top3[0].score - top3[1].score >= params.margin`, and either `not probe_available` or
`margin_delta is not None and abs(margin_delta) < params.probe_margin_delta` (the caller computes
`margin_delta` as the change in margin between the two latest judgements, and `probe_available` from
`bank.select("contrast_probe", ...)` for `(top1,top2)` — kept out of this module so it stays free of
`probe_bank`/`InterviewState` imports, mirroring `sufficiency.gate`'s purity). `undecided` when
`profile.total_events >= params.max_events` and not concluded, or `top1` changed more than
`params.max_reversals` times across `judgements`. Else `continue`.

`select_probe(gate_result, last_judgement, outcome, bank, excluded) -> ProbeItem | None` (planner core, §5)
lives here too, next to `decide()`:
```python
def select_probe(gate_result, last_judgement, outcome, bank, excluded):
    for element in gate_result.next_probe_targets:
        found = bank.select("element_probe", element=element, exclude=excluded)
        if found: return found[0]
    if last_judgement is not None and outcome != "concluded":
        element, pos_a, pos_b = model_a.contrast(last_judgement.top1, last_judgement.top2)[0]
        found = bank.select("contrast_probe", element=element, contrast=(pos_a, pos_b), exclude=excluded)
        if found: return found[0]
    return None
```
`build_final_report(state, *, bank) -> FinalReport` (§6) also lives here, since it calls `decide()`.

## 5. Planner priority and probe wiring

Per-turn priority: (1) open draft field (existing, `orchestrator.py:409-421`, untouched) -> (2) element
probe when `gate_result.next_probe_targets` is non-empty -> (3) contrast probe when a judgement exists and
`convergence.decide(...) != "concluded"` -> (4) generic forward question (existing `render_continue`).

`_plan_and_render(state) -> NaturalResponse` (new, `orchestrator.py`), called wherever `_run_inference`'s
result used to be rendered (§3): computes `profile`/`gate_result` as in §2, `outcome =
convergence.decide(...)`, `probe = convergence.select_probe(gate_result, state.judgements[-1] if
state.judgements else None, outcome, self._probe_bank, state.progress.asked_probe_ids)`. `probe is None` ->
existing `render_continue` (the theory-supplied `missing_fact` is retired along with `question_intent` —
nothing computes it anymore). `probe is not None` -> `_render_probe(state, probe)`.

**Probe rendering**: `ExpressionIntent` gains kind `"probe"` (`models.py:639-650`), carrying
`notice=probe.prompt_zh` (reuses the existing `notice` field, no new field). `renderer.render_probe(probe,
context, state)` builds that intent, composes; **fallback is `probe.prompt_zh` verbatim** (already a
validated, situated, label-free question, unlike the other renderers' short fixed templates).
`conversation_provider._QUESTION_KINDS` gains `"probe"` (`conversation_provider.py:36-39`) so
`validate_expression`/`compose` treat it as a question kind; `compose()` gains a `"probe"` instruction
branch: "rephrase the notice as a natural, situated question in the user's register; keep its meaning and
target exactly; do not add, generalize, or narrow what it asks." `probe.prompt_zh` already passed
`contains_probe_label_leak` at bank-load time, so composed output only needs the existing generic checks.

**State bookkeeping** — `ConversationProgress` (`progress.py`) gains:
```python
@dataclass(frozen=True, slots=True)
class OutstandingProbe:            # mirrors ConfirmationBinding's placement/style
    item_id: str; element: str; prompt_style: str; asked_turn_id: str

outstanding_probe: OutstandingProbe | None = None
asked_probe_ids: tuple[str, ...] = ()
answered_probe_ids: tuple[str, ...] = ()
```
`_render_probe`'s commit also sets `outstanding_probe` and appends to `asked_probe_ids` (the `exclude=` set
for `select_probe`).

**Probe-answered detection** — `_check_probe_answer(coordinator, state, route_kind, text) ->
InterviewState` (new; no-op when `outstanding_probe is None`; called from `submit_narrative`'s acceptance
loop and from `natural_flow._conversation_reply`):
1. An accepted `event_fact` whose fresh `ElementObservation`s include one on `outstanding_probe.element` ->
   answered (append to `answered_probe_ids`, clear `outstanding_probe`) — the ordinary path for a
   `situational_open` probe answered with a real event; no extra call.
2. Else, if `outstanding_probe.prompt_style == "reflective_open"` and `route_kind` is one of
   `conversation`/`clarification`/`support`: run the reflective fallback (below) for
   `outstanding_probe.element`. Resulting `RawElementObservation`s become `ElementObservation`s
   (`source_kind="reflective_probe"`, `probe_item_id=outstanding_probe.item_id`, `confirmation_id=<this
   user turn's turn_id>`, `confidence = raw.confidence * 0.5` per R6's "weight 0.5"), appended to
   `state.element_observations`. Any observation on the probed element -> answered as above.
3. Otherwise clear `outstanding_probe` without marking it answered (one-shot rule, §8) — `item_id` stays in
   `asked_probe_ids`; if the element is still uncovered, `select_probe` offers a different item for it next.

**R6 reflective extraction fallback**: `ProviderFactExtractor.extract_reflection(dialogue, *, element) ->
tuple[RawElementObservation, ...]` (new, `extractor.py`), reusing the `element_observations` array schema
already defined for `_candidate_schema()` (ledger design §2.2) as the whole response body (no candidate
wrapper, `strict: True`). Instruction: extract only `element_observations` touching `element`, no complete
event required, empty list if nothing is visible. Reuses `RawElementObservation.from_dict` and
`warn_non_user_language` per span. `DeterministicFactExtractor.extract_reflection` returns `()` unless a
fixture supplies observations. Coordinator wiring: `orchestrator._extract_reflection(state, text, probe)`,
wrapped in `measured("reflection_extraction")` / `except Exception: return ()` (silent-fail, matches every
other non-critical extraction failure here).

**Store-validation amendment** (`store.py:546-555`): this child overloads
`ElementObservation.confirmation_id` for `source_kind == "reflective_probe"` rows to mean the *user turn
id* that produced it (there is no fact — R6, "never an EventFact"). The existing block gains a branch: for
`reflective_probe`, look up `turns_by_id[observation.confirmation_id]` (already built at
`store.py:414-420`) instead of a `ConfirmedFact`, require `speaker == "user"` and `evidence_span` a
substring of that turn's text; skip the confirmed-fact lookup entirely for this branch. `event_fact` rows
keep the exact existing check. This amends the ledger child's store contract (its design §7 assumed every
observation names a `ConfirmedFact`) and is the one place this child touches ledger-owned code outside
`orchestrator.py`.

## 6. Final report

`convergence.build_final_report(state, *, bank) -> FinalReport`: `outcome` (`"concluded"|"undecided"`),
`type_code` (top1 iff concluded else `None`), `undecided_between` (top1/top2 or the judge's own field when
not concluded), `by_element` (attitude/dimension counts per element, from `profile`), `uncovered_contrasts`
(`CONTRAST_KEYS` with no `answered_probe_ids` entry of `role="contrast_probe"`), `judgement_count`,
`event_count`. Computed from `profile`/`decide()`/the last `Judgement`. Emitted only when `status ==
"completed"`, as a new `"final_report"` key in `to_safe_dict()` (`None` while open) — this is the JSON/CLI
projection, where `inference.candidate_ranking` already exposes type codes unredacted today, so this is not
a new leak. **The rendered chat closing text stays label-free unconditionally** —
`validate_expression`/`_labels_and_ids_are_safe` forbid a type label in composed text regardless of any
flag. "Label-free unless `--reveal-type`" is therefore a **CLI presentation choice only**: `cli.py`'s
interview command gains `--reveal-type` (`store_true`, default `False`); on `status=="completed"`, the
normal chat reply always prints first; only with the flag does a second line print
`final_report.type_code`/`undecided_between`. Without it, nothing type-shaped reaches the terminal.

## 7. `_response_for_state` and checkpoint compatibility

`_response_for_state()` (`orchestrator.py:968-987`) gains one branch (after `progress.draft is not None`,
before `question_intent`): if `outstanding_probe is not None` and status is `awaiting_narrative`/
`awaiting_next_narrative`, look up the `ProbeItem` via `self._probe_bank_by_id` (built once at construction
from `load_probe_bank()`) and call `render_probe` again — only matters for `start()` on a resumed session
between a probe being asked and answered; the last assistant turn already holds this text, so this is
idempotent, not a new question.

New `InterviewState` fields, additive/defaulted (mirrors `element_observations`/`event_life_domains`,
`models.py:353-354`): `judgements: tuple[Judgement,...] = ()`, `pending_judge_trigger: str|None = None`,
`last_judge_attempt_digest: str|None = None`. `__post_init__` adds a `judgement_id` uniqueness check
(mirrors the `observation_id` check). Checkpoint round-trip adds the three keys symmetrically.
`ConversationProgress` adds `outstanding_probe`/`asked_probe_ids`/`answered_probe_ids` the same way
`suspended_candidate_ids` is handled today. An old checkpoint (none of these keys) loads with empty
defaults and behaves exactly as before: the gate re-evaluates from scratch on the next acceptance, and with
no `Judgement` yet, §5's priority list is unchanged from what an old session already saw.

## 8. Trade-offs, latency budget, rollback

**Latency**: unchanged for a typical event turn (route+extract+compose only, X4/PA2) — the judge only runs
on `JudgeRunner`'s background thread, consumed via non-blocking `poll()` at the next turn's start. The one
added synchronous call (R6's reflective fallback) fires only on the single turn right after a
`reflective_open` probe when that turn didn't already produce an event — bounded and rare. AC test: a local
sleeping `JudgeProvider` (5s) proves `submit_narrative(...)` still returns in well under 1s.

**Trade-offs**: single-slot `JudgeRunner` judges the freshest profile only, never a backlog (parent D5
already accepts a one-turn lag). Overloading `confirmation_id` for `reflective_probe` rows avoids widening
the ledger's frozen schema at the cost of a documented dual meaning. One-shot probe-answer detection can
miss a delayed reflective answer; `select_probe` recovers by offering a fresh item later. `convergence.py`
takes `probe_available`/`margin_delta` as plain parameters to stay pure/fixture-testable. `--reveal-type` is
CLI-only since `to_safe_dict()` already exposes type codes unconditionally today.

**Rollback**: revert this child's commit(s) as a unit. `_run_inference`/`InferenceState`/`QuestionPlanner`/
`RegistryTheoryAdapter` are untouched (§3), so legacy paths (X5) are unaffected either way. All new state
fields are additive/defaulted (§7). The `store.py` branch (§5) ships in the same commit as the code that
produces `reflective_probe` rows, so reverting removes writer and reader together.

## Amendment (main session, 2026-09-19) — supersedes §5's store-validation overload

Do NOT overload `ElementObservation.confirmation_id` for reflective rows. The ledger landed hours ago and
no persisted checkpoints carry observations yet, so widen the schema explicitly:

- `ElementObservation.confirmation_id: str | None` (None only when `source_kind == "reflective_probe"`),
  new field `anchor_turn_id: str | None` (required for `reflective_probe`, must be a user turn of kind
  `narrative` or `conversation_control` whose text contains `evidence_span`; None for `event_fact` rows).
- `store.py` restore validation branches on `source_kind`: event rows validate as today; reflective rows
  validate `anchor_turn_id` against `turns_by_id` and the span against that turn's text.
- `build_profile` withdrawal logic ignores reflective rows (they are never withdrawn by fact denial); a
  reflective row is dropped only if its `probe_item_id` is later marked `answered_by_event` (an event
  observation on the same element supersedes it), which keeps the 0.5 weight from double counting.
- `to_dict`/`from_dict`/checkpoint round-trip and `safe_summary` counts (`reflective_observations`) updated
  accordingly; `tests/test_element_observations.py` gains the reflective-row restore cases.

Everything else in §5 (reflective fallback trigger, `extract_reflection`, weight 0.5, never an EventFact)
stands. R3 wording in prd.md ("remove the synchronous `_run_inference` call") is satisfied by §3's rewiring
as long as no acceptance turn path blocks on a provider theory/judge call.

## Amendment 2 (main session, 2026-09-19) — background observation extraction

Live finding: with `element_observations` embedded in the fact-extraction call, 10 rich events yielded only
9 observations and never any Ti/Ni/Ne, so the gate could not open; the fact call was also the slowest
stage. Element observations move to a dedicated background call per accepted fact, mirroring §1-§2's
judge/`JudgeRunner` pattern instead of extending it.

- **`socionics_agent/interview/observation_extractor.py`** (new): `ObservationExtractor` protocol
  (`model_version`, `extract_observations(request) -> tuple[RawElementObservation, ...]`),
  `build_observation_request(situation, actual_action, decision_factors, outcome, source_texts)`,
  `OBSERVATION_EXTRACTION_JSON_SCHEMA` (strict; `{"observations": [...]}`, ≤4 items), a fixed English
  instruction (element glossary from `information_theory.model_reference()["elements"]`, the same
  attitude/dimension-marker catalogue text used by the fact extractor), `ProviderObservationExtractor`
  (injectable client, `from_env()`), `DeterministicObservationExtractor` (fixture queue, mirrors
  `DeterministicJudge`), and `ObservationRunner`: single-worker `ThreadPoolExecutor`, but unlike
  `JudgeRunner`'s one-outstanding-slot, it tracks **one future per `confirmation_id`** (several facts can
  be accepted in the same turn) and `poll()` drains every future that has completed since the last call,
  returning `((confirmation_id, result_or_exception), ...)`.
- **`FACT_EXTRACTION_JSON_SCHEMA`**: `element_observations` becomes `anyOf: [null, array]` (still required
  by strict-schema key presence, but the model may answer `null`); the fact-extraction instruction drops
  the whole element/attitude/dimension-marker paragraph, replaced by one line telling the model to leave it
  null or empty. `normalize_provider_payload` maps a `null` value to `[]` before validation. A fixture that
  still supplies real `element_observations` (existing deterministic tests) keeps working unchanged, since
  `_accept_candidate` still synthesizes `candidate.raw_element_observations` into the ledger exactly as
  before — coverage no longer *depends* on the fact call, but a fixture that sets it is not rejected.
- **`InterviewCoordinator`**: `__init__` gains `observation_extractor: ObservationExtractor | None = None`,
  defaulted the same way `judge` is (`ProviderObservationExtractor(self.extractor.client, model=...)` when
  the extractor has a client, else `DeterministicObservationExtractor()`); builds
  `self._observation_runner = ObservationRunner(self.observation_extractor)`. `_accept_candidate` submits
  one observation request per accepted `event_fact` (`build_observation_request` from the just-accepted
  fact's fields and its source turns' text) and appends the new confirmation id to
  `state.pending_observation_ids` — this fires for every acceptance path (present-and-continue, draft
  completion, correction revision), matching "every accepted fact". `_drain_observation_runner` (new) is
  called first in `handle_user_input`/`submit_narrative`/`start()`, **before** `_drain_judge_runner`: for
  each newly completed `(confirmation_id, payload)`, an exception is audited `observations_failed` (safe
  code) and the pending id is cleared; otherwise each raw observation is span-verified against the fact's
  own source turns (`locate_verbatim_span`, dropping non-verbatim spans with
  `observe("observations", "span_not_verbatim")`), synthesized via `ElementObservation.from_raw`, appended,
  and audited `observations_recorded` (`detail=f"count={n}"`). A result for a confirmation id no longer in
  `confirmed_facts.active_facts()` (denied/superseded since submission) is dropped silently: pending id
  cleared, no observations, no audit. After merging, `_maybe_submit_judge` runs in the same drain (so
  observations completing the gate can submit the judge without waiting for the next turn), then one
  `_commit`. `close()` also closes `self._observation_runner`. Resume re-submits a rebuilt request for
  every id still in `pending_observation_ids`, exactly like the judge trigger.
- **`InterviewState`**: `pending_observation_ids: tuple[str, ...] = ()` (additive/defaulted, validated
  unique, each referencing a known confirmation id in `confirmed_facts.all_facts()`); `to_safe_dict()` gains
  `"pending_observations": len(...)`. `store.py`'s restore validation checks
  `set(state.pending_observation_ids) - set(confirmed_fact_by_confirmation_id)` is empty (same dict already
  built for `element_observations`/`event_life_domains` validation).
- **`cli.py`**: the `interview` subcommand's `--adapter openai` branch also builds
  `ProviderObservationExtractor.from_env(model=args.model)` and passes it to `InterviewCoordinator`; `fake`
  passes `DeterministicObservationExtractor()`.
- **Renderer fallback + `validate_expression` (unrelated to the runner above, same live-finding pass)**:
  `renderer._recap_line_for_fact(situation, actual_action, outcome)` builds one deduplicated
  "situation[, action][, 后来 outcome]。" line — a clause already said verbatim in an earlier clause is
  dropped, joined punctuation is never doubled, and the line is capped at 90 characters by truncating the
  situation clause with `…`. Used by both `render_final_review`'s per-fact line and `render_confirmation`'s
  `fact_confirmation` fallback (which now folds its old separate always-appended `后来{outcome}。` line into
  the same deduplicated clause, then keeps `decision_factors`/`alternative_explanations`/`counterevidence`
  after it). `conversation_provider.validate_expression`'s length cap for `kind="final_review"` is
  `min(1800, 60 + 130 * len(facts_for_review))` instead of the fixed 300 every other kind uses; the
  first-6-facts grounding check is unchanged.
- **`extractor.py` retry note**: the schema-retry request no longer duplicates the failure note as a
  `"system_note"` key inside the retried request payload; it is only ever sent as the `system_note=` system
  message, exactly once.

Test additions: `tests/test_observation_extractor.py` (request shape, `ObservationRunner` submit/poll/
close/never-blocks, coordinator-level merge/non-verbatim-drop/failure/resume/latency/pending-count/gate-
plus-judge-in-one-drain); `tests/test_expression_layer.py` gains the messy-fixture dedup/length-cap cases
for both fallbacks and `validate_expression`'s final-review length cap. Rollback: revert this amendment's
commit(s); §1-§7 above and the judge/convergence/planner they describe are untouched by it.
