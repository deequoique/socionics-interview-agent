from __future__ import annotations

import unittest

from socionics_agent.constants import (
    FULL_REPLAY_TOOL_PROTOCOL_VERSION,
    SINGLE_TURN_TOOL_PROTOCOL_VERSION,
    SOCIONICS_TYPES,
)
from socionics_agent.errors import ValidationError
from socionics_agent.policy import (
    AssessmentPolicyError,
    BaseFullReplayPolicy,
    SingleTurnScoredFullReplayPolicy,
    SingleTurnThresholdStopPolicy,
)
from socionics_agent.schemas import AnalysisBatchState, AssessmentTurnState, QuestionBank, RunState
from socionics_agent.scoring import EvidenceScoringConfig
from socionics_agent.tools import ToolCall, ToolExecutor
from socionics_agent.tools import ReplayAnswerSource

from tests.helpers import complete_case


def _single_state() -> RunState:
    return RunState.new(
        run_id="run_single_turn_policy",
        protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
        model_version="single-turn-test-model",
        mode="adaptive_24q_tools",
    )


class SingleTurnPolicyTests(unittest.TestCase):
    def test_turn_and_checkpoint_round_trip_require_decision_identity(self) -> None:
        turn = AssessmentTurnState(
            turn_id="turn_schema_01",
            question_id="q01",
            answer_id="answer_schema_01",
            status="decided",
            evidence_ids=["evidence_schema_01"],
            decision_call_id="decision_schema_01",
            next_question_id="q02",
            created_sequence=1,
            decided_sequence=2,
            decision_attempts=1,
        )
        self.assertEqual(AssessmentTurnState.from_dict(turn.to_dict()).to_dict(), turn.to_dict())

        state = _single_state()
        state.phase = "analyzing"
        state.asked_question_ids = ["q01"]
        state.answered_question_ids = ["q01"]
        state.answered_answer_ids = ["answer_schema_01"]
        state.current_turn = AssessmentTurnState(
            turn_id="turn_schema_pending",
            question_id="q01",
            answer_id="answer_schema_01",
            status="pending_decision",
            created_sequence=1,
        )
        restored = RunState.from_dict(state.to_dict(include_reasoning=True))
        self.assertEqual(restored.to_dict(include_reasoning=True), state.to_dict(include_reasoning=True))

        with self.assertRaises(ValidationError):
            AssessmentTurnState(
                turn_id="turn_schema_invalid",
                question_id="q01",
                answer_id="answer_schema_01",
                status="decided",
                decided_sequence=1,
            )

    def test_single_turn_tool_surface_is_phase_specific_and_has_no_batch_arguments(self) -> None:
        policy = SingleTurnScoredFullReplayPolicy()
        state = _single_state()
        self.assertEqual(
            [item["name"] for item in policy.tool_definitions_for_state(state)],
            ["select_question"],
        )
        state.phase = "analyzing"
        self.assertEqual(
            [item["name"] for item in policy.tool_definitions_for_state(state)],
            ["submit_turn_decision"],
        )
        state.phase = "finalizing"
        self.assertEqual(
            [item["name"] for item in policy.tool_definitions_for_state(state)],
            ["finalize_assessment"],
        )
        serialized = str(policy.tool_definitions())
        self.assertNotIn("question_ids", serialized)
        self.assertIn("question_id", serialized)
        self.assertNotIn("score_delta", serialized)
        self.assertNotIn("candidate_changes", serialized)
        self.assertNotIn("support_observation_refs", serialized)
        self.assertNotIn("counter_observation_refs", serialized)

    def test_single_turn_and_legacy_batch_state_cannot_be_mixed(self) -> None:
        case = complete_case("r_single_turn_isolation_012345")
        single_state = _single_state()
        single_state.current_batch = AnalysisBatchState(
            batch_id="batch_should_not_be_here",
            question_ids=("q01",),
        )
        with self.assertRaises(ValidationError):
            RunState.from_dict(single_state.to_dict(include_reasoning=True))

        legacy_state = RunState.new(
            run_id="run_legacy_isolation",
            protocol_version=FULL_REPLAY_TOOL_PROTOCOL_VERSION,
            model_version="single-turn-test-model",
            mode="adaptive_24q_tools",
        )
        with self.assertRaises(ValidationError):
            ToolExecutor(
                question_bank=QuestionBank.default(),
                state=legacy_state,
                answer_source=ReplayAnswerSource(case),
                policy=SingleTurnScoredFullReplayPolicy(),
            )

        with self.assertRaises(ValidationError):
            ToolExecutor(
                question_bank=QuestionBank.default(),
                state=_single_state(),
                answer_source=ReplayAnswerSource(case),
                policy=BaseFullReplayPolicy(),
            )

    def test_policy_rejects_decision_after_repair_budget_is_exhausted(self) -> None:
        policy = SingleTurnScoredFullReplayPolicy(max_decision_repairs=4)
        state = _single_state()
        state.phase = "analyzing"
        state.asked_question_ids = ["q01"]
        state.answered_question_ids = ["q01"]
        state.answered_answer_ids = ["answer_policy_01"]
        state.current_turn = AssessmentTurnState(
            turn_id="turn_policy_exhausted",
            question_id="q01",
            answer_id="answer_policy_01",
            status="pending_decision",
            decision_attempts=5,
        )
        with self.assertRaises(AssessmentPolicyError) as raised:
            policy.validate_tool_call(
                state,
                ToolCall("decision-after-exhaustion", "submit_turn_decision", {}),
            )
        self.assertEqual(raised.exception.code, "decision_repair_exhausted")

    def test_threshold_convergence_without_quadra_evidence_does_not_latch(self) -> None:
        case = complete_case("r_single_turn_no_quadra_012345")
        state = _single_state()
        executor = ToolExecutor(
            question_bank=QuestionBank.default(),
            state=state,
            answer_source=ReplayAnswerSource(case),
            policy=SingleTurnThresholdStopPolicy(
                scoring_config=EvidenceScoringConfig(
                    min_leader_score=2,
                    min_margin=1,
                    min_stable_batches=1,
                )
            ),
        )
        selected = executor.execute(
            ToolCall(
                "select-no-quadra-q01",
                "select_question",
                {
                    "question_id": "q01",
                    "discrimination_intent": {"target": "seed", "reason": "start"},
                },
            )
        )
        decision = {
            "observations": [
                {
                    "observation": "Synthetic support observation.",
                    "effect": "supports",
                    "candidate_scope": ["IEE"],
                    "alternative_explanations": [],
                    "strength": "strong",
                    "source_quote": case.answers[0].text,
                }
            ],
            "candidate_order": ["IEE"] + [item for item in SOCIONICS_TYPES if item != "IEE"],
            "ranking_rationale": "Synthetic ranking.",
            "open_discriminations": [],
            "next_question": {
                "question_id": "q02",
                "discrimination_intent": {"target": "Quadra", "reason": "Collect language evidence."},
            },
            "agent_would_stop": False,
            "stop_rationale": None,
        }
        accepted = executor.execute(ToolCall("decision-no-quadra-q01", "submit_turn_decision", decision))
        self.assertTrue(selected.ok)
        self.assertTrue(accepted.ok)
        self.assertTrue(executor.state.convergence_history[-1].threshold_reached)
        self.assertFalse(executor.state.threshold_stop_latched)
        self.assertIsNone(executor.state.quadra_assessment)
        self.assertEqual(executor.state.phase, "analyzing")
        self.assertEqual(executor.state.current_turn.question_id, "q02")

    def test_q24_conflict_requires_uncertain_finalization(self) -> None:
        state = _single_state()
        state.phase = "finalizing"
        state.asked_question_ids = [f"q{index:02d}" for index in range(1, 25)]
        state.answered_question_ids = list(state.asked_question_ids)
        state.answered_answer_ids = [f"answer_policy_{index:02d}" for index in range(1, 25)]
        state.quadra_signal_ledger = {
            "qs_policy_conflict": {
                "axis_id": "quadra.object_vs_relation",
                "polarity": "negative",
                "strength": "strong",
            }
        }
        state.quadra_assessment = {
            "status": "conflict",
            "confidence": "high",
            "top_quadra": "Beta",
            "candidate_quadra": "Delta",
        }
        policy = SingleTurnScoredFullReplayPolicy()
        ranking = ["IEE"] + [item for item in SOCIONICS_TYPES if item != "IEE"]
        with self.assertRaises(AssessmentPolicyError) as raised:
            policy.validate_tool_call(
                state,
                ToolCall(
                    "finalize-conflict-certain",
                    "finalize_assessment",
                    {
                        "candidate_order": ranking,
                        "uncertainty": [],
                        "stop_reason": "all_24_completed",
                    },
                ),
            )
        self.assertEqual(raised.exception.code, "quadra_verification_incomplete")
        policy.validate_tool_call(
            state,
            ToolCall(
                "finalize-conflict-uncertain",
                "finalize_assessment",
                {
                    "candidate_order": ranking,
                    "uncertainty": ["16-type and language-style layers disagree."],
                    "stop_reason": "insufficient_information",
                },
            ),
        )


if __name__ == "__main__":
    unittest.main()
