from __future__ import annotations

import unittest

from socionics_agent.evaluation import (
    RunScore,
    aggregate_run_scores,
    aggregate_trajectory_metrics,
    paired_score_differences,
)
from socionics_agent.constants import SOCIONICS_TYPES


def _score(run_id: str, reference: str, predicted: str) -> RunScore:
    ranking = (predicted,) + tuple(item for item in SOCIONICS_TYPES if item != predicted)
    return RunScore(
        run_id=run_id,
        reference_type=reference,
        top1_hit=predicted == reference,
        top3_hit=reference in ranking[:3],
        top4_hit=reference in ranking[:4],
        predicted_type=predicted,
    )


class EvaluationMetricsTests(unittest.TestCase):
    def test_outcomes_and_denominators_are_failure_aware(self) -> None:
        scores = (
            _score("run-success", "IEE", "IEE"),
            _score("run-partial", "EII", "EIE"),
            _score("run-incorrect", "IEE", "LSE"),
        )
        report = aggregate_run_scores(scores, cohort_size=4)
        self.assertEqual(report["outcomes"]["success"]["numerator"], 1)
        self.assertEqual(report["outcomes"]["partial"]["numerator"], 1)
        self.assertEqual(report["outcomes"]["incorrect"]["numerator"], 1)
        self.assertEqual(report["outcomes"]["failed"]["numerator"], 1)
        self.assertEqual(report["coverage"], {"numerator": 3, "denominator": 4, "rate": 0.75})
        self.assertEqual(report["conditional"]["top1"]["denominator"], 3)
        self.assertEqual(report["failure_aware"]["top1_hit"]["denominator"], 4)

    def test_paired_changes_keep_improved_regressed_and_unchanged(self) -> None:
        left = (_score("a", "IEE", "IEE"), _score("b", "IEE", "LSE"))
        right = (_score("a", "IEE", "ILI"), _score("b", "IEE", "IEE"))
        report = paired_score_differences(left, right, left_name="B0", right_name="A1")
        self.assertEqual(report["metrics"]["top1_hit"], {
            "improved": 1,
            "regressed": 1,
            "unchanged": 0,
            "net": 0,
        })

    def test_missing_audit_is_unavailable_and_runtime_replay_is_agent_traffic(self) -> None:
        self.assertEqual(
            aggregate_trajectory_metrics([None], cohort_size=1)["status"],
            "unavailable",
        )
        audit = [
            {
                "opportunity_id": "opp-1",
                "tool_name": "submit_turn_decision",
                "origin": "runtime_replay",
                "allowed_tools": ["submit_turn_decision"],
                "selection_legal": True,
                "arguments_valid": True,
                "state_progressed": True,
            },
            {
                "opportunity_id": "opp-2",
                "tool_name": "submit_turn_decision",
                "origin": "availability_retry",
                "allowed_tools": ["submit_turn_decision"],
                "selection_legal": True,
                "arguments_valid": True,
                "state_progressed": False,
            },
        ]
        report = aggregate_trajectory_metrics([audit], cohort_size=1)
        self.assertEqual(report["status"], "available")
        self.assertEqual(report["selection"]["eligible"], 1)
        self.assertEqual(report["parameters"]["eligible"], 1)

    def test_trajectory_metrics_walk_call_children_and_use_audit_position_for_loops(self) -> None:
        def opportunity(
            opportunity_id: str,
            stage: str,
            tool_name: str | None,
            *,
            calls: list[dict[str, object]],
            progressed: bool = False,
            origin: str = "runtime_replay",
            error_code: str | None = None,
        ) -> dict[str, object]:
            return {
                "opportunity_id": opportunity_id,
                "action_stage_id": stage,
                "phase": "analyzing",
                "allowed_tool_names": ["submit_turn_decision"],
                "emitted_count": len(calls),
                "tool_name": tool_name,
                "selection_legal": len(calls) == 1 and tool_name == "submit_turn_decision",
                "arguments_valid": None,
                "outcome": "action_rejected" if error_code else "action_committed",
                "error_code": error_code,
                "state_progressed": progressed,
                "origin": origin,
                "calls": calls,
            }

        valid_call = {
            "call_id": "call-1",
            "tool_name": "submit_turn_decision",
            "selection_legal": True,
            "arguments_valid": True,
            "outcome": "committed",
            "error_code": None,
            "state_progressed": True,
        }
        audit = [
            opportunity(
                "multi",
                "stage-multi",
                "submit_turn_decision",
                calls=[
                    dict(valid_call),
                    {
                        "call_id": "call-2",
                        "tool_name": "finalize_assessment",
                        "selection_legal": False,
                        "arguments_valid": True,
                        "outcome": "rejected",
                        "error_code": "single_turn_call_boundary",
                        "state_progressed": False,
                    },
                ],
                progressed=True,
            ),
            opportunity(
                "unknown",
                "stage-unknown",
                "not_a_tool",
                calls=[
                    {
                        "call_id": "call-unknown",
                        "tool_name": "not_a_tool",
                        "unknown_tool": True,
                        "selection_legal": False,
                        "arguments_valid": None,
                        "outcome": "rejected",
                        "error_code": "unknown_tool",
                        "state_progressed": False,
                    }
                ],
                error_code="unknown_tool",
            ),
            # Three consecutive no-progress opportunities form one loop even
            # though the audit intentionally has no case_id/run_id field.
            opportunity("loop-1", "stage-loop", "submit_turn_decision", calls=[{**valid_call, "state_progressed": False, "outcome": "rejected"}], error_code="invalid_tool_call"),
            opportunity("loop-2", "stage-loop", "submit_turn_decision", calls=[{**valid_call, "state_progressed": False, "outcome": "rejected"}], error_code="invalid_tool_call"),
            opportunity("loop-3", "stage-loop", "submit_turn_decision", calls=[{**valid_call, "state_progressed": False, "outcome": "rejected"}], error_code="invalid_tool_call"),
            opportunity(
                "retry",
                "stage-retry",
                "submit_turn_decision",
                calls=[dict(valid_call)],
                origin="availability_retry",
                error_code="provider_http_503",
            ),
        ]

        report = aggregate_trajectory_metrics([audit], cohort_size=1)
        self.assertEqual(report["status"], "available")
        self.assertEqual(report["selection"]["eligible"], 5)
        self.assertEqual(report["parameters"], {"valid": 5, "eligible": 5, "accuracy": 1.0, "unknown_tools": 1})
        self.assertEqual(report["redundancy"], {"redundant": 1, "calls": 6, "rate": 1 / 6})
        self.assertEqual(report["loops"], {"cases": 1, "episodes": 1, "maximum_length": 3, "rate": 1.0})


if __name__ == "__main__":
    unittest.main()
