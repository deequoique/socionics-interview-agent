# Research: Element-evidence typing — repository inventory

- **Query**: What infrastructure exists for (1) storing element-level observations per event with dimensionality/position hints, (2) deferring the type judgment until evidence is sufficient, (3) asking targeted discriminating questions between hard-to-separate types?
- **Scope**: internal (code, data registries, docs, specs, task notes)
- **Date**: 2026-09-19
- **Rule**: inventory only; no design proposal.

---

## 1. `socionics_agent/information_theory.py` + `data/rules/information-theory-rules.v0.1.json`

### Constants and types

| Item | Anchor | Content |
|---|---|---|
| `ELEMENTS` | `socionics_agent/information_theory.py:17` | `("Ti","Te","Fi","Fe","Ni","Ne","Si","Se")` |
| `DIMENSIONS` | `information_theory.py:18` | `("1D","2D","3D","4D")` |
| `STRENGTH_WEIGHTS` | `information_theory.py:19` | `{"weak":1,"moderate":2,"strong":3}` — the only numeric weighting in the module |
| `InformationSignal` | `information_theory.py:26-51` | fields: `feature_id`, `strength`, `source_question_id`, `source_answer_id`, `signal_id`. **No element field, no dimension field** — element is looked up via feature registry |
| `InformationAssessment` | `information_theory.py:54-77` | `element_scores: Mapping[str,int]`, `dimension_evidence`, `answered_route_count`, `meaningful_signal_count`, `low_information_streak`, `low_information`, `recommended_route` |
| `InformationTheoryRules.assess()` | `information_theory.py:165-191` | Sums `STRENGTH_WEIGHTS[strength]` into `scores[element]` for each element the feature maps to (`:174-177`). `dimension_evidence[element]` is always set to `{"status":"unassessed","reason":"requires_question_context_and_followup"}` (`:178-181`) — dimension is **never computed**. Low-information routing: streak ≥ `low_information_after_consecutive_answers` → recommend next unused route from `switch_order` (`:183-190`) |
| `model_reference()` | `information_theory.py:138-158` | Returns bounded dict: element descriptions, dimension descriptions, `observable_features` as `{feature_id, description}` only (drops `elements` mapping), and `constraints` list. This is what the theory provider receives |
| Registry validation | `information_theory.py:115-133` | Requires exactly 8 elements, 4 dimensions, non-empty features, each feature's `elements ⊆ ELEMENTS`, and each feature's `dimension_observation == "requires_question_context_and_followup"` (`:131-132`) — i.e. the schema forbids a feature from declaring a dimension |

### Registry file `data/rules/information-theory-rules.v0.1.json`

| Item | Anchor | Content |
|---|---|---|
| status | `:4` | `"frozen_for_runtime_design"`; purpose `:5`: "Describe observable information-element and dimensional evidence without directly assigning a type." |
| elements | `:6-15` | 8 entries, one-line description each |
| dimensions | `:16-21` | `1D personal_experience`, `2D shared_norms`, `3D contextual_adaptation`, `4D temporal_systemic` |
| `observable_features` | `:22-31` | **8 features**, exactly one per element, 1:1 mapping (`defines_categories_or_boundaries→Ti`, `uses_practical_effectiveness→Te`, `evaluates_personal_ethics_or_legitimacy→Fi`, `maps_affect_and_shared_mood→Fe`, `tracks_change_and_timing→Ni`, `expands_possibilities→Ne`, `describes_comfort_and_concrete_experience→Si`, `sets_force_or_action_boundaries→Se`). No feature maps to a dimension |
| `question_routes` | `:32-39` | 6 topical routes over 24Q ids (q20 absent from any route) |
| `adaptive_routing` | `:40-48` | `low_information_after_consecutive_answers: 2`; flags `element_conclusion_requires_cross_route_confirmation`, `dimension_conclusion_requires_question_context`, `dimension_conclusion_requires_followup_feedback` all `true` |
| constraints | `:49-55` | "A feature observation never establishes a dimension by itself." / "Dimension judgments must account for the question's demand, answer coverage, and follow-up feedback." / "No single question, topic, word, or occupation determines an element or type." |

### Per-observation schema (element + dimension + evidence)?

Two partially matching schemas exist, both in the **legacy 24Q path**, neither reachable from the conversation-first interview:

1. **`InformationObservation`** — `socionics_agent/schemas.py:463-557`. Fields: `observation_id`, `kind ∈ {element_content, parameter_indicator, stated_importance, structural_tension}` (`:453-458`), `status ∈ {clear, ambiguous, not_observed, not_elicited}` (`:459`), `element: str` (free text, `_text` validated only `:487`), `parameter ∈ {EX,NR,ST,TM} | None` (`:460`, required when `kind == parameter_indicator` `:492-493`), `source_question_id`, `source_answer_id`, `source_start/source_end` span, `source_quote`, `alternative_explanations`, `importance_level`, `notes`. Stored in `RunState.information_observation_ledger: dict[str, InformationObservation]` (`schemas.py:1590`). Written only by tool `record_information_observations` (`socionics_agent/tools.py:657-661`, executor `:2006-2097`), whose description states it "never changes type evidence, scores, ranking, convergence, or stopping" (`tools.py:660`). Mirrors `data/rules/information-observation-schema.v0.1.json` (`required_fields` `:14-23`, `prohibited_fields` incl. `candidate_type`, `score_delta`, `function_position`, `model_a_type` `:31-39`).
   - This is the closest thing to "element + dimension hint + evidence": the *dimension hint* is expressed as the **EX/NR/ST/TM parameter**, not as 1D–4D.
2. **`InformationSignal`** (above) — element-only, no evidence span, stored in `RunState.information_signal_ledger` (`schemas.py:1587`); produced by the `information_features: [{feature_id, strength}]` list on `submit_turn_decision` (`tools.py:2303-2328`), aggregated by `InformationTheoryRules().assess()` at `tools.py:2480-2494` into `RunState.information_assessment`.

In the conversation-first path, the only use of `information_theory` is `RegistryTheoryAdapter.information_rules.model_reference()` embedded in the theory request (`socionics_agent/interview/theory.py:301,365`). No `InformationObservation` or `InformationSignal` is created there (grep of `socionics_agent/interview/*.py`, `inference.py`, `facts.py` finds only `theory.py:292,301,365`).

---

## 2. `data/rules/model-a-structure.v0.1.json`

| Item | Anchor | Quote |
|---|---|---|
| status | `:4` | `"reference_only_not_frozen_for_typing"` |
| `position_dimensions` | `:6-15` | 1→4D valued mental leading; 2→3D valued mental creative; 3→2D unvalued mental role; 4→1D unvalued mental vulnerable; 5→1D valued vital suggestive; 6→2D valued vital activating; 7→3D unvalued vital ignoring; 8→4D unvalued vital demonstrative |
| `type_function_mapping` | `:16-19` | `"status": "not_frozen"`; "Type-to-element function stacks are intentionally not included in this first registry. They require separate source and school verification before runtime use." |
| `interpretation_rules` | `:20-25` | "A respondent's everyday statement that an element is important is not the same as Model A valued=true." / "Failure to give an example does not by itself identify a 1D position or any function position." / "A possible position is considered only after cross-question structural hypotheses are formed." / "No single observation may emit a function_position, type, candidate score, or exclusion." |
| `constraints` | `:26-30` | "This registry is a reference layer, not a typing engine." / "Position properties must not be copied into question-level metadata." / "Any future type-function mapping requires a new version, source audit, and compatibility strategy." |

Loaded verbatim into the theory request as `theory_context.model_a_structure` (`interview/theory.py:303,367,419-427`). `data/rules/README.md:8` restates: "no type-function mapping is frozen here."

Related staged policy `data/rules/information-inference-policy.v0.1.json` (`status: reference_only_not_frozen_for_runtime` `:4`): 4 stages `answer_observation → cross_question_aggregation → model_a_comparison → type_structure_comparison` (`:6-31`), the last requiring a `versioned_type_function_mapping` input (`:27`) which does not exist. `routing_rule` `:42`: "Observation gaps may influence which unused frozen 24Q question is selected, never candidate scoring or stopping." `probe_rule` `:43`: no new probes without "a reproducible structural-observation blockage in real runs." Not loaded by any Python module (no grep hit for `information-inference-policy` in `socionics_agent/`).

