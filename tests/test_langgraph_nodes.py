from __future__ import annotations

import unittest
import time
import json

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from socionics_agent.graph import GraphRuntime
from socionics_agent.graph.live import run_live_assessment
from socionics_agent.graph.nodes import (
    GraphNodeDependencies,
    call_model,
    completed,
    failed,
    ingest_answer,
    prepare_action,
    validate_action,
)
from socionics_agent.graph.routing import route_model_request
from socionics_agent.graph.transport import (
    AnswerHandoffStore,
    ReplayCaseHandoffStore,
    is_replay_case_token,
    put_answer_handoff,
)
from tests.helpers import complete_case


class LangGraphNodeTopologyTests(unittest.TestCase):
    def test_lifecycle_nodes_are_named_and_reachable(self) -> None:
        runtime = GraphRuntime(
            lambda state: {
                "status": "completed",
                "state": {"phase": "completed"},
            },
            checkpointer=MemorySaver(),
        )
        names = set(runtime.graph.get_graph().nodes)
        self.assertTrue(
            {
                "bootstrap_and_validate",
                "await_answer",
                "ingest_answer",
                "call_model",
                "prepare_action",
                "validate_action",
                "execute_transaction",
                "provider_retry",
                "repair_decision",
                "persist_sanitized_state",
                "completed",
                "failed",
            } <= names
        )
        result = runtime.invoke({}, thread_id="graph_nodes_complete")
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["node"], "completed")
        self.assertTrue(
            {"prepare_action", "execute_transaction"}
            <= {event.get("message") for event in result["events"]}
        )
        self.assertTrue(
            {
                "route_phase",
                "answer_interrupt",
                "domain_execution",
                "select_question_request",
                "analysis_request",
                "finalization_request",
                "execute_domain_run",
                "normalize_model_response",
                "route_after_persist",
            }.isdisjoint(names)
        )

    def test_model_request_route_is_phase_specific(self) -> None:
        self.assertEqual(route_model_request({}), "call_model")
        self.assertEqual(
            route_model_request({"answer_ingested": True}), "call_model"
        )
        self.assertEqual(
            route_model_request({"result": {"state": {"phase": "finalizing"}}}),
            "call_model",
        )

    def test_answer_is_scrubbed_when_normalization_fails(self) -> None:
        calls = []

        def runner(state):
            calls.append(dict(state.get("request", {})))
            if not state.get("request", {}).get("answer"):
                return {
                    "status": "paused",
                    "state": {"phase": "awaiting_answers", "pending_question_ids": ["q01"]},
                }
            return {
                "status": "unexpected",
                "state": {"phase": "failed"},
                "answer": state.get("request", {}).get("answer"),
            }

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        runtime.invoke({}, thread_id="graph_nodes_bad_result")
        first = runtime.resume("private initial answer", thread_id="graph_nodes_bad_result")
        self.assertEqual(first["status"], "failed")
        self.assertNotIn("private initial answer", str(first))
        saved = runtime.graph.get_state(
            {"configurable": {"thread_id": "graph_nodes_bad_result"}}
        ).values
        self.assertNotIn("private initial answer", str(saved))
        answer_calls = [call for call in calls if call.get("answer") == "private initial answer"]
        self.assertTrue(answer_calls)

    def test_live_failure_after_answer_has_no_answer_in_final_checkpoint(self) -> None:
        def runner(state):
            if state.get("request", {}).get("answer"):
                raise RuntimeError("provider fixture failure")
            return {
                "status": "paused",
                "state": {"phase": "awaiting_answers", "pending_question_ids": ["q01"]},
            }

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        runtime.invoke({}, thread_id="graph_nodes_privacy")
        result = runtime.resume("private answer", thread_id="graph_nodes_privacy")
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("private answer", str(result))
        saved = runtime.graph.get_state(
            {"configurable": {"thread_id": "graph_nodes_privacy"}}
        ).values
        self.assertNotIn("private answer", str(saved))

    def test_interrupt_answer_never_appears_in_any_graph_snapshot(self) -> None:
        seen_requests = []

        def runner(state):
            request = dict(state.get("request", {}))
            seen_requests.append(request)
            if request.get("answer") is None:
                return {
                    "status": "paused",
                    "state": {"phase": "awaiting_answers", "pending_question_ids": ["q01"]},
                }
            return {"status": "completed", "state": {"phase": "completed"}}

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        runtime.invoke({}, thread_id="graph_nodes_snapshot_privacy")
        answer = "answer must remain transient in graph checkpoints"
        completed = runtime.resume(answer, thread_id="graph_nodes_snapshot_privacy")
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(seen_requests[-1]["answer"], answer)
        config = {"configurable": {"thread_id": "graph_nodes_snapshot_privacy"}}
        for snapshot in runtime.graph.get_state_history(config):
            self.assertNotIn(answer, str(snapshot.values))

    def test_expired_opaque_resume_token_requests_same_answer_again(self) -> None:
        def runner(_state):
            return {
                "status": "paused",
                "state": {
                    "phase": "awaiting_answers",
                    "pending_question_ids": ["q01"],
                },
            }

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        runtime.invoke({}, thread_id="graph_nodes_expired_token")
        result = runtime.graph.invoke(
            Command(resume="resume_expired_or_evicted"),
            config={"configurable": {"thread_id": "graph_nodes_expired_token"}},
        )
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["error_code"], "answer_resubmission_required")
        self.assertEqual(
            result["__interrupt__"][0].value,
            {
                "kind": "answer_resubmission_required",
                "question_id": "q01",
                "run_id": "graph_nodes_expired_token",
            },
        )
        self.assertNotIn("resume_expired_or_evicted", str(result))

    def test_wrong_thread_opaque_token_requests_same_answer_again(self) -> None:
        runtime = GraphRuntime(
            lambda _state: {
                "status": "paused",
                "state": {
                    "phase": "awaiting_answers",
                    "pending_question_ids": ["q01"],
                },
            },
            checkpointer=MemorySaver(),
        )
        runtime.invoke({}, thread_id="graph_nodes_token_target")
        token = put_answer_handoff(
            "graph_nodes_token_owner",
            {"question_id": "q01", "answer": "must remain private"},
        )
        result = runtime.graph.invoke(
            Command(resume=token),
            config={"configurable": {"thread_id": "graph_nodes_token_target"}},
        )
        self.assertEqual(result["status"], "paused")
        self.assertEqual(result["error_code"], "answer_resubmission_required")
        self.assertEqual(result["__interrupt__"][0].value["question_id"], "q01")
        self.assertNotIn("must remain private", str(result))

    def test_transport_handoff_expires_without_access(self) -> None:
        store = AnswerHandoffStore(max_age_seconds=0.02)
        store.put("ttl-thread", {"answer": "private ttl answer"})
        deadline = time.monotonic() + 0.5
        while len(store) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(store), 0)


