# Test-to-invariant inventory

> Scope: the 247-test baseline on 2026-09-04. This inventory is a deletion
> boundary for the evaluation-focused test-suite task; it is not permission to
> remove tests before the stated replacement gates pass.

## Reading this inventory

Each row names the live contract protected by the test group and the required
action. `keep` means the current test remains foundational. `merge` means the
test may be reduced only after the named compact contract or graph scenario
proves the same external behavior. `replace` means a graph/evaluation-boundary
test must exist and pass before the old test is removed. `delete` is reserved
for the exact first cohort below, and is also gated by the replacement checks
listed in the row.

The following contracts are never deleted merely to reduce test count:

- frozen data membership, label separation, question-bank/version identity;
- privacy across provider requests, events, graph state/history, SQLite bytes,
  logs, and safe artifacts;
- SQLite checkpoint restore, thread isolation, opaque hand-off, resume and
  rewind identity checks;
- duplicate-submission idempotency and question-bound submission conflicts;
- strict provider schema and safe provider-error classification;
- transaction rollback and atomic private/safe artifact publication.

The planned replacement modules are `tests/test_agent_evaluation_e2e.py`,
`tests/test_evaluation_contract.py`, and `tests/test_evaluation_metrics.py`.
Until those modules exist and their relevant tests pass, the first deletion
cohort is **not cleared**.

## Exact first deletion cohort: 54 tests

This is the only immediate deletion cohort. No other test is included by
counting a whole file or by similarity. The cohort is 54 = 10 + 8 + 24 + 6 +
6. The privacy method in `test_controller.py` is included only because its
old controller is superseded; its deletion gate explicitly requires the new
graph privacy/artifact coverage. It must not be removed while that gate is
absent.

| Source | Class | Exact members | Count | Action | Replacement gate |
|---|---|---|---:|---|---|
| `tests/test_controller.py` | `ControllerTests` | `test_agent_response_requires_complete_explicit_ranking`; `test_controller_and_report_follow_model_ranking_not_constant_order`; `test_semantic_invalid_question_is_retried_once`; `test_provider_error_code_survives_controller_retry`; `test_rejects_questionnaire_version_mismatch`; `test_candidate_transition_requires_evidence`; `test_fake_adapter_replays_all_questions_and_hides_unasked_answers`; `test_soft_exclusion_can_be_reintroduced_with_revision_history`; `test_invalid_response_is_retried_once_then_marked_failed`; `test_score_and_aggregate_keep_reference_label_out_of_safe_output` | 10 | delete after gate | E2E scenario table proves valid ranking, retry/failure, visibility, evidence/recovery, and private/safe label privacy at the compiled-graph/evaluator boundary. |
| `tests/test_policy.py` | `AnalysisBatchStateTests`, `BaseFullReplayPolicyTests` | `test_round_trip_preserves_analysis_progress`; `test_analyzed_batch_requires_full_observation_and_action`; `test_tool_schema_has_no_scoring_fields`; `test_direct_scoring_argument_is_rejected`; `test_next_batch_requires_current_batch_analysis`; `test_committed_observation_and_analysis_action_complete_batch`; `test_analysis_action_before_observation_does_not_unlock_batch`; `test_finalize_requires_all_questions_and_full_ranking` | 8 | delete after gate | E2E/contract tests prove the supported single-turn phase-specific schema, legal transition, repair/finalization behavior; no batch policy is used as a formal oracle. |
| `tests/test_tool_loop.py` | `ToolExecutorTests`, `ToolLoopTests` | `test_followup_questions_require_initial_candidate_analysis`; `test_followup_questions_allow_ambiguous_analysis_without_top4`; `test_full_replay_rejects_early_finalization`; `test_propose_stop_is_counterfactual_and_does_not_change_phase`; `test_full_replay_rejects_score_delta_at_executor_boundary`; `test_malformed_tool_call_is_rejected_without_crashing`; `test_answers_are_hidden_until_successful_ask`; `test_non_full_replay_policy_owns_score_state_summary`; `test_tool_transactions_are_idempotent_and_checkpointed`; `test_checkpoint_failure_rolls_back_the_tool_transaction`; `test_live_checkpoint_failure_cancels_uncommitted_source_batch`; `test_observation_candidate_delta_and_recovery_are_validated`; `test_live_answers_can_be_submitted_then_read_and_pending_ask_is_idempotent`; `test_live_submission_preserves_batch_order_and_identity`; `test_safe_state_output_omits_free_form_tool_arguments`; `test_observation_span_must_fit_the_cited_answer`; `test_multiple_calls_execute_in_order_and_stop_at_first_question_batch`; `test_multiple_analysis_writes_before_ask_are_independent_transactions`; `test_fake_adapter_replays_all_24q_with_small_batches`; `test_checkpoint_round_trip_and_resume_after_provider_failure`; `test_resume_rejects_changed_full_replay_policy_config`; `test_one_model_response_cannot_ask_multiple_batches`; `test_resume_rejects_a_different_respondent`; `test_live_pending_batch_can_be_submitted_after_runtime_restart` | 24 | delete after gate | E2E/contract tests prove current-answer visibility, one-decision transaction/rollback, idempotency, repair, checkpoint identity/resume, and terminal outcomes through compiled LangGraph. Do not delete if any safety contract lacks a graph-bound replacement. |
| `tests/test_scoring.py` | `ScoringPolicyLoopTests` | `test_full_replay_records_convergence_and_replays_all_questions`; `test_threshold_stop_finishes_at_convergence`; `test_reversal_and_ambiguous_scenarios_are_observable`; `test_threshold_policy_rejects_new_question_after_convergence`; `test_threshold_stop_latch_survives_late_ranking_mismatch`; `test_scoring_resume_does_not_repeat_score_applications` | 6 | delete after gate | E2E scenarios prove steady convergence, reversal, ambiguity, threshold latch, and resume. Evidence scoring rules remain below until graph-level coverage is real. |
| `tests/test_scoring.py` | `ScoringTraceTests` | `test_localized_code_labels_keep_unknown_codes`; `test_markdown_is_safe_deterministic_and_writable_as_pair`; `test_markdown_renders_tied_leaders_without_fake_margin`; `test_reversal_trace_does_not_backfill_final_ranking_into_early_batch`; `test_scoring_cli_prints_compact_chinese_summary_and_preserves_json`; `test_artifact_pair_rolls_back_when_second_replace_fails` | 6 | delete after gate | E2E/contract/artifact tests prove safe deterministic graph-native output, historical trace consistency, unknown-code behavior, and atomic pair publication. The atomicity test is a non-negotiable invariant and may be deleted only after an equivalent graph/evaluation artifact test passes. |

