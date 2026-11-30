from __future__ import annotations

from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from socionics_agent.cli import main as cli_main
from socionics_agent.constants import SINGLE_TURN_TOOL_PROTOCOL_VERSION
from socionics_agent.loop import DeterministicSingleTurnToolCallingAdapter, ToolLoop
from socionics_agent.policy import (
    SingleTurnScoredFullReplayPolicy,
    SingleTurnThresholdStopPolicy,
)
from socionics_agent.schemas import QuestionBank
from socionics_agent.scoring import EvidenceScoringConfig
from socionics_agent.state_store import InMemoryCheckpointStore
from socionics_agent.trace import (
    build_single_turn_trace,
    render_scoring_markdown,
    render_single_turn_markdown,
    write_run_artifacts,
)

from tests.helpers import complete_case


def _run(policy, *, scenario: str = "steady_convergence"):
    return ToolLoop(
        QuestionBank.default(),
        DeterministicSingleTurnToolCallingAdapter(scenario=scenario),
        checkpoint_store=InMemoryCheckpointStore(),
        initial_batch_size=1,
        max_batch_size=1,
        max_retries=0,
        policy=policy,
    ).run(complete_case("r_single_turn_trace_0123456789"), run_id="run_single_turn_trace")


def _policy(policy_type):
    return policy_type(
        scoring_config=EvidenceScoringConfig(
            min_leader_score=3,
            min_margin=2,
            min_stable_batches=2,
        )
    )


