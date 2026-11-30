from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.constants import SINGLE_TURN_TOOL_PROTOCOL_VERSION, SOCIONICS_TYPES
from socionics_agent.errors import ValidationError
from socionics_agent.loop import (
    DeterministicSingleTurnToolCallingAdapter,
    ScriptedToolCallingAdapter,
    ToolCall,
    ToolLoop,
)
from socionics_agent.policy import SingleTurnScoredFullReplayPolicy, SingleTurnThresholdStopPolicy
from socionics_agent.scoring import EvidenceScoringConfig
from socionics_agent.schemas import Answer, QuestionBank, RunState
from socionics_agent.state_store import InMemoryCheckpointStore
from socionics_agent.tools import LiveAnswerSource, ReplayAnswerSource, ToolExecutor

from tests.helpers import complete_case


def _ranking(leader: str = "IEE") -> list[str]:
    return [leader] + [candidate for candidate in SOCIONICS_TYPES if candidate != leader]


def _decision(answer_text: str, *, call_id: str = "decision", next_question: str | None = "q02") -> dict:
    return {
        "observations": [
            {
                "observation": "Synthetic support observation.",
                "effect": "supports",
                "candidate_scope": ["IEE"],
                "alternative_explanations": [],
                "strength": "strong",
                "source_quote": answer_text,
            }
        ],
        "candidate_order": _ranking(),
        "ranking_rationale": "Synthetic deterministic ranking.",
        "open_discriminations": [],
        "next_question": (
            None
            if next_question is None
            else {
                "question_id": next_question,
                "discrimination_intent": {
                    "target": "Synthetic follow-up",
                    "reason": "Continue the one-question loop.",
                },
            }
        ),
        "agent_would_stop": False,
        "stop_rationale": None,
    }


def _single_executor(*, store=None, case=None):
    case = case or complete_case("r_single_turn_executor_012345")
    state = RunState.new(
        run_id="run_single_turn_executor",
        protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
        model_version="single-turn-test-model",
        mode="adaptive_24q_tools",
    )
    return ToolExecutor(
        question_bank=QuestionBank.default(),
        state=state,
        answer_source=ReplayAnswerSource(case),
        checkpoint_store=store or InMemoryCheckpointStore(),
        policy=SingleTurnScoredFullReplayPolicy(),
    ), case


class _FailAfterSaves:
    def __init__(self, successful_saves: int) -> None:
        self.delegate = InMemoryCheckpointStore()
        self.successful_saves = successful_saves
        self.save_count = 0

    def save(self, checkpoint) -> None:
        if self.save_count >= self.successful_saves:
            raise OSError("synthetic checkpoint failure")
        self.delegate.save(checkpoint)
        self.save_count += 1

    def load(self, run_id):
        return self.delegate.load(run_id)


class _TransientProviderAdapter:
    model_version = "transient-single-turn-model"
    synthetic = True

    def __init__(self) -> None:
        self.delegate = DeterministicSingleTurnToolCallingAdapter()
        self.requests = []
        self.failed = False

    def respond(self, request):
        self.requests.append(request)
        if not self.failed:
            self.failed = True
            raise AdapterError("synthetic upstream failure", code="provider_http_502", status_code=502)
        return self.delegate.respond(request)


class _MalformedProviderAdapter:
    model_version = "malformed-single-turn-model"
    synthetic = True

    def __init__(self) -> None:
        self.requests = []

    def respond(self, request):
        self.requests.append(request)
        return {
            "tool_calls": [
                {
                    "name": "select_question",
                    "id": "malformed-select",
                    "arguments": "{not-json",
                }
            ]
        }