The only element↔type structure in code is Quadra membership: `data/rules/quadra-language-rules.v0.1.json` `type_membership` = Alpha `[ILE,LII,ESE,SEI]`, Beta `[EIE,LSI,SLE,IEI]`, Gamma `[LIE,ILI,SEE,ESI]`, Delta `[LSE,SLI,EII,IEE]`; read by `socionics_agent/quadra.py:176-190` (`quadra_for_type`). Its `not_in_scope` lists "direct 16-type scoring" and "final type labels"; `runtime_gate.generated_questions_allowed: false`, `diagnostic_question_origin: "frozen_bank_only"`.

---

## 3. Legacy 24Q path

### Question bank files

| File | Anchor | Content |
|---|---|---|
| `data/question-banks/core_24q.v1.json` | `:2-124` | 24 questions (`q01`–`q24`), fields `question_id`, `text` (Chinese), `version`. **No element/dimension/target metadata in the bank itself** |
| `data/question-banks/core_24q.theory-metadata.v1.json` | `:1-256` | Sidecar, `status: draft_for_human_review` (`:5`), sha-pinned to bank (`:7`). `parameter_definitions` EX/NR/ST/TM (`:8-13`). Per question: `primary_elements`, `element_content`, `explicit_demands`, `natural_observation_opportunities`, `not_explicitly_demanded`, `confounds`, `observation_note` (e.g. q01 `:15-24`) |
| Loader | `socionics_agent/theory_metadata.py:23-74` (`QuestionTheoryMetadata`), `:77-142` (`TheoryMetadataRegistry`, requires q01–q24 exactly once `:97-98`, digest check `:103-114`) | Module docstring `:3-4`: "deliberately has no candidate, score, type, or function-position semantics" |

Element coverage of `primary_elements`: Se q01–q03 (+q06); Si q04–q06; Fe q07–q09; Fi q10–q12; Ne q13–q15 (+q14 Ti); Ni q16–q18; Ti q19–q21 (+q14); Te q22–q24. **No question carries a type-pair discrimination target**; the closest fields are `explicit_demands`/`natural_observation_opportunities` (which EX/NR/ST/TM a question elicits). Metadata `:243` (q23) explicitly says "不需要再补 ST 题"; `:153` (q14) "不继续用更多联想题填矩阵".

Discrimination in the legacy path is a **model-declared intent, not question metadata**: `DiscriminationIntent{candidate_scope: tuple[type,...], observation_target: str}` (`schemas.py:561-581`) is required on every `select_question`/`ask_questions` call (`tools.py:630,636`; `controller.py:286-287`), and free-text `open_discriminations` are recorded per turn (`schemas.py:665`, `tools.py:2425-2466`, `:2873-2880`).

### `socionics_agent/scoring.py` — how answers became type scores

- Module docstring `:8-10`: scores are "ordinal experiment values. They are not probabilities".
- Unit of evidence: `EvidenceItem{effect ∈ supports/contradicts/ambiguous, candidate_scope: tuple[type,...], strength}` (`schemas.py:383-405`). The **model** names which types an observation bears on; there is **no element→type computation anywhere** (grep for `function_stack|type_function|ELEMENT_TO_TYPE|leading_function` finds only `information_theory.py:17` and Quadra membership).
- `derive_system_score_delta(evidence)` `:115-131`: one answer's directional evidence → single delta from `SCORE_DELTA_VALUES = (-2,-1,0,1,2)` (`constants.py:44`); mixed effects → 0.
- `validate_update` `:133-242`: candidate must be in the evidence's `candidate_scope` (`:163-167`), one score per candidate per answer (`:205-211`), status transitions need evidence + reason.
- `apply_candidate_updates` `:244-366`: mutates `CandidateState.score`, records `ScoreApplication` and `revision_history`.
- `derive_convergence` `:373-473`: leader = max score; blockers `leader_not_unique`, `leader_excluded/not_active`, `leader_score_below_threshold` (`min_leader_score=3`), `margin_below_threshold` (`min_margin=2`), `stable_batches_below_threshold` (`min_stable_batches=2`), `ranking_top1_mismatch` (config defaults `:46-49`). `threshold_reached = not blockers` (`:470`).
- `leader_reversal_count` `:588-594`.

### `socionics_agent/controller.py` — legacy loop stop behavior