class SingleTurnTraceTests(unittest.TestCase):
    def test_full_replay_trace_is_turn_based_and_ids_correspond(self) -> None:
        result = _run(_policy(SingleTurnScoredFullReplayPolicy))
        trace = build_single_turn_trace(result)
        self.assertEqual(result.status, "completed")
        self.assertEqual(trace["protocol_version"], SINGLE_TURN_TOOL_PROTOCOL_VERSION)
        self.assertEqual(trace["answered_turn_count"], 24)
        self.assertEqual(len(trace["turns"]), 24)
        self.assertEqual(trace["provider_performance"]["model_turn_count"], 26)
        self.assertEqual(trace["provider_performance"]["http_attempt_count"], 26)
        self.assertEqual(trace["provider_performance"]["retry_count"], 0)
        self.assertEqual(trace["provider_performance"]["business_turn_count"], 24)
        self.assertEqual(
            [item["http_attempt_index"] for item in trace["provider_performance"]["http_attempts"]],
            list(range(1, 27)),
        )
        self.assertTrue(
            all(item["retry_attempt_index"] == 0 for item in trace["provider_performance"]["http_attempts"])
        )

        markdown = render_single_turn_markdown(result)
        self.assertEqual(markdown, render_scoring_markdown(result))
        self.assertIn("## 第 1 回合", markdown)
        self.assertNotIn("## 第 1 批", markdown)
        self.assertNotIn("private synthetic answer", markdown)
        self.assertNotIn("reference_label", markdown)
        for turn in trace["turns"]:
            self.assertIn(turn["turn_id"], markdown)
            self.assertIn(turn["question_id"], markdown)
            if turn["answer_id"]:
                self.assertIn(turn["answer_id"], markdown)
            for evidence in turn["observations"]:
                self.assertIn(evidence["evidence_id"], markdown)
            for application in turn["score_applications"]:
                self.assertIn(application["application_id"], markdown)
            if turn["convergence"] is not None:
                self.assertIn(turn["convergence"]["convergence_id"], markdown)

    def test_threshold_trace_records_actual_stop_not_earlier_proposal(self) -> None:
        result = _run(_policy(SingleTurnThresholdStopPolicy))
        trace = build_single_turn_trace(result)
        self.assertEqual(result.status, "completed")
        self.assertEqual(trace["answered_turn_count"], 3)
        self.assertTrue(trace["threshold_stop_latched"])
        self.assertEqual(trace["turns"][0]["next_action"], {"action": "ask_question", "question_id": "q02"})
        self.assertEqual(trace["turns"][1]["next_action"], {"action": "ask_question", "question_id": "q03"})
        self.assertEqual(trace["turns"][2]["next_action"]["action"], "finalize_assessment")
        self.assertEqual(trace["turns"][2]["next_action"]["stop_reason"], "score_threshold_reached")
        self.assertEqual(trace["provider_performance"]["business_turn_count"], 3)
        self.assertIn(
            "stable_turns_below_threshold",
            trace["turns"][0]["convergence"]["blockers"],
        )
        self.assertNotIn(
            "stable_batches_below_threshold",
            trace["turns"][0]["convergence"]["blockers"],
        )

    def test_single_turn_artifact_defaults_to_private_and_is_deterministic(self) -> None:
        result = _run(_policy(SingleTurnThresholdStopPolicy))
        with tempfile.TemporaryDirectory() as directory:
            json_path, markdown_path = write_run_artifacts(result, Path(directory) / "run.json")
            payload = json.loads(json_path.read_text(encoding="utf-8"))
            encoded = json_path.read_text(encoding="utf-8")
            self.assertIn("single_turn_trace", payload)
            self.assertNotIn("private synthetic answer", encoded)
            self.assertNotIn("source_quote", encoded)
            self.assertNotIn("reference_label", encoded)
            self.assertNotIn("final_type", encoded)
            self.assertEqual(
                markdown_path.read_text(encoding="utf-8"),
                render_single_turn_markdown(result),
            )
            self.assertEqual(render_single_turn_markdown(result), render_single_turn_markdown(result))

    def test_single_turn_cli_selects_both_modes_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            threshold_json = Path(directory) / "threshold.json"
            threshold_md = Path(directory) / "threshold.md"
            output = StringIO()
            with redirect_stdout(output):
                exit_code = cli_main(
                    [
                        "single-turn-check",
                        "--mode",
                        "threshold-stop",
                        "--scenario",
                        "steady_convergence",
                        "--output",
                        str(threshold_json),
                        "--summary-output",
                        str(threshold_md),
                    ]
                )
            self.assertEqual(exit_code, 0)
            text = output.getvalue()
            self.assertIn("运行模式：阈值停止（threshold-stop）", text)
            self.assertIn("已回答回合：3/24", text)
            self.assertIn("模型回合：5", text)
            self.assertIn("HTTP 尝试：5（重试 0 次）", text)
            self.assertTrue(threshold_json.exists())
            self.assertTrue(threshold_md.exists())
            payload = json.loads(threshold_json.read_text(encoding="utf-8"))
            self.assertEqual(payload["state"]["protocol_version"], SINGLE_TURN_TOOL_PROTOCOL_VERSION)
            self.assertEqual(payload["single_turn_trace"]["turn_count"], 3)

            full_json = Path(directory) / "full.json"
            with redirect_stdout(StringIO()):
                exit_code = cli_main(
                    [
                        "single-turn-check",
                        "--mode",
                        "full-replay",
                        "--scenario",
                        "ambiguous_no_convergence",
                        "--output",
                        str(full_json),
                    ]
                )
            self.assertEqual(exit_code, 0)
            full_payload = json.loads(full_json.read_text(encoding="utf-8"))
            self.assertEqual(full_payload["single_turn_trace"]["answered_turn_count"], 24)

    def test_single_turn_pair_write_rolls_back_on_second_replace_failure(self) -> None:
        result = _run(_policy(SingleTurnThresholdStopPolicy))
        with tempfile.TemporaryDirectory() as directory:
            json_path = Path(directory) / "run.json"
            markdown_path = Path(directory) / "run.summary.md"
            old_json = b'{"old":"json"}\n'
            old_markdown = b"# old summary\n"
            json_path.write_bytes(old_json)
            markdown_path.write_bytes(old_markdown)
            original_replace = os.replace
            replace_count = 0

            def fail_second(source, destination):
                nonlocal replace_count
                replace_count += 1
                if replace_count == 2:
                    raise OSError("synthetic second replacement failure")
                return original_replace(source, destination)

            with patch("os.replace", side_effect=fail_second):
                with self.assertRaises(OSError):
                    write_run_artifacts(result, json_path, markdown_path)
            self.assertGreaterEqual(replace_count, 3)
            self.assertEqual(json_path.read_bytes(), old_json)
            self.assertEqual(markdown_path.read_bytes(), old_markdown)


if __name__ == "__main__":
    unittest.main()