class SingleTurnToolExecutorTests(unittest.TestCase):
    def test_non_ambiguous_observation_can_omit_source_quote(self) -> None:
        executor, case = _single_executor()
        selected = executor.execute(
            ToolCall(
                "select-unquoted-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        self.assertTrue(selected.ok)

        decision = _decision(case.answers[0].text)
        decision["observations"][0].pop("source_quote")
        accepted = executor.execute(
            ToolCall("unquoted-decision", "submit_turn_decision", decision)
        )

        self.assertTrue(accepted.ok)
        evidence = next(iter(executor.state.evidence_ledger.values()))
        self.assertIsNone(evidence.source_start)
        self.assertIsNone(evidence.source_end)
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 2)

    def test_non_ambiguous_observation_can_use_null_source_quote(self) -> None:
        executor, case = _single_executor()
        selected = executor.execute(
            ToolCall(
                "select-null-quote-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        self.assertTrue(selected.ok)

        decision = _decision(case.answers[0].text)
        decision["observations"][0]["source_quote"] = None
        accepted = executor.execute(
            ToolCall("null-quote-decision", "submit_turn_decision", decision)
        )

        self.assertTrue(accepted.ok)
        evidence = next(iter(executor.state.evidence_ledger.values()))
        self.assertIsNone(evidence.source_start)
        self.assertIsNone(evidence.source_end)
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 2)

    def test_abbreviated_quote_maps_ordered_verbatim_segments_to_real_span(self) -> None:
        executor, case = _single_executor()
        selected = executor.execute(
            ToolCall(
                "select-abbreviated-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        self.assertTrue(selected.ok)
        answer_text = case.answers[0].text
        decision = _decision(answer_text)
        decision["observations"][0]["source_quote"] = (
            f"{answer_text[:7]}…{answer_text[-7:]}"
        )
        accepted = executor.execute(
            ToolCall("abbreviated-decision", "submit_turn_decision", decision)
        )
        self.assertTrue(accepted.ok)
        evidence = next(iter(executor.state.evidence_ledger.values()))
        self.assertEqual(evidence.source_start, 0)
        self.assertEqual(evidence.source_end, len(answer_text))

    def test_abbreviated_quote_rejects_any_non_verbatim_segment(self) -> None:
        executor, case = _single_executor()
        executor.execute(
            ToolCall(
                "select-invalid-abbreviated-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        decision = _decision(case.answers[0].text)
        decision["observations"][0]["source_quote"] = "private…not in answer"
        rejected = executor.execute(
            ToolCall("invalid-abbreviated-decision", "submit_turn_decision", decision)
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.error_code, "invalid_source_span")

    def test_one_turn_can_score_from_multiple_observations_of_same_answer(self) -> None:
        executor, case = _single_executor()
        selected = executor.execute(
            ToolCall(
                "select-multi-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        self.assertTrue(selected.ok)
        decision = _decision(case.answers[0].text)
        second_observation = dict(decision["observations"][0])
        second_observation["observation"] = "A second distinct observation."
        decision["observations"].append(second_observation)
        accepted = executor.execute(
            ToolCall("multi-observation-decision", "submit_turn_decision", decision)
        )
        self.assertTrue(accepted.ok)
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 2)
        application = executor.state.score_application_history[0]
        self.assertEqual(application.answer_ids, (case.answers[0].answer_id,))
        self.assertEqual(len(application.evidence_ids), 2)

    def test_runtime_derives_negative_score_and_counterevidence(self) -> None:
        executor, case = _single_executor()
        executor.execute(
            ToolCall(
                "select-system-score-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        decision = _decision(case.answers[0].text)
        decision["observations"][0]["effect"] = "contradicts"
        accepted = executor.execute(
            ToolCall("system-negative-decision", "submit_turn_decision", decision)
        )
        self.assertTrue(accepted.ok)
        candidate = executor.state.candidate_ledger["IEE"]
        self.assertEqual(candidate.score, -2)
        self.assertEqual(candidate.support_evidence_ids, [])
        self.assertEqual(len(candidate.counter_evidence_ids), 1)

    def test_runtime_scores_mixed_direction_evidence_as_zero(self) -> None:
        executor, case = _single_executor()
        executor.execute(
            ToolCall(
                "select-mixed-score-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        decision = _decision(case.answers[0].text)
        contradiction = dict(decision["observations"][0])
        contradiction["observation"] = "Synthetic counter observation."
        contradiction["effect"] = "contradicts"
        decision["observations"].append(contradiction)
        accepted = executor.execute(
            ToolCall("mixed-score-decision", "submit_turn_decision", decision)
        )
        self.assertTrue(accepted.ok)
        candidate = executor.state.candidate_ledger["IEE"]
        self.assertEqual(candidate.score, 0)
        self.assertEqual(len(candidate.support_evidence_ids), 1)
        self.assertEqual(len(candidate.counter_evidence_ids), 1)
        self.assertEqual(executor.state.score_application_history, [])

    def test_model_authored_score_is_rejected(self) -> None:
        executor, case = _single_executor()
        executor.execute(
            ToolCall(
                "select-model-score-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        decision = _decision(case.answers[0].text)
        decision["candidate_changes"] = [{"candidate_type": "IEE", "score_delta": 2}]
        rejected = executor.execute(
            ToolCall("model-score-decision", "submit_turn_decision", decision)
        )
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.error_code, "model_candidate_updates_forbidden")
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 0)

    def test_select_decision_next_question_is_one_turn_and_atomic_on_invalid_ranking(self) -> None:
        executor, case = _single_executor()
        selected = executor.execute(
            ToolCall(
                "select-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        self.assertTrue(selected.ok)
        self.assertEqual(executor.state.phase, "analyzing")
        self.assertEqual(executor.state.current_turn.question_id, "q01")
        self.assertEqual(executor.state.current_turn.answer_id, selected.result["answer_id"])

        invalid = _decision(case.answers[0].text)
        invalid["candidate_order"] = ["IEE"] * len(SOCIONICS_TYPES)
        rejected = executor.execute(ToolCall("invalid-decision", "submit_turn_decision", invalid))
        self.assertFalse(rejected.ok)
        self.assertEqual(rejected.error_code, "invalid_ranking")
        self.assertEqual(rejected.error_details, {"field": "candidate_order"})
        self.assertEqual(executor.state.phase, "analyzing")
        self.assertEqual(executor.state.current_turn.status, "pending_decision")
        self.assertEqual(executor.state.current_turn.decision_attempts, 1)
        self.assertEqual(executor.state.evidence_ledger, {})
        self.assertEqual(executor.state.score_application_history, [])
        self.assertEqual(executor.state.candidate_ledger["IEE"].score, 0.0)
        self.assertEqual(executor.state.candidate_ranking, [])

        accepted = executor.execute(ToolCall("valid-decision", "submit_turn_decision", _decision(case.answers[0].text)))
        self.assertTrue(accepted.ok)
        self.assertEqual(executor.state.turn_history[0].question_id, "q01")
        self.assertEqual(executor.state.turn_history[0].next_question_id, "q02")
        self.assertEqual(executor.state.current_turn.question_id, "q02")
        self.assertEqual(executor.state.current_turn.answer_id, case.answers[1].answer_id)
        self.assertEqual(executor.state.phase, "analyzing")
        self.assertEqual(len(executor.state.evidence_ledger), 1)

    def test_checkpoint_failure_stops_loop_without_reanalyzing_current_answer(self) -> None:
        store = _FailAfterSaves(2)  # initialization and seed selection succeed
        adapter = DeterministicSingleTurnToolCallingAdapter()
        case = complete_case("r_single_turn_checkpoint_failure_012345")
        result = ToolLoop(
            QuestionBank.default(),
            adapter,
            checkpoint_store=store,
            policy=SingleTurnScoredFullReplayPolicy(),
            max_model_turns=16,
        ).run(case, run_id="run_single_turn_checkpoint_failure")
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failure_code, "checkpoint_error")
        self.assertEqual(len(adapter.requests), 2)  # select + one decision only
        self.assertEqual(result.state.phase, "failed")
        self.assertEqual(result.state.asked_question_ids, ["q01"])
        self.assertEqual(result.state.answered_question_ids, ["q01"])
        self.assertIsNotNone(result.state.current_turn)
        self.assertEqual(result.state.current_turn.status, "pending_decision")
        self.assertEqual(result.state.current_turn.answer_id, case.answers[0].answer_id)
        self.assertEqual(result.state.evidence_ledger, {})
        self.assertEqual(result.state.score_application_history, [])

    def test_repair_exhaustion_requires_explicit_same_answer_resume(self) -> None:
        case = complete_case("r_single_turn_repair_exhaustion_012345")
        store = InMemoryCheckpointStore()
        bad_decision = _decision(case.answers[0].text)
        bad_decision["observations"][0]["source_quote"] = "not present in answer"
        first = ToolLoop(
            QuestionBank.default(),
            ScriptedToolCallingAdapter(
                [
                    {
                        "name": "select_question",
                        "id": "repair-select",
                        "arguments": {
                            "question_id": "q01",
                            "discrimination_intent": {"target": "seed", "reason": "start"},
                        },
                    },
                    *[
                        {
                            "name": "submit_turn_decision",
                            "id": f"bad-decision-{index}",
                            "arguments": bad_decision,
                        }
                        for index in range(1, 6)
                    ],
                ]
            ),
            checkpoint_store=store,
            policy=SingleTurnScoredFullReplayPolicy(),
            max_model_turns=16,
        )
        exhausted = first.run(case, run_id="run_single_turn_repair_exhaustion")
        self.assertEqual(exhausted.failure_code, "decision_repair_exhausted")
        self.assertEqual(exhausted.state.current_turn.question_id, "q01")
        self.assertEqual(exhausted.state.current_turn.answer_id, case.answers[0].answer_id)
        self.assertEqual(exhausted.state.current_turn.decision_attempts, 5)
        identity = {
            key: exhausted.state.to_dict(include_reasoning=True)[key]
            for key in (
                "run_id",
                "protocol_version",
                "runtime_policy_name",
                "runtime_policy_version",
                "runtime_policy_digest",
                "tool_schema_digest",
            )
        }

        ordinary_adapter = ScriptedToolCallingAdapter([], model_version="scripted-tool-adapter")
        ordinary = ToolLoop(
            QuestionBank.default(),
            ordinary_adapter,
            checkpoint_store=store,
            policy=SingleTurnScoredFullReplayPolicy(),
        ).run(case, run_id="run_single_turn_repair_exhaustion", resume=True)
        self.assertEqual(ordinary.failure_code, "decision_repair_exhausted")
        self.assertEqual(ordinary_adapter.requests, [])
        self.assertEqual(ordinary.state.current_turn.decision_attempts, 5)

        resumed = ToolLoop(
            QuestionBank.default(),
            DeterministicSingleTurnToolCallingAdapter(model_version="scripted-tool-adapter"),
            checkpoint_store=store,
            policy=SingleTurnScoredFullReplayPolicy(),
            max_model_turns=64,
        ).resume_after_decision_repair_exhaustion(
            case,
            run_id="run_single_turn_repair_exhaustion",
        )
        self.assertEqual(resumed.status, "completed")
        self.assertEqual(len(resumed.state.turn_history), 24)
        self.assertEqual(resumed.state.turn_history[0].question_id, "q01")
        self.assertEqual(
            len([record for record in resumed.state.tool_call_log if record.call_id == "repair-select"]),
            1,
        )
        resumed_payload = resumed.state.to_dict(include_reasoning=True)
        for key, value in identity.items():
            self.assertEqual(resumed_payload[key], value)

    def test_threshold_latch_ignores_proposed_next_question(self) -> None:
        policy = SingleTurnThresholdStopPolicy(
            scoring_config=EvidenceScoringConfig(
                min_leader_score=2,
                min_margin=1,
                min_stable_batches=1,
            )
        )
        adapter = DeterministicSingleTurnToolCallingAdapter()
        result = ToolLoop(
            QuestionBank.default(),
            adapter,
            checkpoint_store=InMemoryCheckpointStore(),
            policy=policy,
            max_model_turns=8,
        ).run(complete_case("r_single_turn_threshold_012345"), run_id="run_single_turn_threshold")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.state.answered_question_ids, ["q01", "q02", "q03"])
        self.assertEqual(result.state.asked_question_ids, ["q01", "q02", "q03"])
        self.assertTrue(result.state.threshold_stop_latched)
        self.assertEqual(result.state.quadra_assessment["status"], "consistent")
        self.assertEqual([record.tool_name for record in result.state.tool_call_log], [
            "select_question",
            "submit_turn_decision",
            "submit_turn_decision",
            "submit_turn_decision",
            "finalize_assessment",
        ])

    def test_observable_feature_mapping_is_runtime_owned_and_checkpointed(self) -> None:
        executor, case = _single_executor()
        executor.execute(
            ToolCall(
                "select-language-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        decision = _decision(case.answers[0].text)
        decision["observations"][0]["observable_features"] = [
            {"feature_id": "focus_roles_relationships", "strength": "strong"}
        ]
        accepted = executor.execute(ToolCall("decision-language-q01", "submit_turn_decision", decision))
        self.assertTrue(accepted.ok)
        signal_id = accepted.result["quadra_signal_ids"][0]
        signal = executor.state.quadra_signal_ledger[signal_id]
        self.assertEqual(signal["signal_id"], signal_id)
        self.assertEqual(signal["source_question_id"], "q01")
        self.assertEqual(signal["source_answer_id"], case.answers[0].answer_id)
        self.assertEqual(signal["feature_id"], "focus_roles_relationships")
        restored = RunState.from_dict(executor.state.to_dict(include_reasoning=True))
        self.assertEqual(restored.quadra_signal_ledger, executor.state.quadra_signal_ledger)
        self.assertEqual(restored.quadra_assessment, executor.state.quadra_assessment)

    def test_inline_information_judgment_is_audited_without_type_evidence(self) -> None:
        executor, case = _single_executor()
        executor.execute(
            ToolCall(
                "information-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        decision = _decision(case.answers[0].text)
        decision["observations"][0]["information_features"] = [
            {"feature_id": "sets_force_or_action_boundaries", "strength": "moderate"}
        ]
        decision["information_judgment"] = {
            "level": "low",
            "reason": "The answer gives a conclusion but little process detail.",
            "recommended_route": "ethics_relation",
        }
        before_scores = {
            key: value.score for key, value in executor.state.candidate_ledger.items()
        }
        accepted = executor.execute(ToolCall("information-decision-q01", "submit_turn_decision", decision))
        self.assertTrue(accepted.ok)
        self.assertEqual(executor.state.information_answer_streak, 1)
        self.assertEqual(len(executor.state.information_judgment_history), 1)
        judgment = executor.state.information_judgment_history[0]
        self.assertEqual(judgment["recommended_route"], "ethics_relation")
        self.assertEqual(judgment["question_id"], "q01")
        self.assertEqual(accepted.result["information_judgment"]["level"], "low")
        self.assertNotEqual(before_scores, {
            key: value.score for key, value in executor.state.candidate_ledger.items()
        })
        self.assertEqual(len(executor.state.information_signal_ledger), 1)


class SingleTurnToolLoopTests(unittest.TestCase):
    def test_resume_rejects_changed_quadra_registry_digest(self) -> None:
        store = InMemoryCheckpointStore()
        case = complete_case("r_single_turn_quadra_digest_012345")
        first = ToolLoop(
            QuestionBank.default(),
            DeterministicSingleTurnToolCallingAdapter(model_version="quadra-digest-model"),
            checkpoint_store=store,
            policy=SingleTurnScoredFullReplayPolicy(),
            max_model_turns=1,
        ).run(case, run_id="run_single_turn_quadra_digest")
        self.assertEqual(first.status, "failed")

        changed_rules = SimpleNamespace(version="0.1.0", digest="changed_registry_digest")
        with patch("socionics_agent.policy.QuadraRules", return_value=changed_rules):
            resumed = ToolLoop(
                QuestionBank.default(),
                DeterministicSingleTurnToolCallingAdapter(model_version="quadra-digest-model"),
                checkpoint_store=store,
                policy=SingleTurnScoredFullReplayPolicy(),
            )
            with self.assertRaises(ValidationError) as raised:
                resumed.run(case, run_id="run_single_turn_quadra_digest", resume=True)
        self.assertEqual(str(raised.exception), "checkpoint assessment policy config mismatch")

    def test_full_replay_has_one_answer_per_model_turn_and_bounded_visibility(self) -> None:
        adapter = DeterministicSingleTurnToolCallingAdapter()
        case = complete_case("r_single_turn_full_replay_012345")
        result = ToolLoop(
            QuestionBank.default(),
            adapter,
            checkpoint_store=InMemoryCheckpointStore(),
            policy=SingleTurnScoredFullReplayPolicy(),
            max_model_turns=64,
        ).run(case, run_id="run_single_turn_full_replay")
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.state.answered_question_ids), 24)
        self.assertEqual(len(adapter.requests), 26)
        self.assertEqual(len(result.state.provider_telemetry), 26)
        self.assertEqual(
            [item["model_turn_index"] for item in result.state.provider_telemetry],
            list(range(1, 27)),
        )
        self.assertEqual(
            [item["http_attempt_index"] for item in result.state.provider_telemetry],
            list(range(1, 27)),
        )
        self.assertEqual(
            [record.tool_name for record in result.state.tool_call_log].count("submit_turn_decision"),
            24,
        )
        for request in adapter.requests:
            names = [tool["name"] for tool in request.tools]
            self.assertIn(request.state_summary["phase"], {"selecting_seed", "analyzing", "finalizing"})
            if request.state_summary["phase"] == "selecting_seed":
                self.assertEqual(names, ["select_question"])
            elif request.state_summary["phase"] == "analyzing":
                self.assertEqual(names, ["submit_turn_decision"])
                current = request.state_summary["current_turn"]
                self.assertEqual(current["question_id"], current["answer"]["question_id"])
                self.assertEqual(current["answer"]["text"], f"private synthetic answer {current['question_id']}")
            else:
                self.assertEqual(names, ["finalize_assessment"])
            self.assertNotIn("inspect_state", names)
            self.assertNotIn("get_answer_refs", names)
            self.assertNotIn("record_observations", names)
            self.assertNotIn("revise_candidates", names)
            current = request.state_summary.get("current_turn")
            if current and current.get("question_id") != "q24":
                self.assertNotIn("private synthetic answer q24", str(current))

    def test_live_pause_resume_keeps_one_pending_question_and_monotonic_telemetry(self) -> None:
        source = LiveAnswerSource()
        adapter = DeterministicSingleTurnToolCallingAdapter(model_version="live-single-turn-model")
        store = InMemoryCheckpointStore()
        loop = ToolLoop(
            QuestionBank.default(),
            adapter,
            answer_source=source,
            checkpoint_store=store,
            policy=SingleTurnScoredFullReplayPolicy(),
            max_model_turns=8,
        )
        paused = loop.run(respondent_id="r_single_turn_live_012345", run_id="run_single_turn_live")
        self.assertEqual(paused.status, "paused")
        self.assertEqual(paused.state.pending_question_ids, ["q01"])
        self.assertEqual(paused.state.answered_question_ids, [])
        # Simulate a process restart: the next loop has a fresh adapter and
        # answer source but resumes the same durable checkpoint identity.
        restarted_source = LiveAnswerSource()
        restarted_adapter = DeterministicSingleTurnToolCallingAdapter(model_version="live-single-turn-model")
        restarted_loop = ToolLoop(
            QuestionBank.default(),
            restarted_adapter,
            answer_source=restarted_source,
            checkpoint_store=store,
            policy=SingleTurnScoredFullReplayPolicy(),
            max_model_turns=8,
        )
        submitted = restarted_loop.submit_answers(
            [Answer("answer_live_q01", "q01", "live answer q01")],
            run_id="run_single_turn_live",
            respondent_id="r_single_turn_live_012345",
        )
        self.assertTrue(submitted.ok)
        continued = restarted_loop.run(
            respondent_id="r_single_turn_live_012345",
            run_id="run_single_turn_live",
            resume=True,
        )
        self.assertEqual(continued.status, "paused")
        self.assertEqual(continued.state.answered_question_ids, ["q01"])
        self.assertEqual(continued.state.pending_question_ids, ["q02"])
        self.assertEqual(continued.state.asked_question_ids, ["q01", "q02"])
        self.assertEqual([item["model_turn_index"] for item in continued.state.provider_telemetry], [1, 2])
        self.assertEqual([item["http_attempt_index"] for item in continued.state.provider_telemetry], [1, 2])
        self.assertEqual(len(restarted_adapter.requests), 1)

    def test_http_retry_status_and_response_parse_are_distinct(self) -> None:
        policy = SingleTurnThresholdStopPolicy(
            scoring_config=EvidenceScoringConfig(
                min_leader_score=2,
                min_margin=1,
                min_stable_batches=1,
            )
        )
        transient = _TransientProviderAdapter()
        result = ToolLoop(
            QuestionBank.default(),
            transient,
            checkpoint_store=InMemoryCheckpointStore(),
            policy=policy,
            max_retries=1,
            max_model_turns=8,
        ).run(complete_case("r_single_turn_telemetry_012345"), run_id="run_single_turn_telemetry")
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.state.provider_telemetry), 6)
        first, second = result.state.provider_telemetry[:2]
        self.assertEqual(first["http_attempt_index"], 1)
        self.assertEqual(second["http_attempt_index"], 2)
        self.assertEqual(first["model_turn_index"], second["model_turn_index"])
        self.assertEqual(first["status_code"], 502)
        self.assertEqual(first["provider_status"], 502)
        self.assertEqual(first["safe_error_code"], "provider_http_502")
        self.assertEqual(first["retry_count"], 0)
        self.assertEqual(second["retry_count"], 1)

        malformed = _MalformedProviderAdapter()
        failed = ToolLoop(
            QuestionBank.default(),
            malformed,
            checkpoint_store=InMemoryCheckpointStore(),
            policy=SingleTurnScoredFullReplayPolicy(),
            max_retries=3,
        ).run(complete_case("r_single_turn_parse_error_012345"), run_id="run_single_turn_parse_error")
        self.assertEqual(failed.failure_code, "invalid_agent_response")
        self.assertEqual(len(malformed.requests), 1)
        self.assertEqual(len(failed.state.provider_telemetry), 1)
        self.assertEqual(failed.state.provider_telemetry[0]["http_attempt_index"], 1)
        self.assertEqual(failed.state.provider_telemetry[0]["retry_count"], 0)
        self.assertEqual(failed.state.provider_telemetry[0]["safe_error_code"], "invalid_agent_response")


if __name__ == "__main__":
    unittest.main()
