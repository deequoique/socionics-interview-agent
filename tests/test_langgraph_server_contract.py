from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from socionics_agent.graph.app import (
    GraphServerValidationError,
    _canonical_initial_state,
    _prepare_server_resume,
    _validated_graph,
    graph as server_graph,
    server_graph_identity,
)
from socionics_agent.graph.builder import build_graph
from socionics_agent.graph.state import ANSWER_SUBMISSION_SCHEMA_VERSION
from socionics_agent.graph.transport import (
    discard_answer_handoff,
    discard_replay_case_handoff,
    has_replay_case_handoff,
    prepare_replay_request,
)
from socionics_agent.schemas import QuestionBank
from tests.helpers import complete_case


def _live_request(run_id: str = "server_contract_run") -> dict[str, object]:
    return {
        "operation": "live_assessment",
        "run_id": run_id,
        "respondent_id": "server_contract_respondent",
        "adapter": "fake",
        "mode": "threshold-stop",
    }


def _input_for(request: dict[str, object], *, thread_id: str, identity=None) -> dict[str, object]:
    run_id = str(request["run_id"])
    value: dict[str, object] = {
        "thread_id": thread_id,
        "run_id": run_id,
        "request": request,
    }
    if identity is not None:
        value["identity"] = identity
        value["identity_digest"] = identity["digest"] if "digest" in identity else None
    return value


