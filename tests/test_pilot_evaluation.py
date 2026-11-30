from __future__ import annotations

import json
import hashlib
from pathlib import Path
import tempfile
import unittest

from unittest import mock

from langgraph.checkpoint.memory import MemorySaver

from socionics_agent.adapters import DeterministicBaselineAdapter
from socionics_agent.baselines import run_baseline
from socionics_agent.errors import DataValidationError
from socionics_agent.graph import GraphRuntime
from socionics_agent.graph.replay import replay_graph_identity, run_replay_assessment
from socionics_agent.pilot_evaluation import (
    EvaluationIdentity,
    PairedEvaluation,
    adapt_graph_result,
    a1_arm,
    aggregate_paired_evaluations,
    b0_arm,
    failed_arm,
    evaluate_frozen_case,
    load_frozen_evaluation_cohort,
    pair_id_for,
    write_paired_evaluation_artifacts,
)
from socionics_agent.policy import SingleTurnThresholdStopPolicy
from socionics_agent.schemas import QuestionBank

from tests.helpers import complete_case


def identity() -> EvaluationIdentity:
    return EvaluationIdentity(
        dataset_version="pilot-v0-normalized-v1",
        manifest_sha256="1" * 64,
        source_inventory_digest="2" * 64,
        question_bank_digest="3" * 64,
        normalizer_version="questionnaire-normalizer.v1",
        grouping_policy_version="respondent-grouping.v1",
        freeze_policy_version="available-type-stratified.v1",
    )


