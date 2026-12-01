from __future__ import annotations

import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from langgraph.checkpoint.memory import MemorySaver

from socionics_agent.errors import DataValidationError
from socionics_agent.graph import GraphRuntime
from socionics_agent.graph.replay import replay_graph_identity, run_replay_assessment
from socionics_agent.pilot_evaluation import (
    EXPECTED_QUESTION_BANK_DIGEST,
    PairedEvaluation,
    a1_arm,
    adapt_graph_result,
    failed_arm,
    load_evaluation_cohort,
    pair_id_for,
    question_bank_digest,
    validate_question_bank_digest,
)
from socionics_agent.schemas import QuestionBank

from tests.helpers import PRIVATE_COHORT_PRESENT, complete_case


ROOT = Path(__file__).parents[1]


requires_private_cohort = unittest.skipUnless(
    PRIVATE_COHORT_PRESENT, "private corpus file not present"
)


def _request(case, run_id: str):
    return {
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


class EvaluationContractTests(unittest.TestCase):
    def _runner_and_cohort(self):
        runner = runpy.run_path(
            str(ROOT / "scripts/run_frozen_pilot.py"),
            run_name="evaluation_runner_contract",
        )
        kwargs = {
            "visible_path": ROOT / "data/normalized/agent-visible.core_24q.all.jsonl",
            "labels_path": ROOT / "data/normalized/evaluator-labels.core_24q.all.jsonl",
            "manifest_path": ROOT / "data/normalized/freeze-manifest.core_24q.iee-smoke-excluded.json",
            "metadata_path": ROOT / "data/normalized/freeze-metadata.core_24q.iee-smoke-excluded.json",
        }
        cohort = load_evaluation_cohort(**kwargs, split="all")
        _bank, digest, raw = runner["_question_bank"](ROOT / "data/question-banks/core_24q.v1.json")
        return runner, cohort, digest, raw

    @requires_private_cohort
    def test_runner_preflight_runs_all_gates_and_can_start_when_probes_pass(self) -> None:
        runner, cohort, digest, raw = self._runner_and_cohort()
        graph_probe = {"passed": True, "provenance_ok": True, "scenarios_ok": True}
        generic_probe = {"passed": True}
        probe_names = (
            "_preflight_graph_scenarios",
            "_preflight_identity_probe",
            "_preflight_metric_goldens",
            "_preflight_audit_probe",
            "_preflight_sqlite_probe",
            "_preflight_pair_probe",
            "_preflight_terminal_slots",
            "_preflight_schema_probe",
        )
        replacements = {name: (lambda *args, **kwargs: generic_probe) for name in probe_names}
        replacements["_preflight_graph_scenarios"] = lambda *args, **kwargs: graph_probe
        with patch.dict(runner["_preflight_report"].__globals__, replacements):
            report = runner["_preflight_report"](
                cohort,
                bank_digest=digest,
                bank_payload=raw,
                retry_max_attempts=3,
                deadline_seconds=60,
            )
            self.assertEqual(report["status"], "PASS")
            self.assertTrue(report["can_start_provider"])
            self.assertTrue(report["machine_readable"])
            self.assertEqual(
                {item["name"] for item in report["gates"]},
                set(runner["_REQUIRED_PREFLIGHT_GATES"]),
            )
            self.assertIn(
                "frozen_provider_schema_contract",
                runner["_REQUIRED_PREFLIGHT_GATES"],
            )
            self.assertNotIn(
                "provider_schema_handshake",
                runner["_REQUIRED_PREFLIGHT_GATES"],
            )
            self.assertTrue(all(item["status"] == "PASS" for item in report["gates"]))
            self.assertTrue(all(item["implemented"] for item in report["gates"]))
            self.assertEqual(
                runner["_preflight"](
                    cohort,
                    bank_digest=digest,
                    bank_payload=raw,
                    retry_max_attempts=3,
                    deadline_seconds=60,
                )["status"],
                "PASS",
            )

    @requires_private_cohort
    def test_runner_preflight_probe_exception_is_structured_fail_closed(self) -> None:
        runner, cohort, digest, raw = self._runner_and_cohort()
        graph_probe = {"passed": True, "provenance_ok": True, "scenarios_ok": True}
        generic_probe = {"passed": True}
        probe_names = (
            "_preflight_graph_scenarios",
            "_preflight_identity_probe",
            "_preflight_metric_goldens",
            "_preflight_audit_probe",
            "_preflight_sqlite_probe",
            "_preflight_pair_probe",
            "_preflight_terminal_slots",
            "_preflight_schema_probe",
        )
        replacements = {name: (lambda *args, **kwargs: generic_probe) for name in probe_names}
        replacements["_preflight_graph_scenarios"] = lambda *args, **kwargs: graph_probe

        def explode(*args, **kwargs):
            raise RuntimeError("synthetic preflight failure")

        replacements["_preflight_metric_goldens"] = explode
        with patch.dict(runner["_preflight_report"].__globals__, replacements):
            report = runner["_preflight_report"](
                cohort,
                bank_digest=digest,
                bank_payload=raw,
                retry_max_attempts=3,
                deadline_seconds=60,
            )
            with self.assertRaises(SystemExit) as raised:
                runner["_preflight"](
                    cohort,
                    bank_digest=digest,
                    bank_payload=raw,
                    retry_max_attempts=3,
                    deadline_seconds=60,
                )
        metric_gate = next(item for item in report["gates"] if item["name"] == "metric_goldens")
        self.assertEqual(report["status"], "FAIL")
        self.assertFalse(report["can_start_provider"])
        self.assertEqual(metric_gate["status"], "FAIL")
        self.assertTrue(metric_gate["implemented"])
        self.assertEqual(metric_gate["detail"]["error_type"], "RuntimeError")
        payload = json.loads(str(raised.exception))
        self.assertEqual(payload["event"], "preflight_failed")
        self.assertEqual(payload["status"], "FAIL")

    @requires_private_cohort
    def test_runner_cli_preflight_smoke_loads_selected_cohort_once(self) -> None:
        """Exercise the actual runner process before any provider is built."""

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkpoint_dir = root / "checkpoints"
            output_prefix = root / "evaluation"
            command = [
                sys.executable,
                str(ROOT / "scripts/run_frozen_pilot.py"),
                "--adapter",
                "fake",
                "--split",
                "frozen",
                "--checkpoint-dir",
                str(checkpoint_dir),
                "--output-prefix",
                str(output_prefix),
                "--preflight-only",
                "--request-delay",
                "0",
                "--case-delay",
                "0",
                "--retry-delay",
                "0",
                "--max-availability-attempts",
                "1",
                "--deadline-seconds",
                "120",
            ]
            completed = subprocess.run(
                command,
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )

        self.assertEqual(
            completed.returncode,
            0,
            msg=f"runner CLI failed\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}",
        )
        events = [
            json.loads(line)
            for line in completed.stdout.splitlines()
            if line.strip()
        ]
        self.assertEqual(events[0]["event"], "preflight_passed")
        self.assertEqual(events[0]["status"], "PASS")
        self.assertEqual(events[0]["split"], "frozen")
        self.assertEqual(events[0]["cases"], 20)
        self.assertEqual(events[-1], {
            "cases": 20,
            "event": "preflight_only",
            "split": "frozen",
            "status": "PASS",
        })

    @requires_private_cohort
    def test_repository_cohort_has_all_partitions_and_one_smoke_exclusion(self) -> None:
        kwargs = {
            "visible_path": ROOT / "data/normalized/agent-visible.core_24q.all.jsonl",
            "labels_path": ROOT / "data/normalized/evaluator-labels.core_24q.all.jsonl",
            "manifest_path": ROOT / "data/normalized/freeze-manifest.core_24q.iee-smoke-excluded.json",
            "metadata_path": ROOT / "data/normalized/freeze-metadata.core_24q.iee-smoke-excluded.json",
        }
        all_cases = load_evaluation_cohort(**kwargs, split="all")
        development = load_evaluation_cohort(**kwargs, split="development")
        frozen = load_evaluation_cohort(**kwargs, split="frozen")
        self.assertEqual(len(all_cases.cases), 76)
        self.assertEqual(len(development.cases), 56)
        self.assertEqual(len(frozen.cases), 20)
        self.assertEqual(len(all_cases.excluded_respondent_ids), 1)
        self.assertEqual(
            [item.partition for item in all_cases.cases],
            ["development"] * 56 + ["frozen"] * 20,
        )
        self.assertEqual(
            {item.pair_id for item in development.cases} | {item.pair_id for item in frozen.cases},
            {item.pair_id for item in all_cases.cases},
        )

    def test_question_bank_digest_is_checked_before_graph_execution(self) -> None:
        raw = json.loads((ROOT / "data/question-banks/core_24q.v1.json").read_text(encoding="utf-8"))
        bank = QuestionBank.from_dict(raw)
        self.assertEqual(question_bank_digest(raw), EXPECTED_QUESTION_BANK_DIGEST)
        self.assertEqual(validate_question_bank_digest(raw), EXPECTED_QUESTION_BANK_DIGEST)
        with self.assertRaises(DataValidationError):
            validate_question_bank_digest({"version": bank.version, "questions": raw["questions"][:-1]})

    def test_compiled_result_is_required_and_adapter_rejects_legacy_object(self) -> None:
        case = complete_case("evaluation_contract_adapter")
        run_id = pair_id_for(case.respondent_id)
        request = _request(case, run_id)
        identity = replay_graph_identity(request, run_id=run_id)
        raw = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver()).invoke(
            request,
            thread_id=run_id,
            identity=identity,
        )
        adapted = adapt_graph_result(raw, pair_id=run_id, expected_identity=identity)
        self.assertEqual(adapted.status, "completed")
        self.assertEqual(adapted.provenance["engine"], "compiled_langgraph:socionics_a1")
        arm = a1_arm(run_id, raw, "EIE", expected_identity=identity)
        self.assertEqual(arm.status, "completed")
        with self.assertRaises(DataValidationError):
            a1_arm(run_id, adapted.run_result, "EIE")

    def test_compiled_pair_identity_requires_run_and_thread_to_match(self) -> None:
        case = complete_case("evaluation_contract_both_graph_axes")
        run_id = pair_id_for(case.respondent_id)
        request = _request(case, run_id)
        identity = replay_graph_identity(request, run_id=run_id)
        raw = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver()).invoke(
            request,
            thread_id=run_id,
            identity=identity,
        )
        for field in ("run_id", "thread_id"):
            tampered = dict(raw)
            tampered[field] = f"{run_id}-other"
            provenance = dict(raw["graph_provenance"])
            provenance[field] = tampered[field]
            tampered["graph_provenance"] = provenance
            with self.assertRaisesRegex(DataValidationError, "does not match evaluation pair"):
                adapt_graph_result(tampered, pair_id=run_id, expected_identity=identity)

    @requires_private_cohort
    def test_terminal_pair_resume_binds_slot_metadata_and_filename(self) -> None:
        runner, cohort, _digest, _raw = self._runner_and_cohort()
        frozen = cohort.cases[0]
        identity = cohort.identity
        pair = PairedEvaluation(
            pair_id=frozen.pair_id,
            respondent_id=frozen.case.respondent_id,
            reference_type=frozen.reference_type,
            b0=failed_arm("B0", model_version="fixture", failure_code="provider_http_503"),
            a1=failed_arm("A1", model_version="fixture", failure_code="checkpoint_error"),
            partition=frozen.partition,
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / f"{frozen.pair_id}.json"
            runner["_save_pair_transition"](
                path,
                identity=identity,
                frozen=frozen,
                b0=pair.b0,
                a1=pair.a1,
                attempts={"B0": [], "A1": []},
                pair=pair,
            )
            loaded = runner["_load_terminal_pair"](
                path,
                identity=identity,
                expected_pair_id=frozen.pair_id,
                expected_respondent_id=frozen.case.respondent_id,
                expected_reference_type=frozen.reference_type,
                expected_partition=frozen.partition,
            )
            self.assertEqual(loaded, pair)

            original = json.loads(path.read_text(encoding="utf-8"))
            for field, bad_value in {
                "pair_id": "pair_wrong_slot",
                "respondent_id": "respondent_wrong_slot",
                "reference_type": "IEE" if frozen.reference_type != "IEE" else "EIE",
                "partition": "development" if frozen.partition != "development" else "frozen",
            }.items():
                tampered = dict(original)
                tampered[field] = bad_value
                path.write_text(json.dumps(tampered), encoding="utf-8")
                with self.assertRaises(SystemExit):
                    runner["_load_terminal_pair"](
                        path,
                        identity=identity,
                        expected_pair_id=frozen.pair_id,
                        expected_respondent_id=frozen.case.respondent_id,
                        expected_reference_type=frozen.reference_type,
                        expected_partition=frozen.partition,
                    )
                path.write_text(json.dumps(original), encoding="utf-8")

            wrong_name = root / "wrong-slot.json"
            wrong_name.write_text(json.dumps(original), encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "filename mismatch"):
                runner["_load_terminal_pair"](
                    wrong_name,
                    identity=identity,
                    expected_pair_id=frozen.pair_id,
                    expected_respondent_id=frozen.case.respondent_id,
                    expected_reference_type=frozen.reference_type,
                    expected_partition=frozen.partition,
                )

    @requires_private_cohort
    def test_availability_retry_reads_compiled_outer_error_code(self) -> None:
        runner, _cohort, _digest, _raw = self._runner_and_cohort()
        read_code = runner["_compiled_graph_error_code"]
        retryable = runner["_retryable_provider_code"]
        self.assertEqual(
            read_code(
                {
                    "status": "failed",
                    "error_code": "provider_http_503",
                    "result": {"failure_code": "decision_repair_exhausted"},
                }
            ),
            "provider_http_503",
        )
        semantic = read_code(
            {
                "status": "failed",
                "error_code": "decision_repair_exhausted",
                "result": {"failure_code": "provider_http_503"},
            }
        )
        self.assertEqual(semantic, "decision_repair_exhausted")
        self.assertTrue(retryable(read_code({"status": "failed", "error_code": "provider_http_503"})))
        self.assertFalse(retryable(semantic))

    def test_graph_result_and_audit_are_safe(self) -> None:
        case = complete_case("evaluation_contract_privacy")
        run_id = pair_id_for(case.respondent_id)
        request = _request(case, run_id)
        identity = replay_graph_identity(request, run_id=run_id)
        raw = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver()).invoke(
            request,
            thread_id=run_id,
            identity=identity,
        )
        encoded = json.dumps(raw, ensure_ascii=False)
        for answer in case.answers:
            self.assertNotIn(answer.text, encoded)
        self.assertTrue(raw.get("evaluation_audit"))
        self.assertFalse(any("arguments" in entry for entry in raw["evaluation_audit"]))


if __name__ == "__main__":
    unittest.main()