class LangGraphServerContractTests(unittest.TestCase):
    def test_canonical_initial_state_cleans_only_fresh_replay_token(self) -> None:
        thread_id = "server_replay_cleanup_thread"
        case = complete_case("respondent_server_replay_cleanup")
        request = {
            "operation": "tool_replay",
            "run_id": thread_id,
            "mode": "threshold-stop",
            "adapter": "fake",
            "case": case.to_public_dict(include_text=True),
            "question_bank": QuestionBank.default().to_dict(),
        }
        bad_identity = server_graph_identity(request, run_id=thread_id).to_dict()
        bad_identity["model_version"] = "mismatched-model"
        state = {
            "thread_id": thread_id,
            "run_id": thread_id,
            "identity": bad_identity,
            "request": request,
        }
        with patch(
            "socionics_agent.graph.app.discard_replay_case_handoff",
            wraps=discard_replay_case_handoff,
        ) as discard:
            with self.assertRaisesRegex(GraphServerValidationError, "identity mismatch"):
                _canonical_initial_state(
                    state,
                    request,
                    None,
                    thread_id=thread_id,
                    saved=None,
                )
            discard.assert_called_once()

        saved_request = prepare_replay_request(request, thread_id)
        saved_token = str(saved_request["case_token"])
        self.assertTrue(has_replay_case_handoff(thread_id, saved_token))
        saved_state = dict(state)
        saved_state["request"] = saved_request
        with patch(
            "socionics_agent.graph.app.discard_replay_case_handoff",
            wraps=discard_replay_case_handoff,
        ) as discard:
            with self.assertRaisesRegex(GraphServerValidationError, "identity mismatch"):
                _canonical_initial_state(
                    saved_state,
                    saved_request,
                    None,
                    thread_id=thread_id,
                    saved=saved_state,
                )
            discard.assert_not_called()
        self.assertTrue(has_replay_case_handoff(thread_id, saved_token))
        discard_replay_case_handoff(saved_token, thread_id=thread_id)

    def test_initial_mapping_is_allowlisted_and_existing_thread_is_not_overwritten(self) -> None:
        calls: list[dict[str, object]] = []
        request = _live_request("server_allowlist_run")

        def runner(state):
            calls.append(dict(state))
            return {"status": "completed", "state": {"phase": "completed"}}

        checked = _validated_graph(build_graph(runner)).copy(
            update={"checkpointer": MemorySaver()}
        )
        config = {"configurable": {"thread_id": "server_allowlist_thread"}}
        initial = {
            "thread_id": "server_allowlist_thread",
            "run_id": request["run_id"],
            "request": request,
            # These are GraphState fields, not caller request fields.  They
            # must never reach the compiled graph as initial state.
            "status": "failed",
            "result": {"answer": "must not enter state"},
            "events": [{"message": "injected"}],
            "domain_checkpoint": {"answer": "must not enter state"},
        }
        first = checked.invoke(initial, config=config)
        self.assertEqual(first["status"], "completed")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("result", calls[0])
        self.assertNotEqual(calls[0].get("events"), initial["events"])
        self.assertNotIn("must not enter state", str(calls[0]))
        saved_before = dict(checked.get_state(config).values)

        malicious = dict(initial)
        malicious["status"] = "completed"
        malicious["result"] = {"state": {"phase": "completed"}, "answer": "overwrite"}
        with self.assertRaisesRegex(
            GraphServerValidationError, "graph thread already exists"
        ):
            checked.invoke(malicious, config=config)
        saved_after = dict(checked.get_state(config).values)
        self.assertEqual(saved_after, saved_before)
        self.assertEqual(len(calls), 1)

    def test_initial_server_input_derives_complete_identity(self) -> None:
        request = _live_request()
        identity = server_graph_identity(request, run_id=str(request["run_id"]))
        calls: list[dict[str, object]] = []

        def runner(state):
            calls.append(dict(state))
            return {"status": "completed", "state": {"phase": "completed"}}

        checked = _validated_graph(build_graph(runner))
        result = checked.invoke(
            {
                "thread_id": "server_contract_thread",
                "run_id": request["run_id"],
                "request": request,
            }
        )
        self.assertEqual(result["identity"], identity.to_dict())
        self.assertEqual(result["identity_digest"], identity.digest)
        self.assertTrue(calls)

    def test_identity_mismatch_fails_before_runner_for_all_behavior_fields(self) -> None:
        request = _live_request("server_identity_fields")
        expected = server_graph_identity(request, run_id=str(request["run_id"]))
        base = expected.to_dict()
        for field in (
            "model_version",
            "policy_name",
            "policy_version",
            "policy_digest",
            "tool_schema_digest",
            "question_bank_version",
            "question_bank_digest",
            "protocol_version",
        ):
            calls: list[object] = []

            def runner(state):
                calls.append(state)
                return {"status": "completed", "state": {"phase": "completed"}}

            checked = _validated_graph(build_graph(runner))
            candidate = dict(base)
            candidate[field] = f"changed-{field}"
            with self.assertRaisesRegex(GraphServerValidationError, "graph identity mismatch"):
                checked.invoke(
                    {
                        "thread_id": f"server_identity_{field}",
                        "run_id": request["run_id"],
                        "request": request,
                        "identity": candidate,
                        "identity_digest": expected.digest,
                    }
                )
            self.assertEqual(calls, [], field)

    def _checked_pausing_graph(self, calls: list[dict[str, object]]):
        def runner(state):
            calls.append(dict(state))
            answer = state.get("request", {}).get("answer", "")
            question_id = "q02" if answer else "q01"
            return {
                "status": "paused",
                "state": {
                    "phase": "awaiting_answers",
                    "pending_question_ids": [question_id],
                    "answered_question_ids": ["q01"] if answer else [],
                },
            }

        return _validated_graph(build_graph(runner)).copy(
            update={"checkpointer": MemorySaver()}
        )

    def _start_paused(self, graph, *, thread_id: str, run_id: str):
        request = _live_request(run_id)
        config = {"configurable": {"thread_id": thread_id}}
        first = graph.invoke(
            {"thread_id": thread_id, "run_id": run_id, "request": request},
            config=config,
        )
        self.assertEqual(first["status"], "paused")
        return request, config, first

    def test_structured_resume_rejects_raw_string_and_stale_question(self) -> None:
        calls: list[dict[str, object]] = []
        checked = self._checked_pausing_graph(calls)
        request, config, _first = self._start_paused(
            checked, thread_id="server_transport_thread", run_id="server_transport_run"
        )
        with self.assertRaisesRegex(GraphServerValidationError, "invalid_answer_submission"):
            checked.invoke(Command(resume="legacy answer"), config=config)
        stale = {
            "schema_version": ANSWER_SUBMISSION_SCHEMA_VERSION,
            "question_id": "q02",
            "submission_id": "submission-stale",
            "answer": "stale answer",
        }
        with self.assertRaisesRegex(GraphServerValidationError, "stale_answer_submission"):
            checked.invoke(Command(resume=stale), config=config)
        self.assertEqual(len(calls), 1)

    def test_duplicate_is_idempotent_and_cross_thread_is_rejected(self) -> None:
        calls: list[dict[str, object]] = []
        checked = self._checked_pausing_graph(calls)
        request_a, config_a, _first_a = self._start_paused(
            checked, thread_id="server_thread_a", run_id="server_run_a"
        )
        _request_b, config_b, _first_b = self._start_paused(
            checked, thread_id="server_thread_b", run_id="server_run_b"
        )
        submission = {
            "schema_version": ANSWER_SUBMISSION_SCHEMA_VERSION,
            "question_id": "q01",
            "submission_id": "submission-a-1",
            "answer": "private server answer",
        }
        advanced = checked.invoke(Command(resume=submission), config=config_a)
        self.assertEqual(advanced["status"], "paused")
        # A resume crosses two explicit graph-owned boundaries: ingest commits
        # the answer, then call_model performs the next provider operation.
        # Keep the observed count as the idempotency baseline rather than
        # coupling this transport test to an implementation that might fold
        # those boundaries together later.
        calls_after_resume = len(calls)
        self.assertGreater(calls_after_resume, 2)
        self.assertNotIn("private server answer", str(advanced))
        duplicate = checked.invoke(Command(resume=submission), config=config_a)
        self.assertEqual(duplicate["result"], advanced["result"])
        self.assertEqual(len(calls), calls_after_resume)
        cross_thread = dict(submission)
        cross_thread["thread_id"] = "server_thread_a"
        with self.assertRaisesRegex(GraphServerValidationError, "graph thread identity mismatch"):
            checked.invoke(Command(resume=cross_thread), config=config_b)
        self.assertEqual(len(calls), calls_after_resume)

    def test_resume_identity_digest_fails_before_runner(self) -> None:
        calls: list[dict[str, object]] = []
        checked = self._checked_pausing_graph(calls)
        _request, config, first = self._start_paused(
            checked, thread_id="server_identity_resume_thread", run_id="server_identity_resume_run"
        )
        self.assertEqual(first["status"], "paused")
        bad = {
            "schema_version": ANSWER_SUBMISSION_SCHEMA_VERSION,
            "question_id": "q01",
            "submission_id": "submission-identity-bad",
            "answer": "private answer",
            "identity_digest": "0" * 64,
        }
        with self.assertRaisesRegex(GraphServerValidationError, "graph identity mismatch"):
            checked.invoke(Command(resume=bad), config=config)
        self.assertEqual(len(calls), 1)

    def test_submission_id_conflict_requires_the_same_question(self) -> None:
        calls: list[dict[str, object]] = []
        checked = self._checked_pausing_graph(calls)
        _request, config, _first = self._start_paused(
            checked,
            thread_id="server_submission_conflict_thread",
            run_id="server_submission_conflict_run",
        )
        submission = {
            "schema_version": ANSWER_SUBMISSION_SCHEMA_VERSION,
            "question_id": "q01",
            "submission_id": "submission-conflict-1",
            "answer": "first answer",
        }
        checked.invoke(Command(resume=submission), config=config)
        conflict = dict(submission)
        conflict["question_id"] = "q02"
        conflict["answer"] = "different question"
        with self.assertRaisesRegex(
            GraphServerValidationError, "submission_id_conflict"
        ):
            checked.invoke(Command(resume=conflict), config=config)

    def test_resume_command_contains_only_opaque_token(self) -> None:
        calls: list[dict[str, object]] = []
        checked = self._checked_pausing_graph(calls)
        _request, config, _first = self._start_paused(
            checked,
            thread_id="server_opaque_thread",
            run_id="server_opaque_run",
        )
        answer = "private opaque answer"
        submission = {
            "schema_version": ANSWER_SUBMISSION_SCHEMA_VERSION,
            "question_id": "q01",
            "submission_id": "submission-opaque-1",
            "answer": answer,
        }
        prepared, duplicate = _prepare_server_resume(
            checked, Command(resume=submission), config
        )
        self.assertIsNone(duplicate)
        self.assertIsNotNone(prepared)
        token = prepared.resume
        self.assertIsInstance(token, str)
        self.assertNotIn(answer, str(token))
        self.assertNotIn(hashlib.sha256(answer.encode()).hexdigest(), str(token))
        self.assertNotIn(answer, str(prepared.update))
        discard_answer_handoff(token, thread_id="server_opaque_thread")

    def test_async_resume_uses_async_state_api_and_keeps_sqlite_answer_private(self) -> None:
        async def scenario() -> None:
            with TemporaryDirectory() as directory:
                sqlite_path = Path(directory) / "graph.sqlite"
                async with AsyncSqliteSaver.from_conn_string(str(sqlite_path)) as saver:
                    calls: list[dict[str, object]] = []

                    def runner(state):
                        calls.append(dict(state))
                        answer = state.get("request", {}).get("answer", "")
                        return {
                            "status": "paused" if not answer else "completed",
                            "state": {
                                "phase": "awaiting_answers" if not answer else "completed",
                                "pending_question_ids": ["q01"] if not answer else [],
                                "answered_question_ids": ["q01"] if answer else [],
                            },
                        }

                    checked = _validated_graph(build_graph(runner)).copy(
                        update={"checkpointer": saver}
                    )
                    request = _live_request("server_async_run")
                    config = {
                        "configurable": {"thread_id": "server_async_thread"}
                    }
                    first = await checked.ainvoke(
                        {
                            "thread_id": "server_async_thread",
                            "run_id": request["run_id"],
                            "request": request,
                        },
                        config=config,
                    )
                    self.assertEqual(first["status"], "paused")
                    answer = "private async server answer"
                    submission = {
                        "schema_version": ANSWER_SUBMISSION_SCHEMA_VERSION,
                        "question_id": "q01",
                        "submission_id": "submission-async-1",
                        "answer": answer,
                    }
                    resumed = await checked.ainvoke(
                        Command(resume=submission), config=config
                    )
                    self.assertEqual(resumed["status"], "completed")
                    # The runner gets the answer through the transient bridge;
                    # no graph-visible value may contain respondent prose.
                    current = await checked.aget_state(config)
                    history = [current]
                    async for snapshot in checked.aget_state_history(config):
                        history.append(snapshot)
                    answer_digest = hashlib.sha256(answer.encode()).hexdigest()
                    for snapshot in history:
                        self.assertNotIn(answer, repr(snapshot))
                        self.assertNotIn(answer_digest, repr(snapshot))
                    self.assertNotIn(answer, sqlite_path.read_bytes().decode("utf-8", errors="ignore"))
                    self.assertNotIn(answer_digest, sqlite_path.read_bytes().decode("utf-8", errors="ignore"))

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
