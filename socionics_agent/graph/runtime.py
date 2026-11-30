"""Local LangGraph runtime facade and durable checkpointer helpers."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any
from langgraph.types import Command

from .builder import build_graph
from .state import (
    GRAPH_SCHEMA_VERSION,
    GRAPH_ENGINE_ID,
    GRAPH_RESULT_SCHEMA_VERSION,
    AnswerSubmission,
    GraphIdentity,
    GraphState,
)
from .transport import (
    ReplayCaseHandoffError,
    discard_answer_handoff,
    discard_replay_case_handoff,
    get_replay_case_handoff,
    has_replay_case_handoff,
    is_replay_case_token,
    prepare_replay_request,
    put_answer_handoff,
)


class GraphRuntimeError(RuntimeError):
    """Safe error raised for graph identity and invocation failures."""


def _graph_provenance(
    *, thread_id: str, run_id: str, identity: GraphIdentity | None
) -> dict[str, str]:
    """Return the allowlisted provenance stamped on supported graph results.

    The marker is deliberately boring and machine-readable.  In particular,
    it does not contain a callable/class name that could be spoofed by a
    legacy ``ToolLoopResult``.  The evaluator checks this marker together
    with the graph schema, thread/run identity, and behavior digest.
    """

    value = {
        "result_schema_version": GRAPH_RESULT_SCHEMA_VERSION,
        "engine": GRAPH_ENGINE_ID,
        "graph_schema_version": GRAPH_SCHEMA_VERSION,
        "thread_id": thread_id,
        "run_id": run_id,
    }
    if identity is not None:
        value["identity_digest"] = identity.digest
    return value


def _stamp_graph_result(
    value: Mapping[str, Any],
    *,
    thread_id: str,
    identity: GraphIdentity | None,
) -> GraphState:
    """Stamp a returned compiled-graph state without changing checkpoint data."""

    result = dict(value)
    result["graph_provenance"] = _graph_provenance(
        thread_id=thread_id,
        run_id=str(result.get("run_id") or thread_id),
        identity=identity,
    )
    return result  # type: ignore[return-value]


def _prepare_request(request: Mapping[str, Any], thread_id: str) -> dict[str, Any]:
    """Move replay case payloads out of the checkpointable request."""

    try:
        return prepare_replay_request(request, thread_id)
    except ReplayCaseHandoffError as exc:
        raise GraphRuntimeError(exc.code) from exc


def _discard_replay_request(request: Any, thread_id: str) -> None:
    if not isinstance(request, Mapping):
        return
    token = request.get("case_token")
    if is_replay_case_token(token):
        discard_replay_case_handoff(token, thread_id=thread_id)


def _discard_fresh_replay_request(
    original: Any,
    prepared: Any,
    thread_id: str,
) -> None:
    """Release only a replay capability allocated by this preparation."""

    original_token = original.get("case_token") if isinstance(original, Mapping) else None
    prepared_token = prepared.get("case_token") if isinstance(prepared, Mapping) else None
    if prepared_token != original_token and is_replay_case_token(prepared_token):
        discard_replay_case_handoff(prepared_token, thread_id=thread_id)


def _is_replay_request(request: Any) -> bool:
    return isinstance(request, Mapping) and request.get("operation") in {
        "tool_replay",
        "single_turn_replay",
    }


def _domain_state(saved: Mapping[str, Any]) -> Mapping[str, Any]:
    result = saved.get("result", {})
    if not isinstance(result, Mapping):
        return {}
    value = result.get("state", {})
    return value if isinstance(value, Mapping) else {}


def _pending_question_id(saved: Mapping[str, Any]) -> str | None:
    domain = _domain_state(saved)
    pending = domain.get("pending_question_ids", ())
    if isinstance(pending, (list, tuple)) and pending:
        value = pending[0]
        return value if isinstance(value, str) and value else None
    current_turn = domain.get("current_turn")
    if isinstance(current_turn, Mapping):
        value = current_turn.get("question_id")
        if isinstance(value, str) and value:
            return value
    return None


def _submission_records(saved: Mapping[str, Any]) -> tuple[Mapping[str, Any], ...]:
    records: list[Mapping[str, Any]] = []
    history = saved.get("answer_submission_history", ())
    if isinstance(history, (list, tuple)):
        records.extend(item for item in history if isinstance(item, Mapping))
    latest = saved.get("pending_answer_submission")
    if isinstance(latest, Mapping):
        records.append(latest)
    return tuple(records)


def _submission_id_seen(saved: Mapping[str, Any], submission_id: str) -> bool:
    return any(item.get("submission_id") == submission_id for item in _submission_records(saved))


def _submission_record(
    saved: Mapping[str, Any], submission_id: str
) -> Mapping[str, Any] | None:
    for item in _submission_records(saved):
        if item.get("submission_id") == submission_id:
            return item
    return None


def _safe_submission_history(
    saved: Mapping[str, Any], submission: AnswerSubmission
) -> list[dict[str, str]]:
    """Append only ID metadata to the durable graph state."""

    history: list[dict[str, str]] = []
    raw_history = saved.get("answer_submission_history", ())
    if isinstance(raw_history, (list, tuple)):
        for item in raw_history:
            if not isinstance(item, Mapping):
                continue
            safe = {
                str(key): str(value)
                for key, value in item.items()
                if str(key)
                in {"schema_version", "question_id", "submission_id", "thread_id", "run_id", "identity_digest"}
                and value is not None
            }
            if safe.get("submission_id"):
                history.append(safe)
    if not any(item.get("submission_id") == submission.submission_id for item in history):
        history.append({key: str(value) for key, value in submission.safe_dict().items() if value is not None})
    return history


def _thread_config(thread_id: str) -> dict[str, Any]:
    return {
        "configurable": {
            "thread_id": thread_id,
        }
    }


def _execution_config(
    thread_id: str,
    config: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Merge standard RunnableConfig values while pinning thread identity.

    LangSmith/LangGraph callbacks, tags, metadata, and run names belong to
    the invocation config rather than the checkpoint state.  Keep the
    application-owned ``thread_id`` authoritative so observability options
    cannot accidentally resume another thread.
    """

    result = _thread_config(thread_id)
    if config is None:
        return result
    if not isinstance(config, Mapping):
        raise GraphRuntimeError("graph config must be an object")
    raw_configurable = config.get("configurable", {})
    if raw_configurable is None:
        raw_configurable = {}
    if not isinstance(raw_configurable, Mapping):
        raise GraphRuntimeError("graph config configurable must be an object")
    configured_thread_id = raw_configurable.get("thread_id")
    if configured_thread_id is not None and configured_thread_id != thread_id:
        raise GraphRuntimeError("graph config thread identity mismatch")
    result["configurable"].update(
        {str(key): value for key, value in raw_configurable.items()}
    )
    result["configurable"]["thread_id"] = thread_id
    # Preserve the keys accepted by LangChain's RunnableConfig.  Unknown
    # keys are intentionally ignored here instead of entering checkpoint
    # state or becoming an accidental metadata channel.
    for key in (
        "tags",
        "metadata",
        "callbacks",
        "run_name",
        "recursion_limit",
        "max_concurrency",
        "return_exceptions",
        "run_id",
    ):
        if key in config:
            result[key] = config[key]
    return result


