from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from socionics_agent.adapters import AdapterError
from socionics_agent.graph import GraphRuntime
from socionics_agent.graph.live import GraphSingleTurnEngine, run_live_assessment
from socionics_agent.graph.builder import build_graph
from socionics_agent.graph.state import ANSWER_SUBMISSION_SCHEMA_VERSION
from socionics_agent.graph.transport import put_answer_handoff
from socionics_agent.loop import DeterministicSingleTurnToolCallingAdapter, ToolAgentResponse
from socionics_agent.policy import SingleTurnThresholdStopPolicy
from socionics_agent.schemas import QuestionBank
from socionics_agent.tools import ToolCall, ToolResult


class _RetryAdapter:
    model_version = "graph-retry-fixture"
    synthetic = True

    def __init__(self) -> None:
        self.inner = DeterministicSingleTurnToolCallingAdapter()
        self.calls = 0

    def respond(self, request):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("transient provider failure")
        return self.inner.respond(request)


class _RepairAdapter:
    model_version = "graph-repair-fixture"
    synthetic = True

    def __init__(self) -> None:
        self.inner = DeterministicSingleTurnToolCallingAdapter()
        self.bad_once = False

    def respond(self, request):
        response = self.inner.respond(request)
        if request.state_summary.get("phase") == "analyzing" and not self.bad_once:
            self.bad_once = True
            return ToolAgentResponse(
                tool_calls=(ToolCall("repair-invalid", "submit_turn_decision", {}),)
            )
        return response


class _InvalidProviderAdapter:
    model_version = "graph-invalid-provider-fixture"
    synthetic = True

    def __init__(self, code: str) -> None:
        self.code = code
        self.calls = 0

    def respond(self, request):
        self.calls += 1
        raise AdapterError(
            "synthetic malformed provider response",
            code=self.code,
            status_code=502,
        )


class _AlwaysInvalidDecisionAdapter:
    model_version = "graph-repair-exhaustion-fixture"
    synthetic = True

    def __init__(self) -> None:
        self.inner = DeterministicSingleTurnToolCallingAdapter()
        self.calls = 0

    def respond(self, request):
        self.calls += 1
        if request.state_summary.get("phase") == "analyzing":
            return ToolAgentResponse(
                tool_calls=(
                    ToolCall(
                        f"repair-invalid-{self.calls}",
                        "submit_turn_decision",
                        {},
                    ),
                )
            )
        return self.inner.respond(request)


class _MultipleToolCallAdapter:
    model_version = "graph-multiple-call-fixture"
    synthetic = True

    def __init__(self) -> None:
        self.calls = 0

    def respond(self, request):
        self.calls += 1
        return ToolAgentResponse(
            tool_calls=(
                ToolCall(
                    "multi-select-q01",
                    "select_question",
                    {
                        "question_id": "q01",
                        "discrimination_intent": {"target": "x", "reason": "first"},
                    },
                ),
                ToolCall(
                    "multi-select-q02",
                    "select_question",
                    {
                        "question_id": "q02",
                        "discrimination_intent": {"target": "x", "reason": "second"},
                    },
                ),
            )
        )


class _TelemetryAdapter:
    model_version = "graph-telemetry-fixture"
    synthetic = True

    def __init__(self) -> None:
        self.inner = DeterministicSingleTurnToolCallingAdapter()
        self.calls = 0
        self.last_usage = None
        self.last_request_id = None

    def respond(self, request):
        self.calls += 1
        if self.calls == 1:
            self.last_usage = {
                "input_tokens": 11,
                "output_tokens": 7,
                "total_tokens": 18,
            }
            self.last_request_id = "graph-telemetry-error"
            raise AdapterError(
                "synthetic upstream failure",
                code="provider_http_502",
                status_code=502,
            )
        self.last_usage = {
            "input_tokens": 13,
            "output_tokens": 9,
            "total_tokens": 22,
        }
        self.last_request_id = "graph-telemetry-ok"
        return self.inner.respond(request)


