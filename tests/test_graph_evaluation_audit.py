from __future__ import annotations

import json
import unittest

from langgraph.checkpoint.memory import MemorySaver

from socionics_agent.graph import (
    GRAPH_AUDIT_SCHEMA_VERSION,
    GRAPH_ENGINE_ID,
    GRAPH_RESULT_SCHEMA_VERSION,
    GraphRuntime,
)
from socionics_agent.graph.replay import run_replay_assessment
from socionics_agent.schemas import QuestionBank

from tests.helpers import complete_case


def _replay_request(case, run_id: str) -> dict[str, object]:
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


def _walk_mappings(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_mappings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from _walk_mappings(child)


class GraphEvaluationAuditTests(unittest.TestCase):
    def test_compiled_replay_stamps_provenance_and_complete_safe_audit(self) -> None:
        case = complete_case("graph_audit_contract")
        run_id = "graph_audit_contract_run"
        runtime = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver())
        result = runtime.invoke(
            _replay_request(case, run_id),
            thread_id=run_id,
        )

        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["graph_provenance"]["engine"], GRAPH_ENGINE_ID)
        self.assertEqual(
            result["graph_provenance"]["result_schema_version"],
            GRAPH_RESULT_SCHEMA_VERSION,
        )
        audit = result["evaluation_audit"]
        self.assertGreaterEqual(len(audit), 1)
        required = {
            "opportunity_id",
            "action_stage_id",
            "phase",
            "allowed_tool_names",
            "emitted_count",
            "tool_name",
            "selection_legal",
            "arguments_valid",
            "outcome",
            "error_code",
            "state_progressed",
            "origin",
        }
        for entry in audit:
            self.assertEqual(entry["audit_schema_version"], GRAPH_AUDIT_SCHEMA_VERSION)
            self.assertTrue(required <= set(entry))
            self.assertIn(entry["origin"], {"agent", "availability_retry", "runtime_replay"})
            self.assertEqual(entry["emitted_count"], len(entry["calls"]))
            self.assertFalse(any("arguments" in child for child in _walk_mappings(entry)))
            self.assertFalse(any("source_quote" in child for child in _walk_mappings(entry)))
            self.assertFalse(any("answer" in child for child in _walk_mappings(entry)))

        # The provider-facing call may contain answer text, but the returned
        # compiled state/audit and every checkpoint snapshot must not.
        encoded = json.dumps(result, ensure_ascii=False)
        self.assertNotIn("private synthetic answer", encoded)
        self.assertTrue(any(item["arguments_valid"] is True for item in audit))

        saved = runtime.state(thread_id=run_id)
        self.assertEqual(saved["graph_provenance"]["engine"], GRAPH_ENGINE_ID)

    def test_provider_failure_is_audited_without_treating_it_as_a_tool_call(self) -> None:
        def runner(state):
            if state.get("_graph_action") == "provider_call":
                return {
                    "outcome": "provider_error",
                    "status": "failed",
                    "failure_code": "provider_http_503",
                    "retryable": False,
                    "allowed_tool_names": ["select_question"],
                    "state": {"phase": "selecting_seed"},
                }
            return {
                "outcome": "domain_ready",
                "status": "running",
                "state": {"phase": "selecting_seed"},
            }

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        result = runtime.invoke(
            {"operation": "evaluation_fixture"},
            thread_id="graph_audit_provider_failure",
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(result["evaluation_audit"]), 1)
        entry = result["evaluation_audit"][0]
        self.assertEqual(entry["emitted_count"], 0)
        self.assertIsNone(entry["tool_name"])
        self.assertFalse(entry["selection_legal"])
        self.assertEqual(entry["error_code"], "provider_http_503")
        self.assertEqual(entry["state_progressed"], False)


if __name__ == "__main__":
    unittest.main()