**Deletion status:** prepared, not executed. The first cohort must be deleted
as an isolated change only after replacements are present, the focused
evaluation modules pass, and the retained contract suite passes. The baseline
after deletion is 193 tests (assuming no unrelated test changes).

## Retained and replacement inventory

The member lists below account for every test outside the first cohort. A
`replace`/`merge` row is intentionally retained until its replacement gate is
green.

| Source / class | Count | Decision | Live invariant and replacement gate |
|---|---:|---|---|
| `tests/test_baseline.py::BaselineTests` | 1 | merge | B0 is one complete, label-free ranking request; retain one formal B0 contract in `test_evaluation_contract.py` and the evaluation golden suite. |
| `tests/test_data.py::DataTests` | 5 | keep | Incomplete records stay out of the core 24Q set; respondents cannot cross groups; retests remain attached without version merging; freeze manifest is stratified and label-free; visible loader rejects label leaks. These are data-boundary contracts and have no whole-Agent substitute. |
| `tests/test_evaluation.py::EvaluationTests` | 3 | merge | Explicit prediction drives confusion metrics; paired differences report improvement/regression; ranking aliases normalize and incomplete rankings fail. Move to `test_evaluation_metrics.py` golden records, retaining raw numerators/denominators. |
| `tests/test_information_observations.py::InformationObservationTests` | 3 | replace | Shadow observations remain separate from type evidence/scores, invalid quotes roll back, and serialized information observations contain no prohibited type fields. Gate: graph E2E low-information/no-type-evidence scenario plus privacy/transaction contract. |
| `tests/test_information_theory.py::InformationTheoryRulesTests` | 5 | merge | Registry is complete and independent; feature mapping does not assign a type; low information routes/recommends a switch without negative evidence; model reference is bounded/type-free; invalid features fail. Keep one registry validation and move behavior into graph scenario rows. |
| `tests/test_interactive_cli.py::InteractiveCliTests` | 12 | merge | Keep only graph-native completion, pause/resume/back, and safe-output journeys. The retained behavior must cover `test_each_answer_is_analyzed_before_the_next_question`, `test_complete_json_run_keeps_prompts_off_stdout`, `test_pause_and_resume_skip_saved_answers`, `test_eof_saves_checkpoint_and_existing_run_requires_resume`, and `test_back_restores_the_previous_question_for_an_edited_answer`; merge/remove wording, progress-rendering, draft-editing, and duplicate checkpoint micro-tests after graph CLI journeys pass. |
| `tests/test_langchain_adapter.py::LangChainAdapterTests` | 12 | merge | Keep compact provider-neutral contracts for strict phase tools, message/tool-call conversion, stream accumulation, safe telemetry/errors, lazy/no-network construction, and live/replay identity. Gate: supported compiled graph uses this adapter and its compact adapter contract passes; do not retain duplicated per-converter assertions. |
| `tests/test_langgraph_live_engine.py::LangGraphLiveEngineTests` | 12 | merge | Compiled graph provider retry budget, checkpoint privacy, fresh-context answer reacquisition, repair/no duplicate transaction, idempotency conflict, extra-call audit, terminal checkpoint failure, and safe attempt telemetry. Gate: E2E + evaluation contract cover the same outcomes before overlapping rows are collapsed. |
| `tests/test_langgraph_nodes.py::LangGraphNodeTopologyTests` | 8 | merge | Lifecycle reachability, phase-specific routing, answer scrubbing, failure/interrupt privacy, and expired/wrong-thread token fail-closed behavior. Gate: one graph hand-off/one-shot/privacy scenario plus TTL/capacity contract. |
| `tests/test_langgraph_nodes.py::LangGraphAnswerHandoffTests` | 6 | merge | Handoff consumption is once/thread-scoped; local handoffs expire; runner/ingest/validation failures clear only the owning handoff; success/failure terminals clean up. Gate: compact thread/one-shot and TTL/capacity contracts. |
| `tests/test_langgraph_nodes.py::LangGraphReplayCaseHandoffTests` | 5 | merge | Replay capability token is opaque, repeatable only in its thread, expires/refreshes correctly, and bounded entry/complete JSON budgets evict old cases. Gate: graph privacy and hand-off capacity scenarios. |
| `tests/test_langgraph_parity.py::LangGraphParityTests` | 10 | keep/replace | Keep only `test_tool_replay_graph_matches_legacy_semantics` as one temporary legacy parity smoke. Replace `test_replay_answer_dispatch_reads_only_current_pending_question`, `test_replay_answer_text_and_digest_never_enter_checkpoint_history`, `test_replay_provider_sees_only_the_current_answer`, `test_single_turn_full_replay_matches_legacy_semantics_for_all_scenarios`, `test_threshold_stop_matches_legacy_and_preserves_reversal_boundary`, `test_graph_safe_views_never_expose_respondent_text`, `test_live_graph_threads_are_isolated_and_resume_only_changes_one_thread`, `test_completed_graph_resume_is_idempotent_and_does_not_duplicate_history`, and `test_behavior_identity_mismatch_fails_before_graph_resume` with graph-native E2E/runtime/contract tests. The temporary smoke remains until a separate legacy-production retirement decision. |
| `tests/test_langgraph_runtime.py::LangGraphRuntimeTests` | 27 | keep/merge | Keep compiled topology, thread/run identity, SQLite restore, privacy-safe state/history, graph invocation, Agent Server export, opaque replay capability, and live pause/resume/rewind contracts. Merge only cleanup/source-projection duplicates after runtime behavior and provenance assertions pass. |
| `tests/test_langgraph_server_contract.py::LangGraphServerContractTests` | 10 | keep | Structured input/resume, UUID thread identity, behavior identity, stale-question rejection, duplicate/idempotency and question-bound conflicts, opaque command, async SQLite privacy. This is a compact Agent Server safety boundary. |
| `tests/test_normalization.py::NormalizationContractTests` | 3 | keep | Safe metadata/projections, cross-output reproducibility, and failed validation preserving the prior output directory. Data/freeze and atomicity contracts are unique. |
| `tests/test_openai_adapter.py::OpenAIAdapterTests` | 5 | merge | URL/path normalization, complete ranking schema, structured outputs with storage disabled, safe provider status, and B0 one-shot label-free/no-B1 protocol. Retain one compact B0/provider safety contract after graph evaluator cutover. |
| `tests/test_openai_tools_adapter.py::OpenAIToolsAdapterTests` | 8 | replace | Strict single-turn schema, provider-order call parsing, Responses function-call contract, missing-tool rejection, function-call output, safe usage/errors, and stream lifecycle. Gate: supported runner no longer imports this direct adapter and the LangChain/compiled-graph adapter contract covers each externally visible protocol. Do not delete before that import check and passing replacement. |
| `tests/test_pilot_evaluation.py::PilotEvaluationTests` | 9 | replace | Evaluation anchor for explicit mode, one-submit action, convergence/Quadra, q24 uncertainty, B1 rejection, visible-case-only arm input, frozen three-projection join, safe/private denominators/failures, and atomic artifacts. Replace ToolLoop fixtures with strict graph-result fixtures; retain as evaluation contract coverage. |
| `tests/test_quadra.py::QuadraRulesTests` | 7 | merge | Registry completeness, high-confidence three-axis evidence, language/type conflict, low evidence, unknown signals, opposed axes, and incomplete registry rejection. Keep one registry validation; move behavior to graph E2E steady/conflict/insufficient-evidence scenarios. |
| `tests/test_schemas.py::SchemaTests` | 4 | keep | Exact 24-question bank, version matching, selected-question intent requirement, and finalization omission behavior. This is the public schema boundary. |
| `tests/test_scoring.py::EvidenceScoringRulesTests` | 11 | keep until replacement | Frozen config; checkpoint/history consistency; evidence IDs and answer deduplication; direction/reason safety; atomic rollback; idempotent replay; malformed ledger/first convergence; stability reset. Delete or merge only after table-driven compiled-graph scenarios prove all of these, not merely final accuracy. |
| `tests/test_single_turn_loop.py::SingleTurnToolExecutorTests` | 12 | replace | Verbatim/abbreviated quote grounding, multiple observations and runtime-derived positive/negative/mixed evidence, model-scoring rejection, atomic next-question/ranking validation, checkpoint failure, repair exhaustion, threshold latch, feature mapping, information judgment. Gate: graph E2E rows and contract privacy/rollback/repair tests assert external results and no partial mutation. |
| `tests/test_single_turn_loop.py::SingleTurnToolLoopTests` | 4 | replace | Quadra identity on resume, one answer per replay turn/current-answer visibility, live pause/resume telemetry, and HTTP retry/parse distinction. Gate: graph runtime/evaluation scenario and provider contract coverage. |
| `tests/test_single_turn_policy.py::SingleTurnPolicyTests` | 6 | keep | Decision/checkpoint identity, phase-specific single-turn tool surface, legacy-state isolation, repair budget, Quadra gate, and q24 uncertainty. This is the compact policy contract; graph E2E may supplement but not silently remove it. |
| `tests/test_single_turn_trace_cli.py::SingleTurnTraceTests` | 5 | merge/keep atomicity | Replace legacy trace projections with one graph-native privacy-safe artifact smoke and one CLI mode smoke. Keep the pair-write rollback invariant (`test_single_turn_pair_write_rolls_back_on_second_replace_failure`) until an equivalent evaluation artifact atomicity test passes. |

