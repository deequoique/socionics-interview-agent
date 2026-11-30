from __future__ import annotations

from dataclasses import replace
import unittest

from langgraph.checkpoint.memory import MemorySaver

from socionics_agent.graph import GraphRuntime
from socionics_agent.graph.replay import replay_graph_identity, run_replay_assessment
from socionics_agent.pilot_evaluation import a1_arm, adapt_graph_result, final_answer_checks, pair_id_for
from socionics_agent.schemas import QuestionBank

from tests.helpers import complete_case


def _run_scenario(scenario: str):
    case = complete_case(f"whole_agent_{scenario}_012345")
    run_id = pair_id_for(case.respondent_id)
    request = {
        "operation": "tool_replay",
        "run_id": run_id,
        "mode": "threshold-stop",
        "scenario": scenario,
        "adapter": "fake",
        "case": case.to_public_dict(include_text=True),
        "question_bank": QuestionBank.default().to_dict(),
        "max_model_turns": 128,
        "max_retries": 0,
    }
    identity = replay_graph_identity(request, run_id=run_id)
    raw = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver()).invoke(
        request,
        thread_id=run_id,
        identity=identity,
    )
    return a1_arm(run_id, raw, "IEE", expected_identity=identity)


class AgentEvaluationE2ETests(unittest.TestCase):
    def test_unquoted_evidence_is_not_an_invalid_grounding_span(self) -> None:
        case = complete_case("whole_agent_unquoted_grounding_012345")
        run_id = pair_id_for(case.respondent_id)
        request = {
            "operation": "tool_replay",
            "run_id": run_id,
            "mode": "threshold-stop",
            "scenario": "steady_convergence",
            "adapter": "fake",
            "case": case.to_public_dict(include_text=True),
            "question_bank": QuestionBank.default().to_dict(),
            "max_model_turns": 128,
            "max_retries": 0,
        }
        identity = replay_graph_identity(request, run_id=run_id)
        raw = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver()).invoke(
            request,
            thread_id=run_id,
            identity=identity,
        )
        adapted = adapt_graph_result(
            raw,
            pair_id=run_id,
            expected_identity=identity,
        )
        top_candidate = adapted.report.top_candidates[0]
        referenced_ids = set(top_candidate.support_evidence_ids + top_candidate.counter_evidence_ids)
        for evidence_id in referenced_ids:
            evidence = adapted.state.evidence_ledger[evidence_id]
            adapted.state.evidence_ledger[evidence_id] = replace(
                evidence,
                source_start=None,
                source_end=None,
            )

        checks = final_answer_checks(adapted, reference_type="IEE")

        self.assertTrue(checks["grounding"]["valid"])
        self.assertEqual(checks["grounding"]["uncited_reference_count"], len(referenced_ids))

    def test_steady_convergence_is_early_completed_and_grounded(self) -> None:
        arm = _run_scenario("steady_convergence")
        self.assertEqual(arm.status, "completed")
        self.assertEqual(arm.trajectory.answered_question_count, 3)
        self.assertEqual(arm.trajectory.stop_reason, "score_threshold_reached")
        self.assertEqual(arm.score.predicted_type, "IEE")
        self.assertTrue(arm.score.top1_hit)
        self.assertTrue(arm.score.top4_hit)
        self.assertEqual(arm.trajectory.quadra_status, "consistent")
        self.assertTrue(arm.final_answer_checks["grounding"]["valid"])

    def test_ambiguous_case_reaches_q24_as_uncertain(self) -> None:
        arm = _run_scenario("ambiguous_no_convergence")
        self.assertEqual(arm.status, "completed")
        self.assertEqual(arm.trajectory.answered_question_count, 24)
        self.assertTrue(arm.trajectory.uncertain)
        self.assertEqual(arm.trajectory.stop_reason, "insufficient_information")

    def test_reversal_case_does_not_latch_early_threshold(self) -> None:
        arm = _run_scenario("reversal_after_convergence")
        self.assertEqual(arm.status, "completed")
        self.assertFalse(arm.trajectory.threshold_stop_latched)
        self.assertEqual(arm.trajectory.answered_question_count, 24)
        self.assertEqual(arm.trajectory.stop_reason, "all_24_completed")
        self.assertEqual(arm.score.predicted_type, "ILI")
        self.assertFalse(arm.score.top1_hit)
        self.assertFalse(arm.score.top4_hit)

    def test_quadra_conflict_blocks_threshold_but_finalizes_uncertain(self) -> None:
        arm = _run_scenario("quadra_conflict")
        self.assertEqual(arm.status, "completed")
        self.assertEqual(arm.score.predicted_type, "IEE")
        self.assertTrue(arm.score.top1_hit)
        self.assertTrue(arm.score.top4_hit)
        self.assertEqual(arm.trajectory.answered_question_count, 24)
        self.assertFalse(arm.trajectory.threshold_stop_latched)
        self.assertEqual(arm.trajectory.stop_reason, "insufficient_information")
        self.assertEqual(arm.trajectory.quadra_status, "conflict")
        self.assertFalse(arm.trajectory.quadra_gate_eligible)
        self.assertGreaterEqual(arm.trajectory.quadra_conflict_count, 1)

    def test_decision_repair_exhaustion_is_a_terminal_failed_arm(self) -> None:
        arm = _run_scenario("decision_repair_exhaustion")
        self.assertEqual(arm.status, "failed")
        self.assertEqual(arm.failure_code, "decision_repair_exhausted")
        self.assertEqual(arm.failure_category, "repair_exhaustion")
        self.assertIsNone(arm.score)
        self.assertIsNone(arm.trajectory)
        self.assertEqual(arm.final_answer_checks["status"], "unavailable")

    def test_persistence_failure_is_a_terminal_failed_arm(self) -> None:
        arm = _run_scenario("persistence_failure")
        self.assertEqual(arm.status, "failed")
        self.assertEqual(arm.failure_code, "checkpoint_error")
        self.assertEqual(arm.failure_category, "checkpoint")
        self.assertIsNone(arm.score)
        self.assertIsNone(arm.trajectory)
        self.assertEqual(arm.final_answer_checks["status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
