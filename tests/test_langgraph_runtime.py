from __future__ import annotations

import asyncio
import hashlib
import json
import unittest
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from socionics_agent.graph import (
    GRAPH_SCHEMA_VERSION,
    GraphIdentity,
    GraphRuntime,
    GraphRuntimeError,
    open_sqlite_checkpointer,
)
from socionics_agent.graph.runtime import open_async_sqlite_checkpointer
from socionics_agent.graph.app import graph as server_graph
from socionics_agent.graph.live import run_live_assessment
from socionics_agent.graph.replay import run_replay_assessment
from socionics_agent.graph.transport import (
    discard_replay_case_handoff,
    REPLAY_CASE_TOKEN_PREFIX,
)
from socionics_agent.schemas import QuestionBank
from tests.helpers import complete_case
from socionics_agent.cli import main as cli_main


def _identity(run_id: str, *, policy_digest: str = "policy-digest") -> GraphIdentity:
    return GraphIdentity(
        run_id=run_id,
        respondent_id="respondent_graph_test",
        protocol_version="protocol.v1",
        question_bank_version="questions.v1",
        question_bank_digest="questions-digest",
        model_version="fake-model",
        policy_name="test-policy",
        policy_version="1",
        policy_digest=policy_digest,
        tool_schema_digest="tools-digest",
    )