- Docstring `:1-7`: legacy; A1 path is `loop.py` + `tools.py`.
- Loop `:102-190`: exactly 25 adapter calls (24 selections + 1 finalization). "The controller never honors `agent_would_stop` in v0; it is recorded for later analysis" (`:80-81`, `:146-148`).
- `stability_counter` `:162-167`: counts consecutive turns with identical Top-4 (`state.top(4)`); recorded, not acted on.
- Stop reason is always `all_24_completed` (`:160`, `:192-193`); anything else is `data_error`.
- Report `:377-386`: `key_uncertainties = recommended_followups = state.open_discriminations`.

Tool-loop stop rule (the actual "stop or ask more" logic): `ThresholdStopPolicy` `socionics_agent/policy.py:634-680`; latch is one-way (`:646-665`), `validate_before_followup` raises `questions_stopped_after_convergence` once latched (`:670-679`). `ScoredFullReplayPolicy` `:625-630` records convergence but never stops early (`:569-572`). Spec: `.trellis/spec/backend/assessment-policy-runtime.md:213-215`.

---

## 4. `socionics_agent/inference.py` — current adapter contract

| Item | Anchor | Content |
|---|---|---|
| `_INFERENCE_OUTPUT_KEYS` | `:24-37` | `candidate_ranking`, `ranking`, `candidate_scores`, `supporting_evidence`, `counterevidence`, `alternative_explanations`, `unresolved_questions`, `coverage`, `stability`, `stop_conditions` — any other key → `SchemaError` (`:518-520`) |
| `InferenceState` fields | `:193-213` | `snapshot_id`, `confirmed_fact_ids`, `confirmed_fact_versions`, `fact_ledger_version`, `theory_rules_version/digest`, `fact_ledger_digest`, `candidate_ranking: tuple[str]`, `candidate_scores: Mapping[str,float]`, `supporting_evidence`, `counterevidence`, `alternative_explanations: Mapping[str, tuple[str]]`, `unresolved_questions: tuple[str]`, `coverage: float`, `stability: float`, `stop_conditions: tuple[str]`, `recomputed_from_snapshot_id` |
| ranking/scores validation | `:246-261` | ranking items must be `SOCIONICS_TYPES`, unique; score keys must be types |
| `coverage`, `stability` | `:276-279` | floats in `[0,1]`; **no semantics enforced**, provider-supplied |
| `_require_claim_support` | `:117-127` | every type in ranking ∪ scores must have ≥1 `confirmation_id` under `supporting_evidence[type]`, else `FactGateError` |
| `_derive_rule_output` | `:503-606` | calls `rules.infer(projections)`; validates shape; no facts + (ranking or scores) → `FactGateError` (`:545-548`); defaults `counterevidence`/`alternative_explanations` from fact projections (`:563-586`); default `stop_conditions=("no_confirmed_facts",)` when empty (`:588-595`); `coverage`/`stability` default `0.0` (`:603-604`) |
| `InferenceEngine.update` | `:370-434` | hard gate: `ConfirmedFacts` only (`:382-390`); input digest = fact ledger digest + rules identity (`:394-404`); **cache**: identical digest returns `_last_state` without calling the adapter (`:405-406`); appends to `_history` (`:433`) |
| `QuestionPlanner.plan` | `:440-459` | takes `unresolved_questions[0]` as `missing_fact` (fallback: "an additional concrete event with its decision factors and outcome"); fixed `goal="obtain a user-confirmed event fact"`, `question_mode="clarify"`, `avoid=("personality labels", ...)`. No type-pair targeting |
| `TheoryRules` Protocol | `:337-350` | `infer(facts: Sequence[Mapping]) -> Mapping` |

Input projection (`ConfirmedFact.inference_dict`, `socionics_agent/facts.py:619-638`): `confirmation_id`, `candidate_id`, `event_id`, `revision`, `situation`, `actual_action`, `decision_factors`, `outcome`, `source_turns`, `alternative_explanations`, `counterevidence`, `evidence_grade`, `conversation_id`, `verification_status`, `action`. **No element/dimension fields exist on a fact.**

**Summary of what is required of a theory adapter today**: return a JSON object with only the 10 allowed keys; any type it ranks or scores must cite a current `confirmation_id`; no ranking when no facts; `coverage`/`stability` are free floats; `stop_conditions` are free strings.

---

## 5. `socionics_agent/interview/theory.py`