class LangGraphAnswerHandoffTests(unittest.TestCase):
    """Transient answer hand-offs are scoped, one-shot, and fail-closed."""

    @staticmethod
    def _state(thread_id: str = "thread-a"):
        return {
            "thread_id": thread_id,
            "run_id": thread_id,
            "status": "running",
            "phase": "answer_received",
            "request": {},
            "result": {
                "state": {
                    "phase": "awaiting_answers",
                    "pending_question_ids": ["q01"],
                }
            },
        }

    def test_consumption_is_once_and_thread_scoped(self) -> None:
        seen = []

        def runner(state):
            seen.append(dict(state.get("request", {})))
            return {"status": "completed", "state": {"phase": "completed"}}

        dependencies = GraphNodeDependencies(runner=runner)
        dependencies.put_answer("thread-a", "answer-a")
        dependencies.put_answer("thread-b", "answer-b")

        first = call_model(self._state("thread-a"), dependencies)
        second = call_model(self._state("thread-a"), dependencies)

        self.assertEqual(first["execution_result"]["status"], "completed")
        self.assertEqual(second["execution_result"]["status"], "completed")
        self.assertEqual(seen[0]["answer"], "answer-a")
        self.assertNotIn("answer", seen[1])
        self.assertEqual(dependencies.answer_handoffs, {"thread-b": "answer-b"})

    def test_graph_local_handoffs_expire_without_access(self) -> None:
        dependencies = GraphNodeDependencies(
            runner=lambda _state: {},
            max_age_seconds=0.02,
        )
        dependencies.put_answer("ttl-thread", "private ttl answer")
        dependencies.put_tool_calls(
            "ttl-thread",
            [{"call_id": "private-call", "name": "submit_turn_decision"}],
        )
        deadline = time.monotonic() + 0.5
        while (
            dependencies.answer_handoffs or dependencies.tool_call_handoffs
        ) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(dependencies.answer_handoffs, {})
        self.assertEqual(dependencies.tool_call_handoffs, {})

    def test_runner_exception_clears_only_its_thread(self) -> None:
        def runner(_state):
            raise RuntimeError("synthetic provider error")

        dependencies = GraphNodeDependencies(runner=runner)
        dependencies.put_answer("thread-a", "private answer-a")
        dependencies.put_answer("thread-b", "private answer-b")

        result = call_model(self._state("thread-a"), dependencies)

        self.assertEqual(result["error_code"], "graph_runner_error")
        self.assertNotIn("private answer-a", str(result))
        self.assertEqual(dependencies.answer_handoffs, {"thread-b": "private answer-b"})

    def test_ingest_validation_clears_handoff(self) -> None:
        dependencies = GraphNodeDependencies(
            runner=lambda _state: {"status": "completed", "state": {"phase": "completed"}}
        )
        dependencies.put_answer("thread-a", "private invalid answer")
        state = self._state()
        state["result"] = {"state": {"phase": "completed", "pending_question_ids": []}}

        result = ingest_answer(state, dependencies)

        self.assertEqual(result["error_code"], "answer_not_expected")
        self.assertEqual(dependencies.answer_handoffs, {})
        self.assertNotIn("private invalid answer", str(result))

    def test_normalization_and_action_validation_clear_handoff(self) -> None:
        dependencies = GraphNodeDependencies(
            runner=lambda _state: {"status": "completed", "state": {"phase": "completed"}}
        )
        dependencies.put_answer("thread-a", "private normalization answer")
        normalized = prepare_action(
            {**self._state(), "execution_result": {"status": "unexpected"}},
            dependencies,
        )
        self.assertEqual(normalized["error_code"], "invalid_graph_status")
        self.assertEqual(dependencies.answer_handoffs, {})

        dependencies.put_answer("thread-a", "private validation answer")
        invalid = validate_action(
            {**self._state(), "normalized_result": {"status": "completed"}},
            dependencies,
        )
        self.assertEqual(invalid["error_code"], "invalid_graph_state")
        self.assertEqual(dependencies.answer_handoffs, {})

    def test_prepare_action_normalizes_calls_and_keeps_private_call_transient(self) -> None:
        dependencies = GraphNodeDependencies(
            runner=lambda _state: {"status": "completed", "state": {"phase": "completed"}}
        )
        private_call = {
            "call_id": "private-call",
            "name": "submit_turn_decision",
            "arguments": {
                "candidate_scope": ["IEE"],
                "source_quote": "private answer text",
            },
        }
        dependencies.put_tool_calls("thread-a", [private_call])
        result = prepare_action(
            {
                **self._state(),
                "execution_result": {
                    "outcome": "provider_response",
                    "status": "running",
                    "tool_calls": [private_call],
                },
            },
            dependencies,
        )

        self.assertEqual(result["orchestration_outcome"], "action_pending")
        self.assertEqual(result["pending_tool_call"]["call_id"], "private-call")
        self.assertEqual(
            result["normalized_result"]["tool_calls"][0]["call_id"],
            "private-call",
        )
        self.assertNotIn("private answer text", str(result))
        self.assertEqual(
            dependencies.peek_tool_calls("thread-a")[0]["arguments"]["source_quote"],
            "private answer text",
        )

    def test_prepare_action_preserves_complete_result_and_failure_codes(self) -> None:
        complete = prepare_action(
            {
                **self._state(),
                "execution_result": {
                    "outcome": "domain_ready",
                    "status": "running",
                    "state": {"phase": "selecting_seed"},
                },
            }
        )
        self.assertEqual(complete["normalized_result"]["outcome"], "domain_ready")
        self.assertEqual(complete["orchestration_outcome"], "domain_ready")

        missing_call = prepare_action(
            {
                **self._state(),
                "execution_result": {
                    "outcome": "provider_response",
                    "status": "running",
                    "tool_calls": [],
                },
            }
        )
        self.assertEqual(missing_call["error_code"], "agent_no_tool_call")

    def test_prepare_action_rejects_mixed_valid_and_malformed_tool_calls(self) -> None:
        dependencies = GraphNodeDependencies(
            runner=lambda _state: {
                "outcome": "provider_response",
                "status": "running",
                "tool_calls": [
                    {
                        "call_id": "valid-call",
                        "name": "select_question",
                        "arguments": {"question_id": "q01"},
                    },
                    "malformed-call",
                ],
            }
        )
        state = self._state()
        model_update = call_model(state, dependencies, retain_answer=True)
        prepared = prepare_action({**state, **model_update}, dependencies)

        self.assertEqual(prepared["error_code"], "invalid_tool_call")
        self.assertEqual(prepared["pending_tool_call"], {})
        self.assertEqual(prepared["pending_tool_calls"], [])
        self.assertEqual(prepared["normalized_result"], {})
        self.assertNotIn("malformed-call", str(prepared))

    def test_success_and_failure_terminals_clear_handoff(self) -> None:
        dependencies = GraphNodeDependencies(
            runner=lambda _state: {"status": "completed", "state": {"phase": "completed"}}
        )
        dependencies.put_answer("thread-a", "private completed answer")
        result = completed(self._state(), dependencies)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(dependencies.answer_handoffs, {})

        dependencies.put_answer("thread-a", "private failed answer")
        result = failed(
            {**self._state(), "error_code": "synthetic_failure"},
            dependencies,
        )
        self.assertEqual(result["error_code"], "synthetic_failure")
        self.assertEqual(dependencies.answer_handoffs, {})
        self.assertNotIn("private failed answer", str(result))


