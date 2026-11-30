"""Parity and privacy gates for the LangGraph A1 runtime boundary.

These tests deliberately keep the deterministic ``ToolLoop`` as a semantic
oracle while exercising it through the compiled graph facade.  The graph is
responsible for the checkpoint/transport envelope; the domain loop remains
responsible for policy, scoring, evidence, and finalization semantics.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from typing import Any, Mapping
import unittest
from unittest.mock import patch

from langgraph.checkpoint.memory import MemorySaver

from socionics_agent.graph import GraphRuntime, GraphRuntimeError
from socionics_agent.graph.live import (
    GraphCheckpointStore,
    live_graph_identity,
    run_live_assessment,
)
from socionics_agent.graph.nodes import GraphNodeDependencies, replay_answer
from socionics_agent.graph.replay import (
    _replay_answer_submission,
    run_replay_assessment,
)
from socionics_agent.loop import (
    DeterministicSingleTurnToolCallingAdapter,
    ToolLoop,
)
from socionics_agent.policy import (
    SingleTurnScoredFullReplayPolicy,
    SingleTurnThresholdStopPolicy,
)
from socionics_agent.schemas import AgentCase, QuestionBank
from socionics_agent.state_store import InMemoryCheckpointStore

from tests.helpers import complete_case


def _policy(mode: str):
    if mode == "full-replay":
        return SingleTurnScoredFullReplayPolicy()
    if mode == "threshold-stop":
        return SingleTurnThresholdStopPolicy()
    raise ValueError(f"unsupported test mode: {mode}")


def _request(case: AgentCase, *, mode: str, scenario: str) -> dict[str, Any]:
    return {
        "operation": "single_turn_replay",
        "mode": mode,
        "scenario": scenario,
        "case": case.to_public_dict(include_text=True),
    }


def _legacy_result(
    case: AgentCase,
    *,
    mode: str,
    scenario: str,
    run_id: str,
) -> dict[str, Any]:
    loop = ToolLoop(
        QuestionBank.default(),
        DeterministicSingleTurnToolCallingAdapter(scenario=scenario),
        checkpoint_store=InMemoryCheckpointStore(),
        policy=_policy(mode),
        max_model_turns=128,
        max_retries=0,
    )
    return loop.run(case, run_id=run_id).to_dict()


def _graph_harness(
    case: AgentCase,
    *,
    mode: str,
    scenario: str,
    run_id: str,
) -> tuple[GraphRuntime, dict[str, Any]]:
    """Build a graph facade around one isolated, serializable domain store."""

    domain_store = GraphCheckpointStore()

    def runner(graph_state: Mapping[str, Any]) -> dict[str, Any]:
        request = graph_state.get("request", {})
        if not isinstance(request, Mapping):
            raise ValueError("graph request must be an object")
        case_value = request.get("case")
        if not isinstance(case_value, Mapping):
            raise ValueError("graph request case must be an object")
        parsed_case = AgentCase.from_dict(case_value)
        loop = ToolLoop(
            QuestionBank.default(),
            DeterministicSingleTurnToolCallingAdapter(
                scenario=str(request.get("scenario", scenario))
            ),
            checkpoint_store=domain_store,
            policy=_policy(str(request.get("mode", mode))),
            max_model_turns=128,
            max_retries=0,
        )
        result = loop.run(
            parsed_case,
            run_id=str(graph_state.get("run_id") or run_id),
            resume=domain_store.load(run_id) is not None,
        )
        rendered = result.to_dict()
        # This is the same safe projection exposed by the live graph runner;
        # respondent-authored text is redacted before entering graph state.
        rendered["_domain_checkpoint"] = domain_store.to_dict()
        return rendered

    return GraphRuntime(runner, checkpointer=MemorySaver()), _request(
        case, mode=mode, scenario=scenario
    )


def _replay_request(
    case: AgentCase,
    *,
    mode: str,
    scenario: str,
    run_id: str,
) -> dict[str, Any]:
    """Build the same private replay request used by the graph CLI path."""

    return {
        "operation": "tool_replay",
        "run_id": run_id,
        "mode": mode,
        "scenario": scenario,
        "adapter": "fake",
        "case": case.to_public_dict(include_text=True),
        "question_bank": QuestionBank.default().to_dict(),
        "max_model_turns": 128,
        "max_retries": 0,
    }


def _drive_replay_graph(
    case: AgentCase,
    *,
    mode: str,
    scenario: str,
    run_id: str,
) -> tuple[GraphRuntime, dict[str, Any], list[dict[str, Any]]]:
    """Advance a replay graph through native answer interrupts.

    The local graph runtime deliberately pauses at each answer boundary.  A
    replay driver resumes that boundary with the answer for the question the
    graph just selected; this keeps the test on the same graph/checkpointer
    path as a future Web client while retaining deterministic fixture data.
    """

    request = _replay_request(
        case, mode=mode, scenario=scenario, run_id=run_id
    )
    runtime = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver())
    state = runtime.invoke(request, thread_id=run_id)
    states = [state]
    for _ in range(len(case.answers) + 1):
        if state.get("status") != "paused":
            break
        result = state.get("result", {})
        domain = result.get("state", {}) if isinstance(result, Mapping) else {}
        pending = domain.get("pending_question_ids", []) if isinstance(domain, Mapping) else []
        if not isinstance(pending, list) or not pending:
            raise AssertionError("replay paused without a pending question")
        state = runtime.resume(
            case.answer_for(str(pending[0])).text,
            thread_id=run_id,
        )
        states.append(state)
    # Tool replay normally acquires answers inside the graph and completes in
    # one invocation.  Use every durable snapshot for topology/privacy
    # assertions rather than treating human interrupt returns as its steps.
    config = {"configurable": {"thread_id": run_id}}
    states = [dict(snapshot.values) for snapshot in runtime.graph.get_state_history(config)]
    return runtime, state, states


def _stable_result(value: Mapping[str, Any]) -> dict[str, Any]:
    """Drop volatile telemetry and private hand-off fields before comparison."""

    private_keys = {"answer", "answer_text", "text", "source_quote", "_domain_checkpoint"}

    def scrub(item: Any) -> Any:
        if isinstance(item, Mapping):
            return {
                str(key): scrub(child)
                for key, child in item.items()
                if str(key) not in private_keys and str(key) != "provider_telemetry"
            }
        if isinstance(item, (list, tuple)):
            return [scrub(child) for child in item]
        return item

    return scrub(deepcopy(dict(value)))


def _state_semantics(result: Mapping[str, Any]) -> dict[str, Any]:
    state = result["state"]
    return {
        "status": result["status"],
        "phase": state["phase"],
        "asked_question_ids": state["asked_question_ids"],
        "answered_question_ids": state["answered_question_ids"],
        "answered_answer_ids": state["answered_answer_ids"],
        "evidence_ledger": state["evidence_ledger"],
        "score_application_history": state["score_application_history"],
        "convergence_history": state["convergence_history"],
        "first_convergence": state["first_convergence"],
        "candidate_ranking": state["candidate_ranking"],
        "candidate_ledger": state["candidate_ledger"],
        "threshold_stop_latched": state["threshold_stop_latched"],
        "stop_reason": state["stop_reason"],
        "report": result["report"],
    }


class LangGraphParityTests(unittest.TestCase):
    def test_tool_replay_graph_matches_legacy_semantics(self) -> None:
        """The replay adapter uses the compiled graph's one-step boundaries."""

        for mode, scenario, expected_count, expected_reason in (
            ("full-replay", "steady_convergence", 24, "all_24_completed"),
            ("threshold-stop", "steady_convergence", 3, "score_threshold_reached"),
        ):
            with self.subTest(mode=mode):
                case = complete_case(f"r_graph_replay_{mode}")
                run_id = f"run_graph_replay_{mode}"
                _runtime, state, states = _drive_replay_graph(
                    case,
                    mode=mode,
                    scenario=scenario,
                    run_id=run_id,
                )
                policy = _policy(mode)
                legacy = ToolLoop(
                    QuestionBank.default(),
                    DeterministicSingleTurnToolCallingAdapter(scenario=scenario),
                    checkpoint_store=InMemoryCheckpointStore(),
                    policy=policy,
                    max_model_turns=128,
                    max_retries=0,
                ).run(case, run_id=run_id).to_dict()

                self.assertEqual(state["status"], "completed")
                # ``completed`` is currently a graph terminal marker; the
                # live step result does not synthesize a report until the
                # transport layer renders it.  Compare the durable domain
                # semantics here and leave report projection to its own
                # contract tests.
                semantic_keys = (
                    "asked_question_ids",
                    "answered_question_ids",
                    "answered_answer_ids",
                    "evidence_ledger",
                    "score_application_history",
                    "convergence_history",
                    "first_convergence",
                    "candidate_ranking",
                    "candidate_ledger",
                    "threshold_stop_latched",
                    "stop_reason",
                )
                graph_domain = state["result"]["state"]
                legacy_domain = legacy["state"]
                self.assertEqual(
                    {key: graph_domain[key] for key in semantic_keys},
                    {key: legacy_domain[key] for key in semantic_keys},
                )
                self.assertEqual(
                    len(state["result"]["state"]["answered_question_ids"]),
                    expected_count,
                )
                self.assertEqual(state["result"]["state"]["stop_reason"], expected_reason)
                self.assertGreaterEqual(len(states), expected_count)
                visited = {
                    event.get("message")
                    for item in states
                    for event in item.get("events", ())
                    if isinstance(event, Mapping)
                }
                self.assertTrue(
                    {
                        "ingest_answer",
                        "call_model",
                        "execute_transaction",
                        "persist_sanitized_state",
                    }
                    <= visited
                )

    def test_replay_answer_dispatch_reads_only_current_pending_question(self) -> None:
        case = complete_case("r_graph_replay_answer_scope")
        seen: list[str] = []

        class _AnswerProbe:
            def answer_for(self, question_id: str):
                seen.append(question_id)
                return case.answer_for(question_id)

        state = {
            "run_id": "run_graph_replay_answer_scope",
            "thread_id": "run_graph_replay_answer_scope",
            "request": {
                "operation": "tool_replay",
                "case": case.to_public_dict(include_text=True),
                "question_bank": QuestionBank.default().to_dict(),
                "adapter": "fake",
                "mode": "full-replay",
            },
            "result": {
                "state": {
                    "pending_question_ids": ["q07", "q08"],
                }
            },
        }
        probe = _AnswerProbe()
        dependencies = GraphNodeDependencies(
            runner=lambda runner_state: {
                "outcome": "answer_available",
                "status": "running",
                "_graph_private_answer": _replay_answer_submission(
                    runner_state,
                    probe,
                ),
            }
        )
        update = replay_answer(state, dependencies)
        submission = dependencies.peek_answer(state["thread_id"])

        self.assertEqual(seen, ["q07"])
        self.assertEqual(submission["question_id"], "q07")
        self.assertEqual(submission["answer"], "private synthetic answer q07")
        self.assertEqual(update["pending_answer_submission"], {
            key: value for key, value in submission.items() if key != "answer"
        })
        self.assertFalse(update["answer_ingested"])
        self.assertNotIn("private synthetic answer q07", json.dumps(update))
        self.assertNotIn("private synthetic answer q08", json.dumps(update))

    def test_replay_answer_text_and_digest_never_enter_checkpoint_history(self) -> None:
        request_case = complete_case("r_graph_replay_checkpoint_request")
        sentinel_case = AgentCase(
            respondent_id=request_case.respondent_id,
            questionnaire_version=request_case.questionnaire_version,
            answers=tuple(
                type(answer)(
                    answer_id=answer.answer_id,
                    question_id=answer.question_id,
                    text=f"replay-node-sentinel-{answer.question_id}-7f39b2",
                )
                for answer in request_case.answers
            ),
        )
        bank = QuestionBank.default()
        adapter = DeterministicSingleTurnToolCallingAdapter(
            scenario="steady_convergence"
        )
        run_id = "run_graph_replay_checkpoint_privacy"

        with patch(
            "socionics_agent.graph.replay._replay_components",
            return_value=(sentinel_case, bank, adapter, adapter.model_version),
        ):
            runtime, state, _states = _drive_replay_graph(
                request_case,
                mode="threshold-stop",
                scenario="steady_convergence",
                run_id=run_id,
            )

        self.assertEqual(state["status"], "completed")
        config = {"configurable": {"thread_id": run_id}}
        snapshots = list(runtime.graph.get_state_history(config))
        self.assertTrue(snapshots)
        for answer in sentinel_case.answers:
            digest = hashlib.sha256(answer.text.encode()).hexdigest()
            for snapshot in snapshots:
                rendered = json.dumps(snapshot.values, ensure_ascii=False, sort_keys=True)
                self.assertNotIn(answer.text, rendered)
                self.assertNotIn(digest, rendered)

    def test_replay_provider_sees_only_the_current_answer(self) -> None:
        case = complete_case("r_graph_replay_answer_privacy")

        class _RecordingAdapter:
            instances: list["_RecordingAdapter"] = []
            model_version = "replay-recording-adapter"
            synthetic = True

            def __init__(self, scenario: str = "steady_convergence") -> None:
                self.inner = DeterministicSingleTurnToolCallingAdapter(scenario=scenario)
                self.requests: list[dict[str, Any]] = []
                type(self).instances.append(self)

            def respond(self, request):
                self.requests.append(deepcopy(request.state_summary))
                return self.inner.respond(request)

        with patch(
            "socionics_agent.graph.replay.DeterministicSingleTurnToolCallingAdapter",
            _RecordingAdapter,
        ):
            _runtime, state, _states = _drive_replay_graph(
                case,
                mode="full-replay",
                scenario="steady_convergence",
                run_id="run_graph_replay_answer_privacy",
            )

        self.assertEqual(state["status"], "completed")
        requests = [
            request
            for adapter in _RecordingAdapter.instances
            for request in adapter.requests
        ]
        self.assertGreater(len(requests), 1)
        for request in requests:
            current = request.get("current_turn")
            current_question_id = (
                current.get("question_id")
                if isinstance(current, Mapping)
                else None
            )
            rendered = json.dumps(request, ensure_ascii=False)
            for answer in case.answers:
                if answer.question_id == current_question_id:
                    self.assertIn(answer.text, rendered)
                else:
                    self.assertNotIn(answer.text, rendered)

    def test_single_turn_full_replay_matches_legacy_semantics_for_all_scenarios(self) -> None:
        expected = {
            "steady_convergence": (24, "all_24_completed", 3, "IEE"),
            "ambiguous_no_convergence": (24, "insufficient_information", 0, "EIE"),
            "reversal_after_convergence": (24, "all_24_completed", 5, "ILI"),
        }
        for scenario, (question_count, stop_reason, score_count, leader) in expected.items():
            with self.subTest(scenario=scenario):
                case = complete_case(f"r_graph_parity_full_{scenario}")
                run_id = f"run_graph_parity_full_{scenario}"
                legacy = _legacy_result(
                    case, mode="full-replay", scenario=scenario, run_id=run_id
                )
                runtime, request = _graph_harness(
                    case, mode="full-replay", scenario=scenario, run_id=run_id
                )
                graph_state = runtime.invoke(request, thread_id=run_id)
                graph = graph_state["result"]

                self.assertEqual(_stable_result(graph), _stable_result(legacy))
                semantics = _state_semantics(graph)
                self.assertEqual(semantics, _state_semantics(legacy))
                self.assertEqual(len(graph["state"]["asked_question_ids"]), question_count)
                self.assertEqual(len(graph["state"]["answered_question_ids"]), question_count)
                self.assertEqual(
                    [turn["question_id"] for turn in graph["state"]["turn_history"]],
                    graph["state"]["asked_question_ids"],
                )
                self.assertEqual(graph["state"]["stop_reason"], stop_reason)
                self.assertEqual(
                    len(graph["state"]["score_application_history"]), score_count
                )
                self.assertEqual(graph["state"]["candidate_ranking"][0], leader)
                self.assertEqual(graph["state"]["phase"], "completed")
                self.assertEqual(graph["report"]["stop_reason"], stop_reason)

    def test_threshold_stop_matches_legacy_and_preserves_reversal_boundary(self) -> None:
        expected = {
            "steady_convergence": (3, "score_threshold_reached", True, 3),
            # A later leader reversal invalidates convergence; it must not
            # latch the threshold policy or stop the questionnaire early.
            "reversal_after_convergence": (24, "all_24_completed", False, 5),
            "ambiguous_no_convergence": (24, "insufficient_information", False, 0),
        }
        for scenario, (question_count, stop_reason, latched, score_count) in expected.items():
            with self.subTest(scenario=scenario):
                case = complete_case(f"r_graph_parity_threshold_{scenario}")
                run_id = f"run_graph_parity_threshold_{scenario}"
                legacy = _legacy_result(
                    case, mode="threshold-stop", scenario=scenario, run_id=run_id
                )
                runtime, request = _graph_harness(
                    case, mode="threshold-stop", scenario=scenario, run_id=run_id
                )
                graph = runtime.invoke(request, thread_id=run_id)["result"]

                self.assertEqual(_stable_result(graph), _stable_result(legacy))
                self.assertEqual(_state_semantics(graph), _state_semantics(legacy))
                self.assertEqual(len(graph["state"]["answered_question_ids"]), question_count)
                self.assertEqual(
                    [turn["question_id"] for turn in graph["state"]["turn_history"]],
                    graph["state"]["asked_question_ids"],
                )
                self.assertEqual(graph["state"]["stop_reason"], stop_reason)
                self.assertEqual(graph["state"]["threshold_stop_latched"], latched)
                self.assertEqual(
                    len(graph["state"]["score_application_history"]), score_count
                )

    def test_graph_safe_views_never_expose_respondent_text(self) -> None:
        case = complete_case("r_graph_parity_privacy")
        run_id = "run_graph_parity_privacy"
        runtime, request = _graph_harness(
            case,
            mode="full-replay",
            scenario="reversal_after_convergence",
            run_id=run_id,
        )
        state = runtime.invoke(request, thread_id=run_id)
        raw_answer = "private synthetic answer"
        legacy = _legacy_result(
            case,
            mode="full-replay",
            scenario="reversal_after_convergence",
            run_id=f"{run_id}_legacy",
        )
        self.assertNotIn(raw_answer, json.dumps(legacy, ensure_ascii=False))

        # ``request`` is explicitly private operational graph state.  These
        # are the transport/result/checkpoint projections allowed to callers.
        safe_views = (state["result"], state["events"], state["domain_checkpoint"])
        for view in safe_views:
            self.assertNotIn(raw_answer, json.dumps(view, ensure_ascii=False))
        self.assertIn("[redacted]", json.dumps(state["domain_checkpoint"]))
        self.assertTrue(
            all(
                set(event) <= {"kind", "phase", "status", "message", "error_code"}
                for event in state["events"]
            )
        )

    def test_live_graph_threads_are_isolated_and_resume_only_changes_one_thread(self) -> None:
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        request_a = {
            "operation": "live_assessment",
            "respondent_id": "respondent_graph_thread_a",
            "adapter": "fake",
            "mode": "threshold-stop",
        }
        request_b = {
            "operation": "live_assessment",
            "respondent_id": "respondent_graph_thread_b",
            "adapter": "fake",
            "mode": "threshold-stop",
        }
        first_a = runtime.invoke(request_a, thread_id="run_graph_thread_a")
        first_b = runtime.invoke(request_b, thread_id="run_graph_thread_b")
        self.assertEqual(first_a["result"]["state"]["pending_question_ids"], ["q01"])
        self.assertEqual(first_b["result"]["state"]["pending_question_ids"], ["q01"])

        answer_a = "private answer only for graph thread a"
        resumed_a = runtime.resume(answer_a, thread_id="run_graph_thread_a")
        saved_b = runtime.state(thread_id="run_graph_thread_b")

        self.assertEqual(resumed_a["result"]["state"]["answered_question_ids"], ["q01"])
        self.assertEqual(resumed_a["result"]["state"]["pending_question_ids"], ["q02"])
        self.assertEqual(saved_b["result"]["state"]["answered_question_ids"], [])
        self.assertEqual(saved_b["result"]["state"]["pending_question_ids"], ["q01"])
        self.assertNotIn(answer_a, json.dumps(resumed_a["result"], ensure_ascii=False))
        self.assertNotIn(answer_a, json.dumps(resumed_a["domain_checkpoint"], ensure_ascii=False))
        self.assertNotIn(answer_a, json.dumps(saved_b, ensure_ascii=False))
        self.assertNotEqual(resumed_a["thread_id"], saved_b["thread_id"])

    def test_completed_graph_resume_is_idempotent_and_does_not_duplicate_history(self) -> None:
        case = complete_case("r_graph_parity_idempotent")
        run_id = "run_graph_parity_idempotent"
        runtime, request = _graph_harness(
            case, mode="threshold-stop", scenario="steady_convergence", run_id=run_id
        )
        first = runtime.invoke(request, thread_id=run_id)
        repeated = runtime.invoke(request, thread_id=run_id, resume=True)

        first_result = first["result"]
        repeated_result = repeated["result"]
        self.assertEqual(_stable_result(repeated_result)["state"], _stable_result(first_result)["state"])
        self.assertEqual(repeated_result["report"], first_result["report"])
        self.assertEqual(
            len(repeated_result["state"]["evidence_ledger"]),
            len(first_result["state"]["evidence_ledger"]),
        )
        self.assertEqual(
            len(repeated_result["state"]["score_application_history"]),
            len(first_result["state"]["score_application_history"]),
        )
        self.assertEqual(
            len(repeated_result["state"]["tool_call_log"]),
            len(first_result["state"]["tool_call_log"]),
        )

    def test_behavior_identity_mismatch_fails_before_graph_resume(self) -> None:
        run_id = "run_graph_identity_parity"
        request = {
            "operation": "live_assessment",
            "respondent_id": "respondent_graph_identity",
            "adapter": "fake",
            "mode": "threshold-stop",
            "scenario": "steady_convergence",
        }
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        identity = live_graph_identity(request, run_id=run_id)
        initial = runtime.invoke(request, thread_id=run_id, identity=identity)
        self.assertEqual(initial["status"], "paused")

        changed_request = {**request, "scenario": "ambiguous_no_convergence"}
        changed_identity = live_graph_identity(changed_request, run_id=run_id)
        self.assertNotEqual(identity.digest, changed_identity.digest)
        with self.assertRaisesRegex(GraphRuntimeError, "identity mismatch"):
            runtime.invoke(
                changed_request,
                thread_id=run_id,
                identity=changed_identity,
                resume=True,
            )

        unchanged = runtime.state(thread_id=run_id, identity=identity)
        self.assertEqual(unchanged["result"]["state"]["answered_question_ids"], [])
        self.assertEqual(unchanged["result"]["state"]["pending_question_ids"], ["q01"])


if __name__ == "__main__":
    unittest.main()