| Item | Anchor | Content |
|---|---|---|
| `INFERENCE_FACT_ALLOWLIST` | `:29-47` | same 15 fields as `inference_dict`; `_validate_fact_projection` rejects extras (`:145-158`) |
| Request payload | `:346-370` | `contract`, `evidence_semantics` (`:348-352`: "An empty decision_factors list means no confirmed motive is available. It is never evidence of absent motivation, avoidance, or personality. Unknown, declined and not-applicable collection statuses are not evidence."), `candidate_labels` (16 codes), `output_semantics` (`:354-362`: keys "must be socionics type codes ... never information elements or functions such as Fi/Te/Ni/Se"; `unresolved_questions` are "short Chinese questions the interviewer can ask the user next"), `facts` (projections), `theory_context = {information_theory: model_reference(), question_metadata: 24Q metadata to_dict(), model_a_structure: raw Model A JSON}` (`:364-368`), `output_schema` |
| `_forbid_relationship_fields` | `:222-230`, keys `:62-77` | rejects `emotion`, `pressure`, `relationship`, `raw_dialogue`, `narrative`, `text`, … anywhere in the request |
| `_call_provider` | `:233-275` | synchronous `client.responses.create(...)`, `store=False`, `text.format = json_schema strict=False` (`:261-269`), optional `reasoning.effort` from `SOCIONICS_THEORY_REASONING_EFFORT` (`:378`) |
| `_validate_output` | `:161-219` | allowed keys `_OUTPUT_KEYS` (`:48-61`); ranking alias agreement (`:166-167`); ranking items ∈ types, unique; score keys ∈ types; `supporting_evidence`/`counterevidence`/`alternative_explanations` keys ∈ types ∪ {`confirmed_facts`,`facts`} and values ⊆ current `fact_ids` (`:115-129`, `:186-188`); `coverage`/`stability` ∈ [0,1] (`:204-208`); with no facts, ranking/scores wiped and `no_confirmed_facts` appended (`:209-218`) |
| `THEORY_OUTPUT_JSON_SCHEMA` | `:430-448` | `candidate_ranking: array of enum(16 types)`; `candidate_scores`, `supporting_evidence`, `counterevidence`, `alternative_explanations`: bare `object`; `unresolved_questions`, `stop_conditions`: string arrays; `coverage`, `stability`: number 0–1; `required: []`, `additionalProperties: false` |
| No-client default | `:338-345` | `unresolved_questions=["additional confirmed event evidence across another context"]`, `stop_conditions=["insufficient_confirmed_evidence"]` |
| `from_env` | `:316-331` | model default `gpt-5.6-luna`; timeout/retries via `_bounded_timeout_seconds` (`extractor.py:664-671`, default 120 s) |
| Tests | `tests/test_theory_provider_request.py:33-75` | ranking schema enumerates types; element codes in ranking rejected; request carries `candidate_labels` + `output_semantics` |

---

## 6. `socionics_agent/evaluation.py`, `socionics_agent/trace.py`, related evaluators — convergence/agreement metrics

| Metric | Anchor | Definition |
|---|---|---|
| `top1_hit`, `top3_hit`, `top4_hit` | `evaluation.py:19-21, 209-211` | reference label ∈ final ranking[:k] |
| `label_survival` (per turn: in top2/top3/top4) and `first_outside_top4_turn` | `evaluation.py:181-193, 31` | per-turn survival of reference label |
| `_final_stable_question_count` | `evaluation.py:154-166` | earliest answered-question count after which Top-4 never changes |
| Pilot `top_k` block | `pilot_evaluation.py:922-931` | same top1/3/4 on final ranking |
| `first_convergence_question_count` | `pilot_evaluation.py:524-551` | from `state.first_convergence` |
| leader reversal count | `scoring.py:588-594`; rendered `trace.py:814-820, 958-961` | number of leader changes across convergence snapshots |
| convergence snapshot rendering (leader, runner-up, margin, stable batches, `ranking_aligned`, `threshold_reached`, blockers) | `trace.py:686-712`; blocker labels `:38-44` | |
| Provider call latency in trace | `trace.py:755-761` | renders `latency_ms` per provider call (legacy tool loop) |
| `evaluate_inference_stability` | `interview_evaluation.py:774-870` | cross-variant **full-ranking tuple equality** within identical `(case_id, confirmed_fact_versions, rules_identity)` groups (`:859-860`); correction contract `ranking_change`/`ranking_unchanged`/`evidence_refresh_only` (`:37`, `:670-745`) |
| Three evaluation dimensions | `interview_evaluation.py:1081` | `fact_accuracy`, `inference_stability`, `expression_naturalness` |