class LangGraphRuntimeTests(unittest.TestCase):
    @staticmethod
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

    def test_compiled_graph_has_explicit_terminal_topology(self) -> None:
        runtime = GraphRuntime(
            lambda state: {
                "status": "completed",
                "state": {"phase": "completed"},
                "request_seen": bool(state.get("request")),
            },
            checkpointer=MemorySaver(),
        )
        nodes = set(runtime.graph.get_graph().nodes)
        self.assertTrue({"__start__", "bootstrap_and_validate", "prepare_action", "completed", "await_answer", "replay_answer", "failed"} <= nodes)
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
            }.isdisjoint(nodes)
        )
        state = runtime.invoke({"synthetic": True}, thread_id="run_langgraph_topology")
        self.assertEqual(state["graph_schema_version"], GRAPH_SCHEMA_VERSION)
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["result"]["request_seen"], True)

    def test_checkpoint_is_thread_scoped_and_stream_is_safe(self) -> None:
        saver = MemorySaver()
        runtime = GraphRuntime(
            lambda state: {
                "status": "paused" if state.get("request", {}).get("pause") else "completed",
                "state": {"phase": "awaiting_answers" if state.get("request", {}).get("pause") else "completed"},
            },
            checkpointer=saver,
        )
        paused = runtime.invoke({"pause": True}, thread_id="run_langgraph_a")
        completed = runtime.invoke({"pause": False}, thread_id="run_langgraph_b")
        self.assertEqual(paused["status"], "paused")
        self.assertEqual(completed["status"], "completed")
        self.assertNotEqual(paused["thread_id"], completed["thread_id"])
        events = list(runtime.stream({}, thread_id="run_langgraph_c"))
        self.assertTrue(events)
        self.assertTrue(all(set(event) <= {"kind", "phase", "status", "message", "error_code"} for event in events))

    def test_invalid_thread_id_fails_before_graph_execution(self) -> None:
        runtime = GraphRuntime(lambda state: {"status": "completed"}, checkpointer=MemorySaver())
        with self.assertRaises(GraphRuntimeError):
            runtime.invoke({}, thread_id="")

    def test_async_invoke_calls_compiled_graph_once(self) -> None:
        async def scenario() -> None:
            runtime = GraphRuntime(
                lambda state: {"status": "completed"},
                checkpointer=MemorySaver(),
            )
            with patch.object(
                runtime.graph,
                "ainvoke",
                new_callable=AsyncMock,
                wraps=runtime.graph.ainvoke,
            ) as graph_ainvoke:
                result = await runtime.ainvoke(
                    {}, thread_id="run_async_single_invoke"
                )

            self.assertEqual(result["status"], "completed")
            graph_ainvoke.assert_awaited_once()

        asyncio.run(scenario())

    def test_stream_rejects_identity_run_id_mismatch(self) -> None:
        runtime = GraphRuntime(lambda state: {"status": "completed"}, checkpointer=MemorySaver())
        with self.assertRaisesRegex(GraphRuntimeError, "graph identity run_id mismatch"):
            list(
                runtime.stream(
                    {},
                    thread_id="run_stream_identity",
                    identity=_identity("different_stream_identity"),
                )
            )

    def test_fresh_replay_tokens_are_cleaned_up_on_preinvoke_failures(self) -> None:
        case = complete_case("respondent_replay_cleanup")
        runtime = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver())
        request = self._replay_request(case, "run_replay_cleanup")

        with patch(
            "socionics_agent.graph.runtime.discard_replay_case_handoff",
            wraps=discard_replay_case_handoff,
        ) as discard:
            with self.assertRaisesRegex(GraphRuntimeError, "run_id mismatch"):
                runtime.invoke(
                    request,
                    thread_id="run_replay_cleanup",
                    identity=_identity("different_replay_cleanup"),
                )
            discard.assert_called_once()

        with patch(
            "socionics_agent.graph.runtime.discard_replay_case_handoff",
            wraps=discard_replay_case_handoff,
        ) as discard:
            with self.assertRaisesRegex(GraphRuntimeError, "thread not found"):
                runtime.invoke(
                    request,
                    thread_id="run_replay_cleanup_missing",
                    resume=True,
                )
            discard.assert_called_once()

    def test_replay_stream_close_discards_fresh_token(self) -> None:
        case = complete_case("respondent_replay_stream_close")
        request = self._replay_request(case, "run_replay_stream_close")
        runtime = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver())
        with patch(
            "socionics_agent.graph.runtime.discard_replay_case_handoff",
            wraps=discard_replay_case_handoff,
        ) as discard:
            events = runtime.stream(request, thread_id="run_replay_stream_close")
            next(events)
            events.close()
            discard.assert_called_once()

    def test_async_replay_cleanup_covers_identity_and_stream_close(self) -> None:
        async def scenario() -> None:
            case = complete_case("respondent_async_replay_cleanup")
            request = self._replay_request(case, "run_async_replay_cleanup")
            runtime = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver())
            with patch(
                "socionics_agent.graph.runtime.discard_replay_case_handoff",
                wraps=discard_replay_case_handoff,
            ) as discard:
                with self.assertRaisesRegex(GraphRuntimeError, "run_id mismatch"):
                    await runtime.ainvoke(
                        request,
                        thread_id="run_async_replay_cleanup",
                        identity=_identity("different_async_replay_cleanup"),
                    )
                discard.assert_called_once()

            runtime = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver())
            with patch(
                "socionics_agent.graph.runtime.discard_replay_case_handoff",
                wraps=discard_replay_case_handoff,
            ) as discard:
                events = runtime.astream(
                    request,
                    thread_id="run_async_replay_stream_close",
                )
                await events.__anext__()
                await events.aclose()
                discard.assert_called_once()

        asyncio.run(scenario())

    def test_replay_token_is_cleaned_when_resume_update_fails(self) -> None:
        def runner(_state):
            return {
                "status": "paused",
                "state": {"phase": "awaiting_answers", "pending_question_ids": []},
            }

        thread_id = "run_replay_update_cleanup"
        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        runtime.invoke({}, thread_id=thread_id)
        request = self._replay_request(
            complete_case("respondent_replay_update_cleanup"), thread_id
        )
        with patch.object(runtime.graph, "update_state", side_effect=RuntimeError("boom")):
            with patch(
                "socionics_agent.graph.runtime.discard_replay_case_handoff",
                wraps=discard_replay_case_handoff,
            ) as discard:
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    runtime.invoke(request, thread_id=thread_id, resume=True)
                discard.assert_called_once()

    def test_replay_token_is_cleaned_on_saved_identity_mismatch(self) -> None:
        thread_id = "run_replay_saved_identity_cleanup"
        runtime = GraphRuntime(
            lambda _state: {
                "status": "paused",
                "state": {"phase": "awaiting_answers", "pending_question_ids": ["q01"]},
            },
            checkpointer=MemorySaver(),
        )
        runtime.invoke({}, thread_id=thread_id, identity=_identity(thread_id))
        request = self._replay_request(
            complete_case("respondent_replay_saved_identity_cleanup"), thread_id
        )
        with patch(
            "socionics_agent.graph.runtime.discard_replay_case_handoff",
            wraps=discard_replay_case_handoff,
        ) as discard:
            with self.assertRaisesRegex(GraphRuntimeError, "identity mismatch"):
                runtime.invoke(
                    request,
                    thread_id=thread_id,
                    identity=_identity(thread_id, policy_digest="changed"),
                    resume=True,
                )
            discard.assert_called_once()

    def test_runner_failure_after_resume_does_not_checkpoint_answer(self) -> None:
        def runner(state):
            if state.get("request", {}).get("answer") is not None:
                raise RuntimeError("synthetic failure")
            return {"status": "paused", "state": {"phase": "awaiting_answers", "pending_question_ids": ["q01"]}}

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        runtime.invoke({}, thread_id="run_failure_privacy")
        failed = runtime.resume("private failed answer", thread_id="run_failure_privacy")
        self.assertEqual(failed["status"], "failed")
        self.assertNotIn("private failed answer", str(failed))
        self.assertNotIn(
            "private failed answer",
            str(runtime.graph.get_state({"configurable": {"thread_id": "run_failure_privacy"}}).values),
        )

    def test_resume_fails_closed_when_behavior_identity_changes(self) -> None:
        runtime = GraphRuntime(
            lambda state: {"status": "paused", "state": {"phase": "awaiting_answers"}},
            checkpointer=MemorySaver(),
        )
        runtime.invoke({}, thread_id="run_identity", identity=_identity("run_identity"))
        with self.assertRaisesRegex(GraphRuntimeError, "identity mismatch"):
            runtime.invoke(
                {},
                thread_id="run_identity",
                identity=_identity("run_identity", policy_digest="changed"),
                resume=True,
            )
        with self.assertRaisesRegex(GraphRuntimeError, "already exists"):
            runtime.invoke({}, thread_id="run_identity", identity=_identity("run_identity"))

    def test_sqlite_checkpointer_restores_thread_in_new_runtime(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "graph.sqlite"
            with open_sqlite_checkpointer(path) as saver:
                first = GraphRuntime(
                    lambda state: {"status": "paused", "state": {"phase": "awaiting_answers"}},
                    checkpointer=saver,
                )
                first.invoke({}, thread_id="run_sqlite", identity=_identity("run_sqlite"))
            with open_sqlite_checkpointer(path) as saver:
                resumed = GraphRuntime(
                    lambda state: {"status": "completed", "state": {"phase": "completed"}},
                    checkpointer=saver,
                ).invoke({}, thread_id="run_sqlite", identity=_identity("run_sqlite"), resume=True)
            self.assertEqual(resumed["status"], "completed")

    def test_async_sqlite_runtime_resume_uses_async_state_apis(self) -> None:
        async def scenario() -> None:
            with TemporaryDirectory() as directory:
                path = Path(directory) / "graph.sqlite"
                async with open_async_sqlite_checkpointer(path) as saver:
                    calls: list[dict[str, object]] = []

                    def runner(state):
                        calls.append(dict(state))
                        answer = state.get("request", {}).get("answer")
                        return {
                            "status": "paused" if answer is None else "completed",
                            "state": {
                                "phase": "awaiting_answers" if answer is None else "completed",
                                "pending_question_ids": ["q01"] if answer is None else [],
                                "answered_question_ids": [] if answer is None else ["q01"],
                            },
                        }

                    runtime = GraphRuntime(runner, checkpointer=saver)
                    identity = _identity("run_async_runtime")
                    first = await runtime.ainvoke(
                        {}, thread_id="run_async_runtime", identity=identity
                    )
                    self.assertEqual(first["status"], "paused")
                    answer = "private async runtime answer"
                    second = await runtime.aresume(
                        answer,
                        thread_id="run_async_runtime",
                        identity=identity,
                    )
                    self.assertEqual(second["status"], "completed")
                    saved = await runtime.astate(
                        thread_id="run_async_runtime", identity=identity
                    )
                    self.assertNotIn(answer, str(saved))
                    answer_digest = hashlib.sha256(answer.encode()).hexdigest()
                    self.assertNotIn(answer_digest, str(saved))
                    self.assertNotIn(answer, path.read_bytes().decode("utf-8", errors="ignore"))
                    self.assertNotIn(answer_digest, path.read_bytes().decode("utf-8", errors="ignore"))
                    # The provider boundary received a transient value, while
                    # no raw answer entered the durable graph state.
                    self.assertTrue(calls)

        asyncio.run(scenario())

    def test_runtime_submission_id_conflict_is_question_bound(self) -> None:
        def runner(state):
            answer = state.get("request", {}).get("answer")
            return {
                "status": "paused",
                "state": {
                    "phase": "awaiting_answers",
                    "pending_question_ids": ["q02"] if answer else ["q01"],
                    "answered_question_ids": ["q01"] if answer else [],
                },
            }

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        runtime.invoke({}, thread_id="run_submission_conflict")
        submission = {
            "schema_version": "a1-answer-submission.v1",
            "question_id": "q01",
            "submission_id": "submission-runtime-conflict",
            "answer": "first answer",
        }
        runtime.resume(submission, thread_id="run_submission_conflict")
        conflict = dict(submission)
        conflict["question_id"] = "q02"
        with self.assertRaisesRegex(GraphRuntimeError, "submission_id_conflict"):
            runtime.resume(conflict, thread_id="run_submission_conflict")

    def test_agent_server_export_runs_real_deterministic_replay(self) -> None:
        case = complete_case("respondent_server_graph")
        case_payload = {
            "respondent_id": case.respondent_id,
            "questionnaire_version": case.questionnaire_version,
            "answers": [answer.to_public_dict(include_text=True) for answer in case.answers],
        }
        state = server_graph.invoke({
            "thread_id": "run_server_graph",
            "run_id": "run_server_graph",
            "request": {
                "operation": "single_turn_replay",
                "run_id": "run_server_graph",
                "mode": "threshold-stop",
                "case": case_payload,
            },
        })
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["result"]["status"], "completed")
        self.assertNotIn("private synthetic answer", str(state["result"]))

    def test_agent_server_runner_uses_compiled_replay_runner(self) -> None:
        from pathlib import Path
        source = Path(__file__).parents[1].joinpath("socionics_agent", "graph", "app.py").read_text(encoding="utf-8")
        self.assertNotIn("ToolLoop", source)
        self.assertIn("run_replay_assessment(state)", source)

    def test_tool_replay_cli_uses_langgraph_sqlite_checkpoint(self) -> None:
        case = complete_case("respondent_graph_tool_replay")
        with TemporaryDirectory() as directory:
            root = Path(directory)
            visible = root / "visible.jsonl"
            visible.write_text(
                json.dumps(case.to_public_dict(include_text=True)) + "\n",
                encoding="utf-8",
            )
            checkpoint_dir = root / "checkpoints"
            with patch("sys.stdout", new_callable=StringIO):
                code = cli_main([
                    "tool-replay",
                    str(visible),
                    "--adapter", "fake",
                    "--checkpoint-dir", str(checkpoint_dir),
                ])
            self.assertEqual(code, 0)
            self.assertTrue((checkpoint_dir / "langgraph.sqlite").exists())
            self.assertFalse(list(checkpoint_dir.glob("*.checkpoint.json")))

    def test_replay_case_is_opaque_in_memory_checkpoint_history(self) -> None:
        case = complete_case("respondent_replay_memory_privacy")
        run_id = "run_replay_memory_privacy"
        runtime = GraphRuntime(run_replay_assessment, checkpointer=MemorySaver())
        result = runtime.invoke(self._replay_request(case, run_id), thread_id=run_id)
        self.assertEqual(result["status"], "completed")
        request = result.get("request", {})
        self.assertTrue(isinstance(request, dict))
        self.assertTrue(str(request.get("case_token", "")).startswith(REPLAY_CASE_TOKEN_PREFIX))
        self.assertTrue(
            all("text" not in answer for answer in request.get("case", {}).get("answers", []))
        )
        snapshots = list(
            runtime.graph.get_state_history(
                {"configurable": {"thread_id": run_id}}
            )
        )
        self.assertTrue(snapshots)
        for answer in case.answers:
            digest = hashlib.sha256(answer.text.encode("utf-8")).hexdigest()
            for snapshot in snapshots:
                rendered = json.dumps(
                    snapshot.values, ensure_ascii=False, sort_keys=True
                )
                self.assertNotIn(answer.text, rendered)
                self.assertNotIn(digest, rendered)

    def test_replay_case_is_opaque_in_sqlite_bytes_and_history(self) -> None:
        case = complete_case("respondent_replay_sqlite_privacy")
        run_id = "run_replay_sqlite_privacy"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "graph.sqlite"
            with open_sqlite_checkpointer(path) as saver:
                runtime = GraphRuntime(run_replay_assessment, checkpointer=saver)
                result = runtime.invoke(
                    self._replay_request(case, run_id), thread_id=run_id
                )
                self.assertEqual(result["status"], "completed")
                snapshots = list(
                    runtime.graph.get_state_history(
                        {"configurable": {"thread_id": run_id}}
                    )
                )
                self.assertTrue(snapshots)
                raw_sqlite = path.read_bytes()
                for answer in case.answers:
                    digest = hashlib.sha256(answer.text.encode("utf-8")).hexdigest()
                    self.assertNotIn(answer.text.encode("utf-8"), raw_sqlite)
                    self.assertNotIn(digest.encode("ascii"), raw_sqlite)
                    for snapshot in snapshots:
                        rendered = json.dumps(
                            snapshot.values, ensure_ascii=False, sort_keys=True
                        )
                        self.assertNotIn(answer.text, rendered)
                        self.assertNotIn(digest, rendered)

    def test_missing_replay_case_token_fails_closed_before_graph_execution(self) -> None:
        case = complete_case("respondent_replay_missing_token")
        request = self._replay_request(case, "run_replay_missing_token")
        request["case"] = case.to_public_dict(include_text=False)
        request["case_token"] = "replay_missing_or_expired"
        calls: list[object] = []
        runtime = GraphRuntime(
            lambda state: calls.append(state) or {"status": "completed"},
            checkpointer=MemorySaver(),
        )
        with self.assertRaisesRegex(GraphRuntimeError, "replay_case_handoff_unavailable"):
            runtime.invoke(request, thread_id="run_replay_missing_token")
        self.assertEqual(calls, [])

    def test_single_turn_check_uses_compiled_graph_facade(self) -> None:
        source = Path(__file__).parents[1].joinpath("socionics_agent", "cli.py").read_text(encoding="utf-8")
        start = 'if args.command in {"single-turn-check", "single-turn-replay", "turn-check"}:'
        segment = source.split(start, 1)[1].split('if args.command == "freeze":', 1)[0]
        self.assertNotIn("ToolLoop(", segment)
        helper = source.split("def _run_deterministic_graph", 1)[1].split("def _print_scoring_summary", 1)[0]
        self.assertIn("GraphRuntime(", helper)
        self.assertIn("run_replay_assessment", helper)
        for command_start, command_end, helper_name in (
            ('if args.command in {"tool-check", "tools-check"}:', 'if args.command == "shadow-check":', "_run_legacy_tool_check"),
            ('if args.command == "scoring-check":', start, "_run_legacy_scoring_check"),
        ):
            legacy_segment = source.split(command_start, 1)[1].split(command_end, 1)[0]
            self.assertNotIn("ToolLoop(", legacy_segment)
            self.assertIn(helper_name, legacy_segment)

    def test_live_graph_pauses_and_resumes_from_graph_owned_checkpoint(self) -> None:
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        request = {
            "operation": "live_assessment",
            "respondent_id": "respondent_live_graph",
            "adapter": "fake",
            "mode": "threshold-stop",
        }
        first = runtime.invoke(request, thread_id="run_live_graph")
        self.assertEqual(first["status"], "paused")
        self.assertEqual(first["result"]["state"]["pending_question_ids"], ["q01"])
        self.assertIn("domain_checkpoint", first)
        second = runtime.resume("synthetic live answer", thread_id="run_live_graph")
        self.assertEqual(second["status"], "paused")
        self.assertEqual(second["result"]["state"]["answered_question_ids"], ["q01"])
        self.assertEqual(second["result"]["state"]["pending_question_ids"], ["q02"])
        self.assertNotIn("synthetic live answer", str(second["result"]))
        self.assertNotIn("synthetic live answer", str(second["domain_checkpoint"]))
        self.assertIn("[redacted]", str(second["domain_checkpoint"]))

    def test_graph_interactive_cli_pauses_and_resumes_sqlite_thread(self) -> None:
        with TemporaryDirectory() as directory:
            args = [
                "graph-interactive", "--adapter", "fake",
                "--respondent-id", "respondent_graph_cli",
                "--checkpoint-dir", directory,
            ]
            with patch("sys.stdin", StringIO(":pause\n")), patch("sys.stderr", new_callable=StringIO):
                self.assertEqual(cli_main(args), 2)
            self.assertTrue((Path(directory) / "langgraph.sqlite").exists())
            with patch("sys.stdin", StringIO("synthetic answer\n:submit\n:pause\n")), patch("sys.stderr", new_callable=StringIO):
                self.assertEqual(cli_main([*args, "--resume"]), 2)

    def test_graph_interactive_resume_rejects_behavior_change(self) -> None:
        with TemporaryDirectory() as directory:
            args = [
                "interactive", "--adapter", "fake",
                "--respondent-id", "respondent_graph_identity_cli",
                "--checkpoint-dir", directory,
            ]
            with patch("sys.stdin", StringIO(":pause\n")), patch(
                "sys.stderr", new_callable=StringIO
            ):
                self.assertEqual(cli_main(args), 2)
            stderr = StringIO()
            with patch("sys.stderr", stderr):
                self.assertEqual(
                    cli_main([*args, "--resume", "--scenario", "ambiguous_no_convergence"]),
                    4,
                )
            self.assertIn("graph identity mismatch", stderr.getvalue())

    def test_live_graph_can_rewind_and_replace_previous_answer(self) -> None:
        runtime = GraphRuntime(run_live_assessment, checkpointer=MemorySaver())
        request = {
            "operation": "live_assessment",
            "respondent_id": "respondent_graph_back",
            "adapter": "fake",
            "mode": "threshold-stop",
        }
        runtime.invoke(request, thread_id="run_graph_back")
        second_question = runtime.resume("first answer", thread_id="run_graph_back")
        self.assertEqual(second_question["result"]["state"]["pending_question_ids"], ["q02"])
        rewound = runtime.rewind_previous_answer(thread_id="run_graph_back")
        self.assertEqual(rewound["result"]["state"]["pending_question_ids"], ["q01"])
        self.assertEqual(rewound["result"]["state"]["answered_question_ids"], [])
        replaced = runtime.resume("replacement answer", thread_id="run_graph_back")
        self.assertEqual(replaced["result"]["state"]["pending_question_ids"], ["q02"])
        self.assertNotIn("replacement answer", str(replaced))

    def test_rewind_requires_saved_identity_when_checkpoint_is_identity_bound(self) -> None:
        def runner(state):
            answer = state.get("request", {}).get("answer")
            return {
                "status": "paused",
                "state": {
                    "phase": "awaiting_answers",
                    "pending_question_ids": ["q02"] if answer else ["q01"],
                    "answered_question_ids": ["q01"] if answer else [],
                },
            }

        runtime = GraphRuntime(runner, checkpointer=MemorySaver())
        identity = _identity("run_rewind_identity")
        runtime.invoke({}, thread_id="run_rewind_identity", identity=identity)
        runtime.resume(
            "first answer", thread_id="run_rewind_identity", identity=identity
        )
        with self.assertRaisesRegex(GraphRuntimeError, "graph identity required"):
            runtime.rewind_previous_answer(thread_id="run_rewind_identity")


if __name__ == "__main__":
    unittest.main()