class PilotEvaluationTests(unittest.TestCase):
    def test_pilot_information_observation_mode_is_explicitly_supported(self) -> None:
        policy = SingleTurnThresholdStopPolicy(shadow_observation_mode=True)
        self.assertTrue(policy.shadow_observation_mode)
        names = {item["name"] for item in policy.tool_definitions_for_state(
            type("State", (), {"phase": "analyzing"})()
        )}
        self.assertIn("record_information_observations", names)

    def test_default_single_turn_mode_keeps_one_submit_action(self) -> None:
        policy = SingleTurnThresholdStopPolicy()
        names = [item["name"] for item in policy.tool_definitions_for_state(
            type("State", (), {"phase": "analyzing"})()
        )]
        self.assertEqual(names, ["submit_turn_decision"])
    def _current_a1_result(
        self,
        respondent_id: str = "r_pilot_eval_0123456789",
        *,
        scenario: str = "steady_convergence",
    ):
        """Build the formal A1 fixture through the compiled graph boundary."""

        case = complete_case(respondent_id)
        request = {
            "operation": "tool_replay",
            "run_id": pair_id_for(respondent_id),
            "mode": "threshold-stop",
            "scenario": scenario,
            "adapter": "fake",
            "case": case.to_public_dict(include_text=True),
            "question_bank": QuestionBank.default().to_dict(),
            "max_model_turns": 128,
            "max_retries": 0,
        }
        identity = replay_graph_identity(request, run_id=pair_id_for(respondent_id))
        return GraphRuntime(run_replay_assessment, checkpointer=MemorySaver()).invoke(
            request,
            thread_id=pair_id_for(respondent_id),
            identity=identity,
        )

    def test_current_a1_trajectory_uses_real_convergence_and_quadra_gate(self) -> None:
        respondent_id = "r_pilot_eval_0123456789"
        result = self._current_a1_result(respondent_id)
        arm = a1_arm(pair_id_for(respondent_id), result, "EIE")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(arm.status, "completed")
        self.assertEqual(arm.trajectory.answered_question_count, 3)
        self.assertTrue(arm.trajectory.threshold_stop_latched)
        self.assertTrue(arm.trajectory.stopped_before_q24)
        self.assertEqual(arm.trajectory.final_gate_question_count, 3)
        self.assertEqual(arm.trajectory.quadra_status, "consistent")
        self.assertGreater(arm.telemetry.model_turns, 0)
        self.assertIsNone(arm.telemetry.total_tokens)

    def test_missing_graph_turn_snapshots_do_not_backfill_final_state(self) -> None:
        """Turn history metadata alone must not become a fabricated trace."""

        respondent_id = "r_pilot_no_turn_snapshots_0123"
        result = self._current_a1_result(respondent_id)
        pair_id = pair_id_for(respondent_id)
        adapted = adapt_graph_result(result, pair_id=pair_id)
        arm = a1_arm(pair_id, result, "EIE")

        # The current graph persists AssessmentTurnState question/answer
        # metadata, but not the per-turn ranking/status snapshots required by
        # the historical evaluator metrics.
        self.assertEqual(adapted.turns, [])
        self.assertIsNotNone(adapted.state.turn_history)
        self.assertIsNotNone(arm.score)
        self.assertIsNone(arm.score.label_survival)
        self.assertIsNone(arm.score.first_wrong_exclusion_turn)
        self.assertIsNone(arm.score.first_outside_top4_turn)
        self.assertIsNone(arm.score.first_would_stop_question_count)
        self.assertIsNone(arm.score.reference_recovery_turn)
        self.assertIsNone(arm.score.candidate_recovery_turns)
        self.assertIsNone(arm.score.final_stable_question_count)
        self.assertIsNone(arm.score.to_dict()["label_survival"])

    def test_q24_without_convergence_is_reported_as_uncertain_not_early_stop(self) -> None:
        respondent_id = "r_pilot_uncertain_012345"
        result = self._current_a1_result(respondent_id, scenario="ambiguous_no_convergence")
        arm = a1_arm(pair_id_for(respondent_id), result, "EIE")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(arm.trajectory.answered_question_count, 24)
        self.assertFalse(arm.trajectory.threshold_stop_latched)
        self.assertFalse(arm.trajectory.stopped_before_q24)
        self.assertTrue(arm.trajectory.uncertain)
        self.assertEqual(arm.trajectory.stop_reason, "insufficient_information")

    def test_formal_baseline_rejects_b1(self) -> None:
        case = complete_case()
        adapter = DeterministicBaselineAdapter()
        b1 = run_baseline(case, adapter, QuestionBank.default(), baseline_id="B1", include_protocol=True)
        with self.assertRaisesRegex(DataValidationError, "accepts B0 only"):
            b0_arm(pair_id_for(case.respondent_id), b1, "EIE")

    def test_pair_runner_passes_only_visible_case_to_each_arm(self) -> None:
        case = complete_case("r_visible_only_012345678")
        frozen = type("Frozen", (), {
            "pair_id": pair_id_for(case.respondent_id),
            "case": case,
            "reference_type": "EIE",
        })()
        seen = []

        def run_b0(received):
            seen.append(("B0", received))
            return run_baseline(
                received,
                DeterministicBaselineAdapter(),
                QuestionBank.default(),
                baseline_id="B0",
            )

        def run_a1(received):
            seen.append(("A1", received))
            return self._current_a1_result(received.respondent_id)

        paired = evaluate_frozen_case(frozen, b0_runner=run_b0, a1_runner=run_a1)
        self.assertEqual([name for name, _case in seen], ["B0", "A1"])
        self.assertTrue(all(received is case for _name, received in seen))
        self.assertEqual(paired.reference_type, "EIE")
        self.assertEqual(paired.a1.runtime_identity["policy_name"], "single_turn_threshold_stop")

    def test_frozen_loader_joins_three_projections_without_exposing_label_to_case(self) -> None:
        case = complete_case()
        respondent_id = case.respondent_id
        source_hash = "4" * 64
        group_id = "g_0123456789abcdef0123"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            visible = root / "visible.jsonl"
            labels = root / "labels.jsonl"
            manifest = root / "manifest.json"
            metadata = root / "metadata.json"
            visible.write_text(json.dumps(case.to_public_dict(), ensure_ascii=False) + "\n", encoding="utf-8")
            labels.write_text(
                json.dumps(
                    {
                        "respondent_id": respondent_id,
                        "respondent_group_id": group_id,
                        "final_type": "EIE",
                        "source_sha256": source_hash,
                        "questionnaire_version": case.questionnaire_version,
                        "quality_status": "core_24q",
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            manifest_body = {
                "dataset_version": identity().dataset_version,
                "entries": [
                    {
                        "respondent_id": respondent_id,
                        "respondent_group_id": group_id,
                        "partition": "frozen",
                        "source_sha256": source_hash,
                    }
                ],
            }
            manifest_digest = hashlib.sha256(
                json.dumps(manifest_body, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            manifest.write_text(json.dumps({**manifest_body, "manifest_sha256": manifest_digest}), encoding="utf-8")
            metadata_value = identity().to_dict()
            metadata_value["manifest_sha256"] = manifest_digest
            metadata.write_text(json.dumps(metadata_value), encoding="utf-8")

            cohort = load_frozen_evaluation_cohort(visible, labels, manifest, metadata)
            self.assertEqual(len(cohort.cases), 1)
            self.assertEqual(cohort.cases[0].reference_type, "EIE")
            self.assertNotIn("EIE", json.dumps(cohort.cases[0].case.to_public_dict()))

            labels.write_text(labels.read_text().replace(source_hash, "5" * 64), encoding="utf-8")
            with self.assertRaisesRegex(DataValidationError, "identity disagree"):
                load_frozen_evaluation_cohort(visible, labels, manifest, metadata)

    def test_private_and_safe_reports_have_explicit_denominators_and_failures(self) -> None:
        respondent_id = "r_pilot_eval_0123456789"
        pair_id = pair_id_for(respondent_id)
        case = complete_case(respondent_id)
        baseline = run_baseline(case, DeterministicBaselineAdapter(), QuestionBank.default(), baseline_id="B0")
        first = PairedEvaluation(
            pair_id=pair_id,
            respondent_id=respondent_id,
            reference_type="EIE",
            b0=b0_arm(pair_id, baseline, "EIE"),
            a1=a1_arm(pair_id, self._current_a1_result(respondent_id), "EIE"),
        )
        second_id = pair_id_for("r_pilot_failed_01234567")
        second = PairedEvaluation(
            pair_id=second_id,
            respondent_id="r_pilot_failed_01234567",
            reference_type="IEE",
            b0=failed_arm("B0", model_version="fixture", failure_code="provider_http_500"),
            a1=failed_arm("A1", model_version="fixture", failure_code="decision_repair_exhausted"),
        )

        private = aggregate_paired_evaluations([first, second], identity=identity(), include_reference=True)
        self.assertEqual(private["cohort_size"], 2)
        self.assertEqual(private["paired_completed"], 1)
        self.assertEqual(private["accuracy"]["B0"]["top1"]["denominator"], 1)
        self.assertEqual(private["failures"]["B0"]["provider"], 1)
        self.assertEqual(private["failures"]["A1"]["repair_exhaustion"], 1)
        self.assertEqual(private["a1_mechanism"]["questions"]["observed"], 1)

        safe = aggregate_paired_evaluations([first, second], identity=identity(), include_reference=False)
        encoded = json.dumps(safe, ensure_ascii=False)
        self.assertNotIn("reference_type", encoded)
        self.assertNotIn('"score"', encoded)
        self.assertNotIn('"accuracy"', encoded)
        self.assertNotIn('"outcomes"', encoded)
        self.assertNotIn('"failure_aware"', encoded)
        self.assertNotIn('"coverage"', encoded)
        self.assertNotIn('"paired_comparison"', encoded)
        self.assertNotIn('"result_metrics"', encoded)
        self.assertNotIn('"final_answer"', encoded)
        self.assertNotIn("private synthetic answer", encoded)

    def test_artifact_set_is_safe_deterministic_and_rolls_back_together(self) -> None:
        respondent_id = "r_pilot_artifact_0123456"
        pair_id = pair_id_for(respondent_id)
        case = complete_case(respondent_id)
        baseline = run_baseline(case, DeterministicBaselineAdapter(), QuestionBank.default(), baseline_id="B0")
        paired = PairedEvaluation(
            pair_id=pair_id,
            respondent_id=respondent_id,
            reference_type="EIE",
            b0=b0_arm(pair_id, baseline, "EIE"),
            a1=a1_arm(pair_id, self._current_a1_result(respondent_id), "EIE"),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = (root / "private.json", root / "safe.json", root / "safe.md")
            write_paired_evaluation_artifacts(
                [paired],
                identity=identity(),
                private_json_path=paths[0],
                safe_json_path=paths[1],
                safe_markdown_path=paths[2],
            )
            first = tuple(path.read_bytes() for path in paths)
            self.assertIn('"reference_type": "EIE"', first[0].decode())
            self.assertNotIn("reference_type", first[1].decode())
            self.assertNotIn('"outcomes"', first[1].decode())
            self.assertNotIn('"failure_aware"', first[1].decode())
            self.assertNotIn('"coverage"', first[1].decode())
            self.assertNotIn('"final_answer"', first[1].decode())
            self.assertNotIn("EIE", first[2].decode())
            self.assertNotIn("private synthetic answer", b"".join(first).decode())
            write_paired_evaluation_artifacts(
                [paired],
                identity=identity(),
                private_json_path=paths[0],
                safe_json_path=paths[1],
                safe_markdown_path=paths[2],
            )
            self.assertEqual(first, tuple(path.read_bytes() for path in paths))

            real_replace = __import__("os").replace
            calls = 0

            def fail_once(source, destination):
                nonlocal calls
                calls += 1
                if calls == 4:
                    raise OSError("injected promotion failure")
                return real_replace(source, destination)

            with mock.patch("socionics_agent.pilot_evaluation.os.replace", side_effect=fail_once):
                with self.assertRaisesRegex(OSError, "injected promotion failure"):
                    write_paired_evaluation_artifacts(
                        [paired],
                        identity=identity(),
                        private_json_path=paths[0],
                        safe_json_path=paths[1],
                        safe_markdown_path=paths[2],
                    )
            self.assertEqual(first, tuple(path.read_bytes() for path in paths))


if __name__ == "__main__":
    unittest.main()