Not found: any metric of **element-level** agreement, dimensional coverage, or "types remaining hard to separate" (no margin/entropy over `candidate_scores` in the interview evaluator).

---

## 7. Written design intent — `docs/` and `.trellis/spec/`

| Source | Anchor | Intent |
|---|---|---|
| `docs/theory/information-theory-reference.md` | `:7-13` | Three things must be recorded separately: element evidence present; whether the Q/A suffices to start judging dimension; information quantity. "短回答不是负面证据。" |
| same | `:28-39` | Heading "1D–4D（当前不由 runtime 自动判定）"; `:37`: dimension depends on what the question demanded; `:39`: runtime writes coverage to shadow ledger, "不会据此自动生成 1D–4D、功能位置或类型结论" |
| same | `:41-52` | Adaptive dimension switching flow (route change after consecutive low-information answers); routing hint only |
| same | `:54-58` | Worked example: "实践出真知" → Te orientation in this context; dimension conclusion "来自这一组问答反馈，而不是来自首个回答缺少了哪些内容" |
| same | `:60-66` | Boundaries: observations → shadow ledger only; "信息观察、跨题结构假设、Model A 比较和类型证据是不同阶段；单个 indicator 不产生分数"; Quadra is post-hoc review only |
| `docs/architecture/three-layer-fact-gated-inference.md` | `:22-24` | relationship layer "must not write verification status, evidence grade, candidate scores, ranking, or stop conditions" |
| same | `:64-71` | "Every ranking or score claim must cite at least one current ConfirmedFact.confirmation_id ... no type ranking or score is emitted when the active fact set is empty" |
| same | `:73-83` | `TheoryRulesIdentity` cache contract; `fact_ledger_digest` invalidation on correction |
| `docs/diagrams/soc-main-chain.workflow.json` | nodes | Legacy 24Q chain only: `question_metadata`, `observation_schema`, `inference_rules`, `model_a`, `quadra_rules`, `runtime_derive`, `route_next` → `continue_question | finalize | uncertain`. No node for the conversation-first path |
| `.trellis/spec/backend/assessment-policy-runtime.md` | `:182-215` | Scoring/stopping contract for the legacy tool loop (unique active leader, Top-1 alignment, min score, min margin, N stable batches; one-way latch) |
| `.trellis/spec/backend/conversation-first-interview.md` | `:11` | routing/expression never "receives theory rankings" |
| same | `:79-80` | only "the first unresolved theory question as `missing_fact`" reaches expression |
| same | `:105-115` | inference failure is silent; theory request schema wrapping |
| `data/rules/information-observation-schema.v0.1.json` | `:40-46` | "Element content observations never change candidate scores, candidate state, ranking, convergence, or stopping." TM rule `:45` |
| `.trellis/tasks/09-19-natural-interview-flow/prd.md` | `:130-134` | Out of scope: "Changing extraction schema, theory contract, inference ranking logic"; "Reducing per-turn provider latency ... tracked as a follow-up" |

Not found: any doc or spec describing a stopping rule for the **conversation-first** theory layer (the only stop signals are free-text `stop_conditions` strings from the provider), or a rule for when the type judgment is "sufficient".

---

## 8. Latency-relevant facts (conversation-first path)

### Provider calls per user turn

All calls are synchronous `client.responses.create(...)`; no `async`/`await`, no thread pool, no memoization found in `socionics_agent/interview/*.py` (grep for `async def|await |asyncio|lru_cache` → no hits).

| Call | Where invoked | Provider entry | Measured stage |
|---|---|---|---|
| route | `interview/natural_flow.py:68-69` | `conversation_provider.py:171` → `_call` → `responses.create` (`:167`) with `strict: True` JSON schema (`:162-163`) | `measured("routing")` |
| respond (free conversation / mixed) | `natural_flow.py:107-108, 165, 180, 472` | `conversation_provider.respond` | `measured("response")` |
| extract | `interview/orchestrator.py:309-310` | `extractor.py:581/621` → `_call_provider` (`:240`) | `measured("extraction")` |
| inference (theory) | `orchestrator.py:865-866` inside `_run_inference` | `interview/theory.py:374-379` | `measured("inference")` |
| compose (expression) | `renderer.py` via `conversation_provider.compose` (`:259`); one `responses.create` per `ExpressionIntent` (spec `conversation-first-interview.md:80-81`) | | fallback logged `observe("expression", "fallback:<kind>")` (`renderer.py:121,126`) |