@contextmanager
def open_sqlite_checkpointer(path: str | Path):
    """Open the supported local LangGraph SQLite saver."""

    from langgraph.checkpoint.sqlite import SqliteSaver

    with SqliteSaver.from_conn_string(str(path)) as saver:
        yield saver


@asynccontextmanager
async def open_async_sqlite_checkpointer(path: str | Path) -> AsyncIterator[Any]:
    """Open the async SQLite saver for ``GraphRuntime.ainvoke/aresume``."""

    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async with AsyncSqliteSaver.from_conn_string(str(path)) as saver:
        yield saver


class GraphRuntime:
    """Invoke one compiled graph with a per-run domain runner.

    LangGraph owns the assessment loop and orchestration checkpoint.  The
    injected ``runner`` receives one graph-selected action and performs only
    that provider or domain operation; no legacy JSON checkpoint is read.
    """

    def __init__(self, runner, *, checkpointer: Any = None) -> None:
        # The graph checkpoint keeps replay requests metadata-only.  Hydrate
        # the selected replay case only for this synchronous, one-action runner
        # call.  The copied request is never returned as a graph update or
        # checkpoint.
        def transient_runner(state: GraphState):
            request = state.get("request")
            if _is_replay_request(request) and isinstance(request, Mapping):
                token = request.get("case_token")
                thread_id = str(state.get("thread_id") or state.get("run_id") or "")
                case = (
                    get_replay_case_handoff(thread_id, token)
                    if isinstance(token, str) and thread_id
                    else None
                )
                if case is not None and hasattr(case, "to_public_dict"):
                    transient_state = dict(state)
                    transient_request = dict(request)
                    transient_request["case"] = case.to_public_dict(
                        include_text=True
                    )
                    transient_state["request"] = transient_request
                    return runner(transient_state)
            return runner(state)

        self.graph = build_graph(transient_runner, checkpointer=checkpointer)

    def invoke(
        self,
        request: Mapping[str, Any],
        *,
        thread_id: str,
        identity: GraphIdentity | None = None,
        resume: bool = False,
        config: Mapping[str, Any] | None = None,
    ) -> GraphState:
        if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 128:
            raise GraphRuntimeError("invalid thread_id")
        if not isinstance(request, Mapping):
            raise GraphRuntimeError("graph request must be an object")
        execution_config = _execution_config(thread_id, config)
        snapshot = self.graph.get_state(execution_config)
        saved = snapshot.values if snapshot is not None else None
        if saved and not resume:
            raise GraphRuntimeError("graph thread already exists")
        request_value: Mapping[str, Any] = request
        if resume and saved and not request:
            saved_request = saved.get("request")
            if isinstance(saved_request, Mapping):
                request_value = saved_request
        normalized_request = _prepare_request(request_value, thread_id)
        initial: GraphState = {
            "graph_schema_version": GRAPH_SCHEMA_VERSION,
            "graph_provenance": _graph_provenance(
                thread_id=thread_id, run_id=thread_id, identity=identity
            ),
            "thread_id": thread_id,
            "run_id": thread_id,
            "status": "pending",
            "phase": "pending",
            "request": normalized_request,
        }
        if identity is not None:
            if identity.run_id != thread_id:
                _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                raise GraphRuntimeError("graph identity run_id mismatch")
            initial["identity"] = identity.to_dict()
            initial["identity_digest"] = identity.digest
        if resume:
            if not saved:
                _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                raise GraphRuntimeError("graph thread not found")
            try:
                self._validate_saved_identity(saved, identity)
            except BaseException:
                _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                raise
        # A caller can use ``invoke(..., resume=True)`` to continue a paused
        # non-human runner after restoring a new runtime instance.  Human
        # answer resumes use ``resume()``/Command and must still pass through
        # the native interrupt.  Mark the former path explicitly so routing
        # cannot accidentally consume a missing answer.
        if resume and saved and saved.get("status") == "paused":
            saved_result = saved.get("result")
            saved_domain = (
                saved_result.get("state", {})
                if isinstance(saved_result, Mapping)
                else {}
            )
            pending = saved_domain.get("pending_question_ids", []) if isinstance(saved_domain, Mapping) else []
            if not normalized_request.get("answer") and not pending:
                initial["resume_without_answer"] = True
                try:
                    updated_config = self.graph.update_state(
                        execution_config,
                        {
                            "resume_without_answer": True,
                            "request": normalized_request,
                            "status": "running",
                        },
                        as_node="bootstrap_and_validate",
                    )
                    if isinstance(updated_config, Mapping):
                        execution_config = _execution_config(
                            thread_id,
                            {
                                **execution_config,
                                **dict(updated_config),
                                "configurable": {
                                    **dict(execution_config.get("configurable", {})),
                                    **dict(updated_config.get("configurable", {})),
                                },
                            },
                        )
                except BaseException:
                    _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                    raise
                initial = {}  # the checkpoint state is authoritative after update_state
        try:
            value = self.graph.invoke(initial, config=execution_config)
        except BaseException as exc:
            _discard_replay_request(normalized_request, thread_id)
            if isinstance(exc, Exception):
                raise GraphRuntimeError("graph invocation failed") from exc
            raise
        if not isinstance(value, Mapping):
            _discard_replay_request(normalized_request, thread_id)
            raise GraphRuntimeError("graph returned invalid state")
        if value.get("status") in {"completed", "failed"}:
            _discard_replay_request(normalized_request, thread_id)
        # The runner is injected into the compiled graph, so the evaluator
        # must be able to distinguish this returned envelope from a legacy
        # ``ToolLoopResult`` that happens to have a compatible ``state``
        # attribute.  Stamp the result at this outer boundary where a runner
        # cannot spoof the engine marker.
        return _stamp_graph_result(
            value,
            thread_id=thread_id,
            identity=identity,
        )

    async def ainvoke(
        self,
        request: Mapping[str, Any],
        *,
        thread_id: str,
        identity: GraphIdentity | None = None,
        resume: bool = False,
        config: Mapping[str, Any] | None = None,
    ) -> GraphState:
        """Async counterpart that never calls a synchronous saver API."""

        if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 128:
            raise GraphRuntimeError("invalid thread_id")
        if not isinstance(request, Mapping):
            raise GraphRuntimeError("graph request must be an object")
        execution_config = _execution_config(thread_id, config)
        try:
            snapshot = await self.graph.aget_state(execution_config)
        except Exception as exc:
            if getattr(self.graph, "checkpointer", None) is None:
                saved = None
            else:
                raise GraphRuntimeError("graph state lookup failed") from exc
        else:
            saved = snapshot.values if snapshot is not None else None
        if saved and not resume:
            raise GraphRuntimeError("graph thread already exists")
        request_value: Mapping[str, Any] = request
        if resume and saved and not request:
            saved_request = saved.get("request")
            if isinstance(saved_request, Mapping):
                request_value = saved_request
        normalized_request = _prepare_request(request_value, thread_id)
        initial: GraphState = {
            "graph_schema_version": GRAPH_SCHEMA_VERSION,
            "graph_provenance": _graph_provenance(
                thread_id=thread_id, run_id=thread_id, identity=identity
            ),
            "thread_id": thread_id,
            "run_id": thread_id,
            "status": "pending",
            "phase": "pending",
            "request": normalized_request,
        }
        if identity is not None:
            if identity.run_id != thread_id:
                _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                raise GraphRuntimeError("graph identity run_id mismatch")
            initial["identity"] = identity.to_dict()
            initial["identity_digest"] = identity.digest
        if resume:
            if not saved:
                _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                raise GraphRuntimeError("graph thread not found")
            try:
                self._validate_saved_identity(saved, identity)
            except BaseException:
                _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                raise
        if resume and saved and saved.get("status") == "paused":
            saved_result = saved.get("result")
            saved_domain = (
                saved_result.get("state", {})
                if isinstance(saved_result, Mapping)
                else {}
            )
            pending = (
                saved_domain.get("pending_question_ids", [])
                if isinstance(saved_domain, Mapping)
                else []
            )
            if not normalized_request.get("answer") and not pending:
                try:
                    updated_config = await self.graph.aupdate_state(
                        execution_config,
                        {
                            "resume_without_answer": True,
                            "request": normalized_request,
                            "status": "running",
                        },
                        as_node="bootstrap_and_validate",
                    )
                    if isinstance(updated_config, Mapping):
                        execution_config = _execution_config(
                            thread_id,
                            {
                                **execution_config,
                                **dict(updated_config),
                                "configurable": {
                                    **dict(execution_config.get("configurable", {})),
                                    **dict(updated_config.get("configurable", {})),
                                },
                            },
                        )
                except Exception as exc:
                    _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                    raise GraphRuntimeError("graph state update failed") from exc
                except BaseException:
                    _discard_fresh_replay_request(request_value, normalized_request, thread_id)
                    raise
                initial = {}  # type: ignore[assignment]
        try:
            value = await self.graph.ainvoke(initial, config=execution_config)
        except BaseException as exc:
            _discard_replay_request(normalized_request, thread_id)
            if isinstance(exc, Exception):
                raise GraphRuntimeError("graph invocation failed") from exc
            raise
        if not isinstance(value, Mapping):
            _discard_replay_request(normalized_request, thread_id)
            raise GraphRuntimeError("graph returned invalid state")
        if value.get("status") in {"completed", "failed"}:
            _discard_replay_request(normalized_request, thread_id)
        return _stamp_graph_result(
            value,
            thread_id=thread_id,
            identity=identity,
        )

    def stream(
        self,
        request: Mapping[str, Any],
        *,
        thread_id: str,
        identity: GraphIdentity | None = None,
        config: Mapping[str, Any] | None = None,
    ):
        """Yield safe graph state updates for CLI and future SSE transports."""

        if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 128:
            raise GraphRuntimeError("invalid thread_id")
        if not isinstance(request, Mapping):
            raise GraphRuntimeError("graph request must be an object")
        execution_config = _execution_config(thread_id, config)
        if self.graph.get_state(execution_config).values:
            raise GraphRuntimeError("graph thread already exists")
        normalized_request = _prepare_request(request, thread_id)

        initial: GraphState = {
            "graph_schema_version": GRAPH_SCHEMA_VERSION,
            "graph_provenance": _graph_provenance(
                thread_id=thread_id, run_id=thread_id, identity=identity
            ),
            "thread_id": thread_id,
            "run_id": thread_id,
            "status": "pending",
            "phase": "pending",
            "request": normalized_request,
        }
        if identity is not None:
            if identity.run_id != thread_id:
                _discard_fresh_replay_request(request, normalized_request, thread_id)
                raise GraphRuntimeError("graph identity run_id mismatch")
            initial["identity"] = identity.to_dict()
            initial["identity_digest"] = identity.digest
        try:
            for event in self.graph.stream(
                initial,
                config=execution_config,
                stream_mode="custom",
            ):
                if isinstance(event, Mapping):
                    yield dict(event)
        except BaseException:
            _discard_replay_request(normalized_request, thread_id)
            raise

    async def astream(
        self,
        request: Mapping[str, Any],
        *,
        thread_id: str,
        identity: GraphIdentity | None = None,
        config: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Async safe-event stream for AsyncSqliteSaver and Web transports."""

        if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 128:
            raise GraphRuntimeError("invalid thread_id")
        execution_config = _execution_config(thread_id, config)
        try:
            snapshot = await self.graph.aget_state(execution_config)
        except Exception as exc:
            if getattr(self.graph, "checkpointer", None) is None:
                snapshot = None
            else:
                raise GraphRuntimeError("graph state lookup failed") from exc
        if snapshot is not None and snapshot.values:
            raise GraphRuntimeError("graph thread already exists")
        if not isinstance(request, Mapping):
            raise GraphRuntimeError("graph request must be an object")
        normalized_request = _prepare_request(request, thread_id)
        initial: GraphState = {
            "graph_schema_version": GRAPH_SCHEMA_VERSION,
            "graph_provenance": _graph_provenance(
                thread_id=thread_id, run_id=thread_id, identity=identity
            ),
            "thread_id": thread_id,
            "run_id": thread_id,
            "status": "pending",
            "phase": "pending",
            "request": normalized_request,
        }
        if identity is not None:
            if identity.run_id != thread_id:
                _discard_fresh_replay_request(request, normalized_request, thread_id)
                raise GraphRuntimeError("graph identity run_id mismatch")
            initial["identity"] = identity.to_dict()
            initial["identity_digest"] = identity.digest
        try:
            async for event in self.graph.astream(
                initial,
                config=execution_config,
                stream_mode="custom",
            ):
                if isinstance(event, Mapping):
                    yield dict(event)
        except BaseException:
            _discard_replay_request(normalized_request, thread_id)
            raise

    def state(self, *, thread_id: str, identity: GraphIdentity | None = None) -> GraphState:
        """Return a saved thread after validating its behavior identity."""

        snapshot = self.graph.get_state(_thread_config(thread_id))
        saved = snapshot.values if snapshot is not None else None
        if not saved:
            raise GraphRuntimeError("graph thread not found")
        self._validate_saved_identity(saved, identity)
        return _stamp_graph_result(
            saved,
            thread_id=thread_id,
            identity=identity,
        )

    def resume(
        self,
        answer: str | AnswerSubmission | Mapping[str, Any],
        *,
        thread_id: str,
        identity: GraphIdentity | None = None,
        config: Mapping[str, Any] | None = None,
    ) -> GraphState:
        """Resume the current answer interrupt without restarting the graph.

        The public transport shape is :class:`AnswerSubmission`.  A bare
        string remains accepted only as a local CLI compatibility wrapper; it
        is immediately enriched with the current interrupt question and a
        privacy-safe submission ID before it reaches LangGraph.
        """

        execution_config = _execution_config(thread_id, config)
        snapshot = self.graph.get_state(execution_config)
        saved = snapshot.values if snapshot is not None else None
        if not saved:
            raise GraphRuntimeError("graph thread not found")
        self._validate_saved_identity(saved, identity)
        saved_request = saved.get("request")
        if _is_replay_request(saved_request):
            case_token = saved_request.get("case_token")
            if not isinstance(case_token, str) or not has_replay_case_handoff(
                thread_id, case_token
            ):
                raise GraphRuntimeError("replay_case_handoff_unavailable")
        current_question_id = _pending_question_id(saved)
        if current_question_id is None:
            raise GraphRuntimeError("answer_not_expected")
        try:
            submission = AnswerSubmission.from_value(
                answer,
                allow_legacy_string=isinstance(answer, str),
                current_question_id=current_question_id,
                thread_id=thread_id,
                run_id=str(saved.get("run_id") or thread_id),
                identity_digest=(
                    identity.digest
                    if identity is not None
                    else str(saved.get("identity_digest") or "") or None
                ),
            )
        except (TypeError, ValueError) as exc:
            raise GraphRuntimeError(str(exc)) from exc
        saved_run_id = str(saved.get("run_id") or thread_id)
        if submission.thread_id is not None and submission.thread_id != thread_id:
            raise GraphRuntimeError("graph thread identity mismatch")
        if submission.run_id is not None and submission.run_id != saved_run_id:
            raise GraphRuntimeError("graph run identity mismatch")
        saved_identity_digest = saved.get("identity_digest")
        if submission.identity_digest is not None and saved_identity_digest:
            if submission.identity_digest != saved_identity_digest:
                raise GraphRuntimeError("graph identity mismatch")
        # Check duplicate receipts before stale-question validation.  A retry
        # of an already accepted submission is idempotent even after the graph
        # has advanced to the next question.  The durable receipt does not
        # retain answer text (or an answer digest), so same-ID/same-question
        # retries are idempotent regardless of raw answer content.  A changed
        # question is observable and is a stable conflict.
        previous = _submission_record(saved, submission.submission_id)
        if previous is not None:
            if previous.get("question_id") == submission.question_id:
                return _stamp_graph_result(
                    saved,
                    thread_id=thread_id,
                    identity=identity,
                )
            raise GraphRuntimeError("submission_id_conflict")
        if submission.question_id != current_question_id:
            raise GraphRuntimeError("stale_answer_submission")
        # Merge only safe IDs into the Command update.  The answer itself is
        # held in a process-local, one-shot hand-off; LangGraph receives only
        # the opaque token so neither ``__resume__`` pending writes nor the
        # SQLite checkpoint can retain respondent prose.
        history = _safe_submission_history(saved, submission)
        resume_update = {
            "answer_submission_history": history,
            "pending_answer_submission": submission.safe_dict(),
        }
        try:
            token = put_answer_handoff(
                thread_id,
                submission.to_dict(include_answer=True),
            )
        except (TypeError, ValueError) as exc:
            raise GraphRuntimeError("answer_handoff_unavailable") from exc
        try:
            value = self.graph.invoke(
                Command(resume=token, update=resume_update),
                config=execution_config,
            )
        except Exception as exc:
            discard_answer_handoff(token, thread_id=thread_id)
            _discard_replay_request(saved_request, thread_id)
            raise GraphRuntimeError("graph resume failed") from exc
        if not isinstance(value, Mapping):
            _discard_replay_request(saved_request, thread_id)
            raise GraphRuntimeError("graph returned invalid state")
        if value.get("status") in {"completed", "failed"}:
            _discard_replay_request(saved_request, thread_id)
        return _stamp_graph_result(
            value,
            thread_id=thread_id,
            identity=identity,
        )

    async def aresume(
        self,
        answer: str | AnswerSubmission | Mapping[str, Any],
        *,
        thread_id: str,
        identity: GraphIdentity | None = None,
        config: Mapping[str, Any] | None = None,
    ) -> GraphState:
        """Resume an answer interrupt using only async checkpointer methods."""

        try:
            execution_config = _execution_config(thread_id, config)
            snapshot = await self.graph.aget_state(execution_config)
        except Exception as exc:
            raise GraphRuntimeError("graph state lookup failed") from exc
        saved = snapshot.values if snapshot is not None else None
        if not saved:
            raise GraphRuntimeError("graph thread not found")
        self._validate_saved_identity(saved, identity)
        saved_request = saved.get("request")
        if _is_replay_request(saved_request):
            case_token = saved_request.get("case_token")
            if not isinstance(case_token, str) or not has_replay_case_handoff(
                thread_id, case_token
            ):
                raise GraphRuntimeError("replay_case_handoff_unavailable")
        current_question_id = _pending_question_id(saved)
        if current_question_id is None:
            raise GraphRuntimeError("answer_not_expected")
        try:
            submission = AnswerSubmission.from_value(
                answer,
                allow_legacy_string=isinstance(answer, str),
                current_question_id=current_question_id,
                thread_id=thread_id,
                run_id=str(saved.get("run_id") or thread_id),
                identity_digest=(
                    identity.digest
                    if identity is not None
                    else str(saved.get("identity_digest") or "") or None
                ),
            )
        except (TypeError, ValueError) as exc:
            raise GraphRuntimeError(str(exc)) from exc
        saved_run_id = str(saved.get("run_id") or thread_id)
        if submission.thread_id is not None and submission.thread_id != thread_id:
            raise GraphRuntimeError("graph thread identity mismatch")
        if submission.run_id is not None and submission.run_id != saved_run_id:
            raise GraphRuntimeError("graph run identity mismatch")
        saved_identity_digest = saved.get("identity_digest")
        if submission.identity_digest is not None and saved_identity_digest:
            if submission.identity_digest != saved_identity_digest:
                raise GraphRuntimeError("graph identity mismatch")
        previous = _submission_record(saved, submission.submission_id)
        if previous is not None:
            if previous.get("question_id") == submission.question_id:
                return _stamp_graph_result(
                    saved,
                    thread_id=thread_id,
                    identity=identity,
                )
            raise GraphRuntimeError("submission_id_conflict")
        if submission.question_id != current_question_id:
            raise GraphRuntimeError("stale_answer_submission")
        history = _safe_submission_history(saved, submission)
        resume_update = {
            "answer_submission_history": history,
            "pending_answer_submission": submission.safe_dict(),
        }
        try:
            token = put_answer_handoff(
                thread_id,
                submission.to_dict(include_answer=True),
            )
        except (TypeError, ValueError) as exc:
            raise GraphRuntimeError("answer_handoff_unavailable") from exc
        try:
            value = await self.graph.ainvoke(
                Command(resume=token, update=resume_update),
                config=execution_config,
            )
        except Exception as exc:
            discard_answer_handoff(token, thread_id=thread_id)
            _discard_replay_request(saved_request, thread_id)
            raise GraphRuntimeError("graph resume failed") from exc
        if not isinstance(value, Mapping):
            _discard_replay_request(saved_request, thread_id)
            raise GraphRuntimeError("graph returned invalid state")
        if value.get("status") in {"completed", "failed"}:
            _discard_replay_request(saved_request, thread_id)
        return _stamp_graph_result(
            value,
            thread_id=thread_id,
            identity=identity,
        )

    def rewind_previous_answer(
        self, *, thread_id: str, identity: GraphIdentity | None = None
    ) -> GraphState:
        """Fork the thread from the interrupt before its previous answer."""

        config = _thread_config(thread_id)
        current = self.graph.get_state(config)
        current_values = current.values if current is not None else None
        if not isinstance(current_values, Mapping) or not current_values:
            raise GraphRuntimeError("graph thread not found")
        # Rewind is another resume-like entry point.  It must use exactly the
        # same fail-closed saved identity check as state/resume, including the
        # case where the caller omits an identity for an identity-bound run.
        self._validate_saved_identity(current_values, identity)
        current_domain = (
            current_values.get("result", {}).get("state", {})
            if isinstance(current_values, Mapping)
            else {}
        )
        answered_count = len(current_domain.get("answered_question_ids", [])) if isinstance(current_domain, Mapping) else 0
        if answered_count < 1:
            raise GraphRuntimeError("no previous answer to rewind")
        target = None
        for snapshot in self.graph.get_state_history(config):
            domain = snapshot.values.get("result", {}).get("state", {})
            if not isinstance(domain, Mapping):
                continue
            if snapshot.next != ("await_answer",):
                continue
            if len(domain.get("answered_question_ids", [])) == answered_count - 1:
                target = snapshot
                break
        if target is None:
            raise GraphRuntimeError("previous answer checkpoint not found")
        try:
            value = self.graph.invoke(None, config=target.config)
        except Exception as exc:
            raise GraphRuntimeError("graph rewind failed") from exc
        if not isinstance(value, Mapping):
            raise GraphRuntimeError("graph returned invalid state")
        return _stamp_graph_result(
            value,
            thread_id=thread_id,
            identity=identity,
        )

    async def astate(
        self, *, thread_id: str, identity: GraphIdentity | None = None
    ) -> GraphState:
        """Async state lookup with fail-closed identity validation."""

        try:
            snapshot = await self.graph.aget_state(_thread_config(thread_id))
        except Exception as exc:
            raise GraphRuntimeError("graph state lookup failed") from exc
        saved = snapshot.values if snapshot is not None else None
        if not saved:
            raise GraphRuntimeError("graph thread not found")
        self._validate_saved_identity(saved, identity)
        return _stamp_graph_result(
            saved,
            thread_id=thread_id,
            identity=identity,
        )

    async def arewind_previous_answer(
        self, *, thread_id: str, identity: GraphIdentity | None = None
    ) -> GraphState:
        """Async rewind counterpart using async state history and invoke APIs."""

        config = _thread_config(thread_id)
        try:
            current = await self.graph.aget_state(config)
        except Exception as exc:
            raise GraphRuntimeError("graph state lookup failed") from exc
        current_values = current.values if current is not None else None
        if not isinstance(current_values, Mapping) or not current_values:
            raise GraphRuntimeError("graph thread not found")
        self._validate_saved_identity(current_values, identity)
        current_domain = (
            current_values.get("result", {}).get("state", {})
            if isinstance(current_values.get("result"), Mapping)
            else {}
        )
        answered_count = (
            len(current_domain.get("answered_question_ids", []))
            if isinstance(current_domain, Mapping)
            else 0
        )
        if answered_count < 1:
            raise GraphRuntimeError("no previous answer to rewind")
        target = None
        async for snapshot in self.graph.aget_state_history(config):
            domain = snapshot.values.get("result", {}).get("state", {})
            if not isinstance(domain, Mapping):
                continue
            if snapshot.next != ("await_answer",):
                continue
            if len(domain.get("answered_question_ids", [])) == answered_count - 1:
                target = snapshot
                break
        if target is None:
            raise GraphRuntimeError("previous answer checkpoint not found")
        try:
            value = await self.graph.ainvoke(None, config=target.config)
        except Exception as exc:
            raise GraphRuntimeError("graph rewind failed") from exc
        if not isinstance(value, Mapping):
            raise GraphRuntimeError("graph returned invalid state")
        return _stamp_graph_result(
            value,
            thread_id=thread_id,
            identity=identity,
        )

    @staticmethod
    def _validate_saved_identity(
        saved: Mapping[str, Any], identity: GraphIdentity | None
    ) -> None:
        """Fail closed when a supported thread has no comparable identity.

        Generic graph fixtures may intentionally omit an identity on their
        initial run.  Once a checkpoint carries one, every local resume/state
        read must provide the same identity; silently accepting ``None`` would
        allow a caller to resume a run under changed behavior.
        """

        saved_digest = saved.get("identity_digest")
        saved_identity_value = saved.get("identity")
        if saved_digest:
            if not isinstance(saved_digest, str) or len(saved_digest) != 64:
                raise GraphRuntimeError("graph identity mismatch")
            if not isinstance(saved_identity_value, Mapping):
                raise GraphRuntimeError("graph identity required")
            try:
                saved_identity = GraphIdentity.from_mapping(saved_identity_value)
            except (TypeError, ValueError) as exc:
                raise GraphRuntimeError("graph identity mismatch") from exc
            if saved_identity.digest != saved_digest:
                raise GraphRuntimeError("graph identity mismatch")
            if identity is None:
                raise GraphRuntimeError("graph identity required")
            if saved_identity != identity or identity.digest != saved_digest:
                raise GraphRuntimeError("graph identity mismatch")
            return
        if saved_identity_value is not None:
            # Identity fields without their digest cannot be compared safely.
            raise GraphRuntimeError("graph identity required")
        if identity is not None:
            raise GraphRuntimeError("graph identity mismatch")


__all__ = [
    "GraphRuntime",
    "GraphRuntimeError",
    "open_async_sqlite_checkpointer",
    "open_sqlite_checkpointer",
]