class _ProviderPrivatePayloadAdapter:
    model_version = "graph-provider-private-payload-fixture"
    synthetic = True

    MESSAGE_SENTINEL = "provider-message-must-not-be-checkpointed"
    METADATA_SENTINEL = "provider-metadata-must-not-be-checkpointed"

    def __init__(self) -> None:
        self.inner = DeterministicSingleTurnToolCallingAdapter()

    def respond(self, request):
        response = self.inner.respond(request)
        return {
            "tool_calls": [call.to_dict() for call in response.tool_calls],
            "message": self.MESSAGE_SENTINEL,
            "raw": {"sentinel": self.METADATA_SENTINEL},
            "payload": {"sentinel": self.METADATA_SENTINEL},
            "reasoning": self.METADATA_SENTINEL,
            "response_metadata": {"sentinel": self.METADATA_SENTINEL},
            "additional_kwargs": {"sentinel": self.METADATA_SENTINEL},
        }


class LangGraphLiveEngineTests(unittest.TestCase):
    def _components(self, adapter):
        bank = QuestionBank.default()
        return bank, adapter, SingleTurnThresholdStopPolicy(), adapter.model_version

    def test_provider_retry_is_bounded_before_first_action(self) -> None:
        adapter = _RetryAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_retry_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 1,
        }
        state = {
            "run_id": "graph_retry_run",
            "request": request,
        }
        with patch("socionics_agent.graph.live._live_components", return_value=self._components(adapter)):
            result = GraphSingleTurnEngine(state, request).run()
        self.assertEqual(result["status"], "paused")
        self.assertEqual(adapter.calls, 2)

    def test_compiled_provider_retry_succeeds_and_checkpoints_counters(self) -> None:
        adapter = _RetryAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_compiled_retry_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 1,
        }
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        with patch(
            "socionics_agent.graph.live._live_components",
            return_value=self._components(adapter),
        ):
            result = runtime.invoke(
                request,
                thread_id="graph_compiled_retry_run",
            )
            resumed = runtime.resume(
                "compiled retry answer",
                thread_id="graph_compiled_retry_run",
            )

        self.assertEqual(result["status"], "paused")
        self.assertEqual(adapter.calls, 3)
        telemetry = result["result"]["state"]["provider_telemetry"]
        self.assertEqual(
            [(item["attempt_index"], item["http_attempt_index"]) for item in telemetry],
            [(0, 1), (1, 2)],
        )
        self.assertEqual(
            [item["model_turn_index"] for item in telemetry],
            [1, 1],
        )
        # The retry node's increment is checkpointed, then cleared when the
        # successful transaction crosses the provider-action boundary.
        retry_states = [
            snapshot.values
            for snapshot in runtime.graph.get_state_history(
                {"configurable": {"thread_id": "graph_compiled_retry_run"}}
            )
            if snapshot.values.get("node") == "provider_retry"
        ]
        self.assertEqual(len(retry_states), 1)
        self.assertEqual(retry_states[0]["provider_attempt"], 1)
        self.assertEqual(result["provider_attempt"], 0)
        resumed_telemetry = resumed["result"]["state"]["provider_telemetry"]
        self.assertEqual(
            [
                (item["model_turn_index"], item["attempt_index"], item["http_attempt_index"])
                for item in resumed_telemetry
            ],
            [(1, 0, 1), (1, 1, 2), (2, 0, 3)],
        )
        self.assertEqual(resumed["provider_attempt"], 0)

    def test_compiled_checkpoints_exclude_provider_private_payloads(self) -> None:
        adapter = _ProviderPrivatePayloadAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_provider_private_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
        }
        thread_id = "graph_provider_private_run"
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        with patch(
            "socionics_agent.graph.live._live_components",
            return_value=self._components(adapter),
        ):
            result = runtime.invoke(request, thread_id=thread_id)

        self.assertEqual(result["status"], "paused")
        private_keys = {
            "raw",
            "payload",
            "reasoning",
            "response_metadata",
            "additional_kwargs",
        }
        config = {"configurable": {"thread_id": thread_id}}
        for snapshot in runtime.graph.get_state_history(config):
            serialized = json.dumps(snapshot.values, sort_keys=True, default=str)
            self.assertNotIn(adapter.MESSAGE_SENTINEL, serialized)
            self.assertNotIn(adapter.METADATA_SENTINEL, serialized)
            for key in private_keys:
                self.assertNotIn(json.dumps(key), serialized)
            for result_key in ("execution_result", "normalized_result"):
                provider_result = snapshot.values.get(result_key)
                if isinstance(provider_result, dict):
                    self.assertNotIn("message", provider_result)

    def test_fresh_graph_context_resubmits_answer_without_duplicate_transaction(self) -> None:
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_fresh_context_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 0,
        }
        saver = MemorySaver()
        thread_id = "graph_fresh_context_run"
        config = {"configurable": {"thread_id": thread_id}}
        first_graph = build_graph(run_live_assessment, checkpointer=saver)
        first = first_graph.invoke(
            {"run_id": thread_id, "request": request},
            config=config,
        )
        self.assertEqual(first["status"], "paused")
        submission = {
            "schema_version": ANSWER_SUBMISSION_SCHEMA_VERSION,
            "question_id": "q01",
            "submission_id": "fresh-old-submission",
            "answer": "private answer must not leak",
        }
        # Stop after the provider response has been checkpointed, leaving the
        # graph at a pending decision with private process-local context gone.
        first_graph.invoke(
            Command(resume=put_answer_handoff(thread_id, submission)),
            config=config,
            interrupt_after=["call_model"],
        )
        fresh_graph = build_graph(run_live_assessment, checkpointer=saver)
        paused = fresh_graph.invoke(None, config=config)
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(paused["error_code"], "answer_resubmission_required")
        self.assertEqual(
            paused["__interrupt__"][0].value["kind"],
            "answer_resubmission_required",
        )
        replacement = dict(submission)
        replacement["submission_id"] = "fresh-new-submission"
        resumed = fresh_graph.invoke(
            Command(resume=put_answer_handoff(thread_id, replacement)),
            config=config,
        )
        self.assertEqual(resumed["status"], "paused")
        self.assertEqual(resumed["result"]["state"]["answered_question_ids"], ["q01"])
        log = resumed["result"]["state"]["tool_call_log"]
        decision_records = [
            item for item in log if item.get("tool_name") == "submit_turn_decision"
        ]
        self.assertEqual(len(decision_records), 1)
        self.assertEqual(
            resumed["__interrupt__"][0].value["kind"], "answer_required"
        )
        for snapshot in fresh_graph.get_state_history(config):
            serialized = json.dumps(snapshot.values, sort_keys=True, default=str)
            self.assertNotIn(submission["answer"], serialized)

    def test_compiled_provider_retry_budget_exhaustion_is_terminal(self) -> None:
        adapter = _InvalidProviderAdapter("provider_http_502")
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_compiled_exhaustion_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 1,
        }
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        with patch(
            "socionics_agent.graph.live._live_components",
            return_value=self._components(adapter),
        ):
            result = runtime.invoke(
                request,
                thread_id="graph_compiled_exhaustion_run",
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "provider_http_502")
        self.assertEqual(adapter.calls, 2)
        telemetry = result["result"]["state"]["provider_telemetry"]
        self.assertEqual(
            [(item["attempt_index"], item["http_attempt_index"], item["model_turn_index"])
             for item in telemetry],
            [(0, 1, 1), (1, 2, 1)],
        )
        self.assertEqual(result["provider_attempt"], 1)

    def test_rejected_decision_is_repaired_without_replaying_answer_transaction(self) -> None:
        adapter = _RepairAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_repair_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 0,
        }
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        with patch("socionics_agent.graph.live._live_components", return_value=self._components(adapter)):
            runtime.invoke(request, thread_id="graph_repair_run")
            result = runtime.resume("answer requiring repair", thread_id="graph_repair_run")
        self.assertEqual(result["status"], "paused")
        records = result["result"]["state"]["tool_call_log"]
        self.assertEqual([item["status"] for item in records[-2:]], ["rejected", "committed"])
        self.assertEqual(len(result["result"]["state"]["answered_question_ids"]), 1)
        visited = {event.get("message") for event in result["events"]}
        self.assertTrue(
            {
                "ingest_answer",
                "prepare_action",
                "call_model",
                "validate_action",
                "execute_transaction",
                "persist_sanitized_state",
                "repair_decision",
            }
            <= visited
        )

    def test_tool_executor_idempotency_conflict_is_not_retried_as_a_new_transaction(self) -> None:
        adapter = DeterministicSingleTurnToolCallingAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_idempotency_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
        }
        state = {"run_id": "graph_idempotency_run", "request": request}
        with patch("socionics_agent.graph.live._live_components", return_value=self._components(adapter)):
            engine = GraphSingleTurnEngine(state, request)
            self.assertTrue(engine._persist_initial())
            first = engine.executor.execute(
                ToolCall("same-call", "select_question", {"question_id": "q01", "discrimination_intent": {"target": "x", "reason": "y"}})
            )
            second = engine.executor.execute(
                ToolCall("same-call", "select_question", {"question_id": "q02", "discrimination_intent": {"target": "x", "reason": "y"}})
            )
        self.assertTrue(first.ok)
        self.assertFalse(second.ok)
        self.assertEqual(second.error_code, "idempotency_conflict")

    def test_invalid_adapter_errors_are_not_retried(self) -> None:
        for code in ("invalid_provider_response", "invalid_agent_response"):
            with self.subTest(code=code):
                adapter = _InvalidProviderAdapter(code)
                request = {
                    "operation": "live_assessment",
                    "respondent_id": f"graph_{code}_respondent",
                    "adapter": "fake",
                    "mode": "threshold-stop",
                    "max_retries": 3,
                }
                state = {"run_id": f"graph_{code}_run", "request": request}
                with patch(
                    "socionics_agent.graph.live._live_components",
                    return_value=self._components(adapter),
                ):
                    result = GraphSingleTurnEngine(state, request).run()
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["failure_code"], code)
                self.assertEqual(adapter.calls, 1)
                telemetry = result["state"]["provider_telemetry"]
                self.assertEqual(len(telemetry), 1)
                self.assertEqual(telemetry[0]["attempt_index"], 0)
                self.assertEqual(telemetry[0]["http_attempt_index"], 1)
                self.assertEqual(telemetry[0]["retry_count"], 0)
                self.assertEqual(telemetry[0]["safe_error_code"], code)
                self.assertEqual(telemetry[0]["status_code"], 502)

    def test_repair_budget_exhaustion_stops_without_an_extra_provider_call(self) -> None:
        adapter = _AlwaysInvalidDecisionAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_repair_exhaustion_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 0,
        }
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        with patch(
            "socionics_agent.graph.live._live_components",
            return_value=self._components(adapter),
        ):
            runtime.invoke(request, thread_id="graph_repair_exhaustion_run")
            result = runtime.resume(
                "answer requiring five repairs",
                thread_id="graph_repair_exhaustion_run",
            )
        self.assertEqual(result["result"]["status"], "failed")
        self.assertEqual(result["result"]["failure_code"], "decision_repair_exhausted")
        # One selection plus exactly max_decision_repairs + 1 rejected
        # decisions.  The next provider request must never be issued.
        self.assertEqual(adapter.calls, 1 + 5)
        domain = result["result"]["state"]
        self.assertEqual(domain["phase"], "failed")
        self.assertEqual(domain["current_turn"]["decision_attempts"], 5)
        self.assertEqual(
            [record["status"] for record in domain["tool_call_log"][-5:]],
            ["rejected"] * 5,
        )

    def test_extra_tool_calls_are_audited_at_single_turn_boundary(self) -> None:
        adapter = _MultipleToolCallAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_multiple_call_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 0,
        }
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        with patch(
            "socionics_agent.graph.live._live_components",
            return_value=self._components(adapter),
        ):
            result = runtime.invoke(request, thread_id="graph_multiple_call_run")
        self.assertEqual(result["status"], "paused")
        self.assertEqual(adapter.calls, 1)
        graph_result = result["result"]
        domain = graph_result["state"]
        self.assertEqual(domain["asked_question_ids"], ["q01"])
        self.assertEqual(domain["pending_question_ids"], ["q01"])
        self.assertEqual(
            [record["status"] for record in domain["tool_call_log"][-2:]],
            ["committed", "rejected"],
        )
        self.assertEqual(domain["tool_call_log"][-1]["error_code"], "single_turn_call_boundary")
        self.assertEqual(
            [(item["call_id"], item["ok"], item.get("error_code")) for item in graph_result["tool_results"]],
            [
                ("multi-select-q01", True, None),
                ("multi-select-q02", False, "single_turn_call_boundary"),
            ],
        )

    def test_extra_tool_call_checkpoint_failure_is_terminal_after_primary_commit(self) -> None:
        adapter = _MultipleToolCallAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_extra_checkpoint_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 3,
        }
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        rejection = ToolResult(
            call_id="multi-select-q02",
            name="select_question",
            ok=False,
            error_code="checkpoint_error",
            error_message="checkpoint persistence failed",
        )
        with (
            patch(
                "socionics_agent.graph.live._live_components",
                return_value=self._components(adapter),
            ),
            patch(
                "socionics_agent.graph.live.ToolExecutor.reject",
                return_value=rejection,
            ) as reject,
        ):
            result = runtime.invoke(
                request,
                thread_id="graph_extra_checkpoint_run",
            )

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "checkpoint_error")
        self.assertEqual(result["error_message"], "checkpoint persistence failed")
        graph_result = result["result"]
        self.assertEqual(graph_result["outcome"], "persistence_error")
        self.assertEqual(graph_result["status"], "failed")
        self.assertEqual(graph_result["failure_code"], "checkpoint_error")
        self.assertEqual(graph_result["failure_message"], "checkpoint persistence failed")
        self.assertEqual(
            [(item["call_id"], item["ok"], item.get("error_code")) for item in graph_result["tool_results"]],
            [
                ("multi-select-q01", True, None),
                ("multi-select-q02", False, "checkpoint_error"),
            ],
        )
        self.assertEqual(adapter.calls, 1)
        reject.assert_called_once()
        domain = graph_result["state"]
        self.assertEqual(domain["asked_question_ids"], ["q01"])
        self.assertEqual(
            [record["call_id"] for record in domain["tool_call_log"]],
            ["multi-select-q01"],
        )
        visited = {event.get("message") for event in result["events"]}
        self.assertNotIn("provider_retry", visited)
        self.assertNotIn("repair_decision", visited)

    def test_provider_attempt_telemetry_keeps_status_usage_and_request_id(self) -> None:
        adapter = _TelemetryAdapter()
        request = {
            "operation": "live_assessment",
            "respondent_id": "graph_telemetry_respondent",
            "adapter": "fake",
            "mode": "threshold-stop",
            "max_retries": 1,
        }
        state = {"run_id": "graph_telemetry_run", "request": request}
        with patch(
            "socionics_agent.graph.live._live_components",
            return_value=self._components(adapter),
        ):
            result = GraphSingleTurnEngine(state, request).run()
        self.assertEqual(result["status"], "paused")
        self.assertEqual(adapter.calls, 2)
        first, second = result["state"]["provider_telemetry"]
        self.assertEqual(first["model_turn_index"], second["model_turn_index"])
        self.assertEqual(first["attempt_index"], 0)
        self.assertEqual(second["attempt_index"], 1)
        self.assertEqual(first["http_attempt_index"], 1)
        self.assertEqual(second["http_attempt_index"], 2)
        self.assertEqual(first["provider_status"], 502)
        self.assertEqual(second["provider_status"], "ok")
        self.assertEqual(first["safe_error_code"], "provider_http_502")
        self.assertEqual(first["input_tokens"], 11)
        self.assertEqual(second["total_tokens"], 22)
        self.assertEqual(first["provider_request_id"], "graph-telemetry-error")
        self.assertEqual(second["provider_request_id"], "graph-telemetry-ok")
        self.assertIsInstance(first["latency_ms"], (int, float))
        self.assertGreaterEqual(first["latency_ms"], 0)


if __name__ == "__main__":
    unittest.main()