Sequencing (design doc `.trellis/tasks/09-19-natural-interview-flow/design.md:123-133`): route (1) → [conversation: compose (1)] or [event: extract (1) → draft incomplete: compose (1) | complete: accept → inference (0–1) → compose (1)]. "Worst case 4 provider calls per turn (route, extract, inference, compose); today's worst case is 3."

Inference trigger condition: `orchestrator.py:549-551` — `needs_inference = bool(after_active) and (active_changed or ledger_changed or inference_state is None)`, i.e. **every acceptance/correction that changes the active confirmed-fact set runs a theory call**. The fact commit happens before the theory call so a theory failure cannot lose the fact (`:552-567`); failure is audited as `inference_failed` and surfaces no error (`:868-891`; spec `:105-110`).

### Caching

- `InferenceEngine.update` returns the cached `_last_state` when `fact_ledger_digest + rules identity` is unchanged (`inference.py:405-406`). But the orchestrator constructs a **fresh `InferenceEngine()` per `_run_inference`** (`orchestrator.py:863`), so this cache never hits across turns in the interview path.
- `RegistryTheoryAdapter` has no result cache; it appends every request to `self.requests` (`theory.py:372`).

### Observed timings

- `interview/diagnostics.py:11-38`: `observe()` logs `interview_stage stage=… reason=… attempts=… elapsed_ms=…`; `measured()` context manager wraps route/extract/inference/response. CLI prints `[耗时] {stage} {reason} {ms}ms` (`cli.py:80-85`). No persisted per-stage timing store in the interview path.
- Only live numbers on record: `.trellis/tasks/09-10-conversation-first-interview/implement.md:228-234` — smoke of 4 calls (route, conversation, expression, extraction), "Calls took 2.1–6.6 seconds"; "There was no live theory call."
- Legacy tool loop persists `latency_ms` per provider call (`loop.py:613-620`), rendered in traces (`trace.py:755-761`) and summed by CLI (`cli.py:996-1009`). `tests/test_langgraph_live_engine.py:621-622` asserts `latency_ms` presence only.
- Provider timeout default 120 s (`extractor.py:664-671`, env `SOCIONICS_OPENAI_TIMEOUT_SECONDS`), shared by theory adapter (`theory.py:324-326`).

---

## What exists vs what would be new

