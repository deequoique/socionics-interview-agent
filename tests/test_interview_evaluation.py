from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from socionics_agent.errors import DataValidationError
from socionics_agent.interview_evaluation import (
    agent_visible_projection,
    evaluate_expression_naturalness,
    evaluate_fact_accuracy,
    evaluate_inference_stability,
    evaluate_records,
    load_evaluation_records,
    synthetic_fixture,
    write_evaluation_report,
)


ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "tests/fixtures/fact_interview.synthetic.json"


def _fact(fact_id: str, fields: dict[str, object], **extra: object) -> dict[str, object]:
    return {"fact_id": fact_id, "fields": fields, **extra}


def _stable_record(
    case_id: str,
    variant: str,
    ranking: list[str],
    *,
    fact_revision: int = 1,
    rules_version: str = "rules.v1",
    rules_digest: str = "digest-v1",
) -> dict[str, object]:
    return {
        "case_id": case_id,
        "inference": {
            "confirmed_fact_versions": {"fact-1": fact_revision},
            "rules": {"version": rules_version, "digest": rules_digest},
            "ranking": ranking,
            "variant": {"expression": variant, "emotion": "calm"},
        },
    }


class InterviewEvaluationTests(unittest.TestCase):
    def test_fact_accuracy_is_field_granular_and_tracks_provenance_and_gate_violations(self) -> None:
        record = {
            "case_id": "fact-case",
            "agent_input": {"turns": [{"turn_id": "turn-1", "text": "visible only"}]},
            "available_source_turn_ids": ["turn-1"],
            "gold_facts": [
                _fact(
                    "fact-1",
                    {
                        "situation": "Situation",
                        "actual_action": "Action",
                        "decision_factors": ["factor"],
                        "outcome": "Outcome",
                    },
                    source_turn_ids=["turn-1"],
                )
            ],
            "predicted_facts": [
                _fact(
                    "fact-1",
                    {
                        "situation": "Situation",
                        "actual_action": "Wrong action",
                        "decision_factors": ["factor"],
                    },
                    source_turn_ids=["turn-1"],
                    verification_status="user_confirmed",
                ),
                _fact(
                    "fact-extra",
                    {"situation": "Unsupported extra fact"},
                    source_turn_ids=["turn-999"],
                    verification_status="candidate",
                ),
            ],
            "inference": {"confirmed_fact_ids": ["fact-1", "fact-extra"]},
        }

        report = evaluate_fact_accuracy([record])

        self.assertEqual(report["field_granularity"]["unit"], "fact_field")
        self.assertEqual(report["precision"], {
            "numerator": 2,
            "denominator": 4,
            "rate": 0.5,
            "unit": "fact_field_prediction",
        })
        self.assertEqual(report["recall"]["numerator"], 2)
        self.assertEqual(report["recall"]["denominator"], 4)
        self.assertEqual(report["false_confirmations"]["numerator"], 2)
        self.assertEqual(report["omissions"]["numerator"], 2)
        self.assertEqual(report["missing_facts"], {"count": 0, "denominator": 1, "fact_ids": []})
        self.assertEqual(report["extra_predicted_facts"]["count"], 1)
        self.assertEqual(report["source_citation_validity"]["numerator"], 1)
        self.assertEqual(report["source_citation_validity"]["denominator"], 2)
        self.assertEqual(report["unconfirmed_facts_in_inference"]["numerator"], 1)
        self.assertEqual(report["unconfirmed_facts_in_inference"]["denominator"], 2)

    def test_zero_denominators_and_missing_values_remain_explicit(self) -> None:
        empty = evaluate_records({"records": [{"case_id": "empty"}]})
        self.assertEqual(empty["fact_accuracy"]["status"], "unavailable")
        self.assertIsNone(empty["fact_accuracy"]["precision"]["rate"])
        self.assertEqual(empty["fact_accuracy"]["precision"]["denominator"], 0)
        self.assertIsNone(empty["inference_stability"]["ranking_consistency"]["rate"])
        self.assertEqual(empty["expression_naturalness"]["naturalness"]["status"], "unavailable")
        self.assertIsNone(empty["expression_naturalness"]["naturalness"]["score"])
        self.assertEqual(empty["expression_naturalness"]["naturalness"]["eligible_count"], 0)

        partial = evaluate_fact_accuracy(
            [{
                "case_id": "partial",
                "gold_facts": [_fact("fact-1", {"situation": "only field"})],
                "predicted_facts": [_fact("fact-1", {"situation": "only field"})],
            }]
        )
        self.assertEqual(partial["gold_field_count"], 1)
        self.assertEqual(partial["predicted_field_count"], 1)
        self.assertEqual(partial["precision"]["rate"], 1.0)
        self.assertEqual(partial["recall"]["rate"], 1.0)

    def test_invalid_record_types_fail_closed(self) -> None:
        invalid_inputs = (
            {"records": "not-a-list"},
            [{"case_id": "bad", "gold_facts": "not-a-list"}],
            [{"case_id": "bad", "gold_facts": [_fact("f", {"situation": []})]}],
            [{"case_id": "bad", "inference": {"ranking": "not-a-list"}}],
            [{"case_id": "bad", "agent_input": {"gold_facts": []}}],
        )
        for value in invalid_inputs:
            with self.subTest(value=value):
                with self.assertRaises(DataValidationError):
                    evaluate_records(value)

    def test_labels_are_not_in_agent_visible_projection(self) -> None:
        record = synthetic_fixture()["records"][0]
        visible = agent_visible_projection(record)
        self.assertIn("turns", visible)
        self.assertNotIn("gold_facts", visible)
        self.assertNotIn("predicted_facts", visible)
        self.assertNotIn("claims", visible)

    def test_stability_groups_only_same_facts_and_rules_and_compares_variants(self) -> None:
        records = [
            _stable_record("same-case", "neutral", ["EII", "LII"]),
            _stable_record("same-case", "gentle", ["EII", "LII"]),
            _stable_record("same-case", "direct", ["LII", "EII"]),
            _stable_record("same-case", "other-rules", ["EII", "LII"], rules_digest="digest-v2"),
            _stable_record("same-case", "other-fact", ["EII", "LII"], fact_revision=2),
        ]

        report = evaluate_inference_stability(records)

        self.assertEqual(report["ranking_consistency"]["numerator"], 1)
        self.assertEqual(report["ranking_consistency"]["denominator"], 3)
        self.assertEqual(report["eligible_pair_count"], 3)
        self.assertEqual(len(report["groups"]), 1)
        self.assertTrue(report["excluded"]["different_facts_or_rules_are_not_compared"])
        self.assertGreaterEqual(report["excluded"]["singleton_or_same_variant_groups"], 2)

    def test_correction_checks_recomputation_old_version_and_explicit_expected_change(self) -> None:
        record = {
            "case_id": "correction-case",
            "inference": {
                "rules": {"version": "rules.v1", "digest": "digest-v1"},
                "correction": {
                    "fact_id": "fact-1",
                    "from_revision": 1,
                    "to_revision": 2,
                    "expected_change": "ranking_unchanged",
                },
                "snapshots": [
                    {
                        "snapshot_id": "snapshot-before",
                        "confirmed_fact_versions": {"fact-1": 1},
                        "ranking": ["EII", "LII"],
                        "evidence_snapshot_version": "evidence-1",
                    },
                    {
                        "snapshot_id": "snapshot-after",
                        "confirmed_fact_versions": {"fact-1": 2},
                        "ranking": ["EII", "LII"],
                        "evidence_snapshot_version": "evidence-2",
                        "recomputed_from_snapshot_id": "snapshot-before",
                    },
                ],
            },
        }
        report = evaluate_inference_stability([record])
        correction = report["correction"]
        self.assertEqual(correction["recomputed_after_correction"]["numerator"], 1)
        self.assertEqual(correction["old_version_not_reused"]["numerator"], 1)
        self.assertEqual(correction["evidence_snapshot_changed"]["numerator"], 1)
        self.assertEqual(correction["ranking_changed"]["numerator"], 0)
        self.assertEqual(correction["expected_change_met"]["numerator"], 1)
        self.assertEqual(correction["correction_contract_satisfied"]["numerator"], 1)

        unmarked = deepcopy(record)
        del unmarked["inference"]["correction"]["expected_change"]
        unmarked_report = evaluate_inference_stability([unmarked])["correction"]
        self.assertEqual(unmarked_report["unmarked_expected_change_count"], 1)
        self.assertEqual(unmarked_report["expected_change_met"]["denominator"], 0)
        self.assertIsNone(unmarked_report["expected_change_met"]["rate"])
        self.assertEqual(unmarked_report["correction_contract_satisfied"]["denominator"], 0)

    def test_naturalness_accepts_only_sourced_ratings_and_reports_contracts_separately(self) -> None:
        records = [{
            "case_id": "expression-case",
            "expression": {
                "ratings": [
                    {"score": 4, "rater_type": "human", "source": "annotator-1"},
                    {
                        "score": 5,
                        "rater_type": "independent_judge",
                        "source": "judge-v1",
                        "independence_declared": True,
                    },
                    {"score": 5, "rater_type": "human"},
                    {
                        "score": 5,
                        "rater_type": "independent_judge",
                        "source": "undeclared-judge",
                        "independence_declared": False,
                    },
                ],
                "contracts": {
                    "intent_preserved": True,
                    "personality_labels": [],
                    "pressure_before": 4,
                    "pressure_after": 2,
                },
            }
        }]

        report = evaluate_expression_naturalness(records)

        naturalness = report["naturalness"]
        self.assertEqual(naturalness["status"], "available")
        self.assertEqual(naturalness["eligible_count"], 2)
        self.assertEqual(naturalness["score"], 4.5)
        self.assertEqual(naturalness["excluded_unqualified_or_missing_ratings"], 2)
        self.assertEqual(report["contracts"]["intent_preserved"]["rate"], 1.0)
        self.assertEqual(report["contracts"]["personality_labels_disabled"]["rate"], 1.0)
        self.assertEqual(report["contracts"]["pressure_reduced"]["rate"], 1.0)
        self.assertTrue(naturalness["not_inferred_from_test_pass_rate"])

    def test_fixture_file_and_cli_are_synthetic_and_network_free(self) -> None:
        payload = load_evaluation_records(FIXTURE)
        report = evaluate_records(payload)
        self.assertEqual(report["provenance"]["synthetic"], True)
        self.assertEqual(report["provenance"]["claims"]["real_model_fact_accuracy"], "not_measured")
        self.assertEqual(report["provenance"]["claims"]["full_24q_confirmation_data"], "not_claimed")
        self.assertEqual(report["inference_stability"]["ranking_consistency"]["rate"], 1.0)

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evaluation.json"
            completed = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/evaluate_fact_interview.py"),
                    "--input",
                    str(FIXTURE),
                    "--output",
                    str(output),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            cli_report = json.loads(completed.stdout)
            self.assertEqual(cli_report["dimensions"], [
                "fact_accuracy",
                "inference_stability",
                "expression_naturalness",
            ])
            self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["schema_version"], "fact-interview-evaluation.v1")
            self.assertIn("report_path:", completed.stderr)

    def test_report_writer_is_deterministic_and_leaves_no_staging_file(self) -> None:
        report = evaluate_records(synthetic_fixture())
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            write_evaluation_report(output, report)
            first = output.read_bytes()
            write_evaluation_report(output, report)
            self.assertEqual(output.read_bytes(), first)
            self.assertEqual(list(Path(directory).glob(".report.json.staging-*")), [])


if __name__ == "__main__":
    unittest.main()