class LangGraphReplayCaseHandoffTests(unittest.TestCase):
    """Replay cases stay in a bounded, thread-scoped ephemeral capability."""

    def test_get_is_repeatable_for_one_thread_and_token_is_opaque(self) -> None:
        case = complete_case("replay_case_store_repeat")
        store = ReplayCaseHandoffStore(max_age_seconds=1)
        token = store.put("replay-thread", case)

        self.assertTrue(is_replay_case_token(token))
        self.assertNotIn(case.answers[0].text, token)
        self.assertEqual(store.get("replay-thread", token), case)
        # Replay reads one selected answer at a time, so the capability is
        # intentionally repeatable during this run rather than one-shot.
        self.assertEqual(store.get("replay-thread", token), case)
        self.assertEqual(store.metadata("replay-thread", token), case.to_public_dict(include_text=False))
        store.discard(token, thread_id="replay-thread")
        self.assertIsNone(store.get("replay-thread", token))

    def test_wrong_thread_access_is_fail_closed(self) -> None:
        case = complete_case("replay_case_store_scope")
        store = ReplayCaseHandoffStore(max_age_seconds=1)
        token = store.put("owner-thread", case)

        self.assertIsNone(store.get("other-thread", token))
        self.assertFalse(store.contains("owner-thread", token))

    def test_expiry_removes_case_without_access(self) -> None:
        case = complete_case("replay_case_store_ttl")
        store = ReplayCaseHandoffStore(max_age_seconds=0.02)
        token = store.put("ttl-thread", case)
        deadline = time.monotonic() + 0.5
        while len(store) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(store), 0)
        self.assertIsNone(store.get("ttl-thread", token))

    def test_successful_get_refreshes_idle_ttl(self) -> None:
        case = complete_case("replay_case_store_idle_ttl")
        store = ReplayCaseHandoffStore(max_age_seconds=0.05)
        token = store.put("idle-ttl-thread", case)
        time.sleep(0.03)
        self.assertIsNotNone(store.get("idle-ttl-thread", token))
        time.sleep(0.03)
        self.assertIsNotNone(store.get("idle-ttl-thread", token))
        deadline = time.monotonic() + 0.25
        while len(store) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(store), 0)

    def test_entry_and_complete_json_byte_budgets_evict_old_cases(self) -> None:
        case_a = complete_case("replay_case_store_evict_a")
        case_b = complete_case("replay_case_store_evict_b")
        case_size = len(
            json.dumps(
                case_a.to_public_dict(include_text=True),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        )
        store = ReplayCaseHandoffStore(
            max_entries=1,
            max_total_case_bytes=case_size * 2,
            max_age_seconds=1,
        )
        token_a = store.put("evict-thread-a", case_a)
        token_b = store.put("evict-thread-b", case_b)

        self.assertIsNone(store.get("evict-thread-a", token_a))
        self.assertEqual(store.get("evict-thread-b", token_b), case_b)


if __name__ == "__main__":
    unittest.main()