| Capability | Existing artifact (anchor) or **missing** |
|---|---|
| 8 information elements + descriptions | `information_theory.py:17`; `data/rules/information-theory-rules.v0.1.json:6-15` |
| 4 dimension definitions (1D–4D) | `information_theory.py:18`; registry `:16-21`; `docs/theory/information-theory-reference.md:28-35` |
| Observable feature → element mapping | 8 features, 1:1, registry `:22-31`; `feature_definition()` `information_theory.py:135-136` |
| Feature → dimension mapping | **missing by design** (validator forces `dimension_observation == requires_question_context_and_followup`, `information_theory.py:131-132`) |
| Element strength weighting | `STRENGTH_WEIGHTS` `information_theory.py:19`; summed in `assess()` `:174-177` |
| Per-observation record: element + parameter/dimension hint + verbatim evidence span + alternatives | `InformationObservation` `schemas.py:463-557` (parameter = EX/NR/ST/TM, not 1D–4D); JSON contract `information-observation-schema.v0.1.json`. **Legacy 24Q only**; not wired to the interview path |
| Per-observation record keyed to a confirmed **event fact** (`confirmation_id`) | **missing** — `InformationObservation` keys on `source_question_id`/`source_answer_id` (`schemas.py:472-473`); `ConfirmedFact.inference_dict` has no element fields (`facts.py:619-638`) |
| Aggregation of element observations across events (element profile) | legacy only: `InformationTheoryRules.assess()` → `element_scores` (`information_theory.py:165-191`), stored in `RunState.information_assessment` (`tools.py:2480-2494`). Interview path: **missing** |
| Dimension judgment from aggregated observations | **missing** — `dimension_evidence` always `"unassessed"` (`information_theory.py:178-181`); doc `:28` "当前不由 runtime 自动判定" |
| Model A position properties (dimension/valued/ring/role per position) | `model-a-structure.v0.1.json:6-15`; passed to theory request (`theory.py:367`) |
| Type → function stack (element→type) mapping | **missing** — `model-a-structure.v0.1.json:16-19` `"not_frozen"`; only Quadra membership exists (`quadra-language-rules.v0.1.json` `type_membership`; `quadra.py:176-190`) |
| Staged handoff policy (observation → aggregation → Model A → type) | `information-inference-policy.v0.1.json:6-31` (reference only, not loaded by code) |
| Theory provider request with element/dimension/Model A context | `interview/theory.py:346-370` (`theory_context`) |
| Theory output contract (16-type ranking + scores + fact citations) | `inference.py:24-37, 503-606`; `interview/theory.py:161-219, 430-448` |
| Theory output contract accepting **element-level** or **position-level** output | **missing** — extra keys rejected (`inference.py:518-520`; `theory.py:163-165`); element codes in ranking rejected (`tests/test_theory_provider_request.py:37,75`) |
| "Judge type only when sufficient" gate | partial: provider-supplied `coverage`/`stability` floats + free-text `stop_conditions` (`inference.py:276-280, 588-595`); no consumer acts on them (grep: `stop_conditions` unused in `orchestrator.py`/`natural_flow.py`). Legacy numeric gate exists only for score-based convergence (`scoring.py:373-473`; `policy.py:634-680`) |
| Inference runs on every fact change | `orchestrator.py:549-551` (`needs_inference`) |
| Inference result cache by fact-ledger digest | `inference.py:405-406`, but bypassed by per-call `InferenceEngine()` (`orchestrator.py:863`) |
| Targeted discriminating question between specific type pairs | legacy: model-declared `DiscriminationIntent{candidate_scope, observation_target}` (`schemas.py:561-581`; required by `tools.py:630`, `controller.py:286-287`) + free-text `open_discriminations` (`schemas.py:665`). Interview path: `QuestionPlanner.plan` uses only `unresolved_questions[0]` (`inference.py:443-447`); **no type-pair or element-targeted intent** |
| Question metadata for which element/parameter a question elicits | `core_24q.theory-metadata.v1.json` (`primary_elements`, `explicit_demands`, `natural_observation_opportunities`); loader `theory_metadata.py`. No type-pair targets |
| Low-information routing (switch element domain after N low-info answers) | `information_theory.py:183-190`; registry `adaptive_routing` `:40-48`; legacy `tools.py:2340-2353`. Interview path: **missing** |
| Convergence/agreement metrics: top-k hit, Top-4 stability, leader reversals | `evaluation.py:19-31, 154-166, 209-211`; `scoring.py:588-594`; `pilot_evaluation.py:922-931` (legacy artifacts) |
| Cross-variant ranking consistency for the interview path | `interview_evaluation.py:774-870` (full ranking equality) |
| Element-level or dimension-level agreement metric | **missing** |
| Per-stage timing instrumentation | `interview/diagnostics.py:11-38` (`measured`, `observe`), stages routing/extraction/inference/response |
| Persisted per-turn latency for the interview path | **missing** (log only); legacy loop persists `latency_ms` (`loop.py:620`) |
| Async / parallel provider calls | **missing** (all synchronous `responses.create`) |
| Observed live latency data | `09-10 …/implement.md:228-234`: 2.1–6.6 s per call, 4-call smoke, no theory call measured |

## Caveats / Not Found

- No code path computes types from elements; every type score/ranking in the repo originates from a model output (`EvidenceItem.candidate_scope` in legacy; `candidate_ranking` in the theory adapter).
- `information-inference-policy.v0.1.json` and the `InformationObservation` ledger are the closest existing design for staged element→structure→type reasoning, but neither is consumed by `socionics_agent/interview/`.
- The 24Q sidecar metadata uses EX/NR/ST/TM parameters as the dimensional proxy; the 1D–4D labels appear only as descriptions (`information-theory-rules.v0.1.json:16-21`) and in Model A position properties.
- No test or checkpoint in the interview path records theory-call latency; the only number is the 09-10 smoke (2.1–6.6 s, no theory call).
- `docs/diagrams/soc-main-chain.*` documents the legacy 24Q chain, not the conversation-first flow.