## Replacement gates before any later consolidation

Before removing or merging any row outside the exact 54-test cohort, all of
the following must be evidenced by passing tests at the supported boundary:

1. `test_agent_evaluation_e2e.py` covers steady convergence, all-ambiguous,
   reversal, Quadra conflict, repair exhaustion, and persistence failure,
   asserting only evaluation records, terminal state, visibility, and safe
   artifacts.
2. `test_evaluation_contract.py` covers cohort membership and split isolation,
   actual question-bank digest preflight, graph provenance, bounded retries,
   semantic-failure denominator behavior, cache/resume identity, per-pair
   atomic recovery, privacy canary, and private/safe publication.
3. `test_evaluation_metrics.py` covers Top-k raw counts, outcome buckets,
   conditional/failure-aware/paired denominators, trajectory metrics and
   unavailable semantics, partition aggregation, and nullable cost fields.
4. The formal runner uses `GraphRuntime` and compiled LangGraph with the
   expected result provenance; no `ToolLoop` result is accepted as A1.
5. Fast focused tests, retained contract tests, graph-native smoke, compile,
   and `git diff --check` pass. No real provider or frozen holdout run is a
   prerequisite for deleting tests; fake/offline gates are sufficient.

## Audit notes

- Baseline accounting is 247 tests. Removing only the exact table above gives
  193; the 65 figure is not a valid deletion target and must not be reached by
  broad file/class matching.
- Existing user changes and the separate information-observation task are
  outside this inventory and must remain untouched.
- Legacy production code is out of scope. The parity smoke remains until a
  separate decision retires that code.
