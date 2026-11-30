"""Validated Agent Server export point.

The LangGraph API loads the exported object directly and invokes ``invoke`` /
``astream`` on it for every run.  Exporting the compiled graph without a
transport boundary would therefore skip the application's behavior-identity
and answer-submission checks on server resumes.  ``_ValidatedServerGraph`` is
a thin ``CompiledStateGraph`` subclass so it remains a first-class LangGraph
graph (including Agent Server introspection and checkpointer replacement),
while validating and normalizing each incoming request before delegating to
the compiled topology.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator, Mapping
import hashlib
import json
from typing import Any

from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from ..constants import SINGLE_TURN_TOOL_PROTOCOL_VERSION
from .builder import build_graph
from .state import (
    AnswerSubmission,
    GraphIdentity,
    GraphState,
)
from .transport import (
    ReplayCaseHandoffError,
    discard_answer_handoff,
    discard_replay_case_handoff,
    has_answer_handoff,
    has_replay_case_handoff,
    is_replay_case_token,
    prepare_replay_request,
    put_answer_handoff,
)


class GraphServerValidationError(RuntimeError):
    """Privacy-safe request error raised before provider/tool execution."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _digest(prefix: str, value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode()
    return f"{prefix}_{hashlib.sha256(payload).hexdigest()[:24]}"


def _single_turn_replay_identity(
    request: Mapping[str, Any], *, run_id: str
) -> GraphIdentity:
    """Derive the identity for the server's deterministic replay fixture."""

    from ..loop import DeterministicSingleTurnToolCallingAdapter
    from ..policy import SingleTurnScoredFullReplayPolicy, SingleTurnThresholdStopPolicy
    from ..schemas import QuestionBank
    from .transport import replay_case_metadata

    case_value = request.get("case")
    try:
        case_metadata = replay_case_metadata(case_value)
    except Exception as exc:
        raise GraphServerValidationError("invalid_graph_request") from exc
    bank_value = request.get("question_bank")
    try:
        bank = QuestionBank.from_dict(bank_value) if isinstance(bank_value, Mapping) else QuestionBank.default()
    except Exception as exc:
        raise GraphServerValidationError("invalid_graph_request") from exc
    scenario = str(request.get("scenario", "steady_convergence"))
    adapter = DeterministicSingleTurnToolCallingAdapter(scenario=scenario)
    mode = str(request.get("mode", "threshold-stop"))
    policy = (
        SingleTurnScoredFullReplayPolicy()
        if mode == "full-replay"
        else SingleTurnThresholdStopPolicy()
    )
    runtime_config = {
        "policy": dict(policy.semantic_config()),
        "max_model_turns": int(request.get("max_model_turns", 128)),
        "max_retries": 0,
    }
    policy_digest = "policy_" + hashlib.sha256(
        json.dumps(runtime_config, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:24]
    return GraphIdentity(
        run_id=run_id,
        respondent_id=str(
            request.get("respondent_id") or case_metadata["respondent_id"]
        ),
        protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
        question_bank_version=bank.version,
        question_bank_digest=_digest("qb", bank.to_dict()),
        model_version=f"{adapter.model_version}@scenario={scenario}",
        policy_name=policy.name,
        policy_version=policy.version,
        policy_digest=policy_digest,
        tool_schema_digest=_digest("tools", policy.tool_definitions()),
    )


def server_graph_identity(
    request: Mapping[str, Any], *, run_id: str
) -> GraphIdentity:
    """Derive the complete behavior identity for an Agent Server request."""

    if not isinstance(request, Mapping):
        raise GraphServerValidationError("invalid_graph_request")
    operation = str(request.get("operation", ""))
    if operation == "live_assessment":
        from .live import live_graph_identity

        try:
            return live_graph_identity(request, run_id=run_id)
        except (TypeError, ValueError, KeyError) as exc:
            raise GraphServerValidationError("invalid_graph_request") from exc
    if operation == "tool_replay":
        if request.get("_server_single_turn_replay") is True:
            original = dict(request)
            original["operation"] = "single_turn_replay"
            original.pop("_server_single_turn_replay", None)
            return _single_turn_replay_identity(original, run_id=run_id)
        from .replay import replay_graph_identity

        try:
            return replay_graph_identity(request, run_id=run_id)
        except (TypeError, ValueError, KeyError) as exc:
            raise GraphServerValidationError("invalid_graph_request") from exc
    if operation == "single_turn_replay":
        try:
            return _single_turn_replay_identity(request, run_id=run_id)
        except GraphServerValidationError:
            raise
        except (TypeError, ValueError, KeyError) as exc:
            raise GraphServerValidationError("invalid_graph_request") from exc
    raise GraphServerValidationError("unsupported_graph_operation")


def _configurable(config: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(config, Mapping):
        return {}
    value = config.get("configurable", {})
    return value if isinstance(value, Mapping) else {}


def _transport_thread_id(
    value: Mapping[str, Any], config: Mapping[str, Any] | None
) -> str:
    configured = _configurable(config).get("thread_id")
    supplied = value.get("thread_id")
    if configured is not None and supplied is not None and str(configured) != str(supplied):
        raise GraphServerValidationError("graph thread identity mismatch")
    thread_id = configured or supplied or value.get("run_id")
    if not isinstance(thread_id, str) or not thread_id or len(thread_id) > 128:
        raise GraphServerValidationError("invalid_thread_id")
    return thread_id


_INITIAL_STATE_KEYS = frozenset(
    {
        "thread_id",
        "run_id",
        # These two fields are input candidates which are checked against the
        # server-derived identity before the canonical identity is installed.
        "identity",
        "identity_digest",
    }
)


def _state_request(value: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return caller metadata and the operation request.

    A LangGraph input is structurally a ``GraphState`` mapping, but callers
    must not be able to seed internal channels such as ``result``, ``events``
    or ``status``.  Keep only the small transport allowlist here; the graph
    creates all other state fields itself.
    """

    if isinstance(value.get("request"), Mapping):
        raw = {key: value[key] for key in _INITIAL_STATE_KEYS if key in value}
        request = dict(value["request"])
    elif "operation" in value:
        # A small convenience for direct graph callers.  Agent Server normally
        # receives the state envelope under ``input``.
        request = dict(value)
        raw = {key: value[key] for key in _INITIAL_STATE_KEYS if key in value}
    else:
        raise GraphServerValidationError("invalid_graph_request")
    # ``single_turn_replay`` is retained as a transport-level alias for the
    # compiled replay graph.  Normalize it before the graph starts so routing
    # uses the native replay-answer interrupt path rather than a live answer
    # interrupt, and provide the frozen bank required by the replay runner.
    if request.get("operation") == "single_turn_replay":
        from ..schemas import QuestionBank

        request = dict(request)
        request["operation"] = "tool_replay"
        request["_server_single_turn_replay"] = True
        if not isinstance(request.get("question_bank"), Mapping):
            request["question_bank"] = QuestionBank.default().to_dict()
    return raw, request


def _identity_from_value(value: Any) -> GraphIdentity:
    if not isinstance(value, Mapping):
        raise GraphServerValidationError("graph_identity_invalid")
    try:
        return GraphIdentity.from_mapping(value)
    except (TypeError, ValueError) as exc:
        raise GraphServerValidationError("graph_identity_invalid") from exc


def _identity_candidates(
    state: Mapping[str, Any],
    request: Mapping[str, Any],
    config: Mapping[str, Any] | None,
) -> tuple[GraphIdentity, ...]:
    candidates: list[GraphIdentity] = []
    for source in (
        state.get("identity"),
        request.get("identity"),
        request.get("graph_identity"),
        _configurable(config).get("identity"),
        _configurable(config).get("graph_identity"),
    ):
        if source is not None:
            candidates.append(_identity_from_value(source))
    return tuple(candidates)


def _assert_identity(
    state: Mapping[str, Any],
    request: Mapping[str, Any],
    config: Mapping[str, Any] | None,
    *,
    run_id: str,
) -> GraphIdentity:
    expected = server_graph_identity(request, run_id=run_id)
    for candidate in _identity_candidates(state, request, config):
        if candidate != expected:
            raise GraphServerValidationError("graph identity mismatch")
    supplied_digest = state.get("identity_digest")
    if supplied_digest is not None and state.get("identity") is None:
        # A digest without canonical identity fields cannot be validated
        # safely.  This is especially important when ``state`` came from an
        # existing server checkpoint rather than a fresh request.
        raise GraphServerValidationError("graph identity missing")
    if supplied_digest is not None and supplied_digest != expected.digest:
        raise GraphServerValidationError("graph identity mismatch")
    configured_digest = _configurable(config).get("identity_digest")
    if configured_digest is not None and configured_digest != expected.digest:
        raise GraphServerValidationError("graph identity mismatch")
    return expected


def _domain_state(state: Mapping[str, Any]) -> Mapping[str, Any]:
    result = state.get("result", {})
    if not isinstance(result, Mapping):
        return {}
    nested = result.get("state", {})
    return nested if isinstance(nested, Mapping) else {}


def _pending_question_id(state: Mapping[str, Any]) -> str | None:
    nested = _domain_state(state)
    pending = nested.get("pending_question_ids", ())
    if isinstance(pending, (list, tuple)) and pending:
        value = pending[0]
        return value if isinstance(value, str) and value else None
    current = nested.get("current_turn")
    if isinstance(current, Mapping):
        value = current.get("question_id")
        return value if isinstance(value, str) and value else None
    return None


def _seen_submissions(state: Mapping[str, Any]) -> set[str]:
    seen: set[str] = set()
    history = state.get("answer_submission_history", ())
    if isinstance(history, (list, tuple)):
        for item in history:
            if isinstance(item, Mapping) and isinstance(item.get("submission_id"), str):
                seen.add(item["submission_id"])
    latest = state.get("pending_answer_submission")
    if isinstance(latest, Mapping) and isinstance(latest.get("submission_id"), str):
        seen.add(latest["submission_id"])
    return seen


def _safe_history(state: Mapping[str, Any], submission: AnswerSubmission) -> list[dict[str, str]]:
    allowed = {
        "schema_version",
        "question_id",
        "submission_id",
        "thread_id",
        "run_id",
        "identity_digest",
    }
    history: list[dict[str, str]] = []
    value = state.get("answer_submission_history", ())
    if isinstance(value, (list, tuple)):
        for item in value:
            if not isinstance(item, Mapping):
                continue
            safe = {
                str(key): str(child)
                for key, child in item.items()
                if str(key) in allowed and child is not None
            }
            if safe.get("submission_id"):
                history.append(safe)
    if not any(item.get("submission_id") == submission.submission_id for item in history):
        history.append(
            {
                str(key): str(child)
                for key, child in submission.safe_dict().items()
                if child is not None
            }
        )
    return history


def _submission_record(
    state: Mapping[str, Any], submission_id: str
) -> Mapping[str, Any] | None:
    """Return the durable receipt for one submission ID, if present."""

    history = state.get("answer_submission_history", ())
    if isinstance(history, (list, tuple)):
        for item in history:
            if isinstance(item, Mapping) and item.get("submission_id") == submission_id:
                return item
    latest = state.get("pending_answer_submission")
    if isinstance(latest, Mapping) and latest.get("submission_id") == submission_id:
        return latest
    return None


def _submission_identity(value: Any) -> tuple[GraphIdentity | None, str | None]:
    if not isinstance(value, Mapping):
        return None, None
    candidate = value.get("identity", value.get("graph_identity"))
    identity = _identity_from_value(candidate) if candidate is not None else None
    digest = value.get("identity_digest")
    if digest is not None and not isinstance(digest, str):
        raise GraphServerValidationError("graph identity mismatch")
    return identity, digest


def _command_with_submission(
    command: Command,
    submission: AnswerSubmission,
    state: Mapping[str, Any],
    token: str,
) -> Command:
    update = command.update if isinstance(command.update, Mapping) else {}
    # Do not forward arbitrary caller-provided updates into the application
    # state.  The transport receipt contains IDs only; provider input remains
    # solely in the transient interrupt value.
    merged = {
        "answer_submission_history": _safe_history(state, submission),
        "pending_answer_submission": submission.safe_dict(),
    }
    if update:
        # Preserve only the identity metadata used by the graph contract when
        # a client included it as a Command update.
        for key in ("identity", "identity_digest"):
            if key in update:
                merged[key] = update[key]
    return Command(
        graph=command.graph,
        update=merged,
        # Only the random hand-off token may enter LangGraph's pending write.
        # The respondent answer remains in the process-local transport store
        # until ``await_answer`` consumes it.
        resume=token,
        goto=command.goto,
    )


def _saved_state_sync(
    graph: CompiledStateGraph | None, thread_id: str
) -> Mapping[str, Any] | None:
    """Resolve a checkpoint before accepting an initial Mapping input."""

    if graph is None or getattr(graph, "checkpointer", None) is None:
        return None
    try:
        snapshot = graph.get_state({"configurable": {"thread_id": thread_id}})
    except Exception as exc:
        # Async savers intentionally reject sync access.  Do not silently
        # treat that as an empty thread: doing so could let an initial Mapping
        # overwrite a thread whose checkpoint was simply unreadable here.
        if type(getattr(graph, "checkpointer", None)).__module__.endswith(".aio"):
            raise GraphServerValidationError(
                "async_checkpointer_requires_async_api"
            ) from exc
        raise GraphServerValidationError("graph checkpoint unavailable") from exc
    values = snapshot.values if snapshot is not None else None
    return values if isinstance(values, Mapping) and values else None


async def _saved_state_async(
    graph: CompiledStateGraph | None, thread_id: str
) -> Mapping[str, Any] | None:
    """Async counterpart of :func:`_saved_state_sync`."""

    if graph is None or getattr(graph, "checkpointer", None) is None:
        return None
    try:
        snapshot = await graph.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
    except Exception as exc:
        raise GraphServerValidationError("graph checkpoint unavailable") from exc
    values = snapshot.values if snapshot is not None else None
    return values if isinstance(values, Mapping) and values else None


def _canonical_initial_state(
    state: Mapping[str, Any],
    request: Mapping[str, Any],
    config: Mapping[str, Any] | None,
    *,
    thread_id: str,
    saved: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Validate a new request and return a fresh, allowlisted GraphState."""

    supplied_run_id = state.get("run_id")
    request_run_id = request.get("run_id")
    if (
        supplied_run_id is not None
        and request_run_id is not None
        and str(supplied_run_id) != str(request_run_id)
    ):
        raise GraphServerValidationError("graph run identity mismatch")
    run_id = str(supplied_run_id or request_run_id or thread_id)
    normalized_request = dict(request)
    normalized_request["run_id"] = run_id
    try:
        normalized_request = prepare_replay_request(normalized_request, thread_id)
    except ReplayCaseHandoffError as exc:
        raise GraphServerValidationError(exc.code) from exc
    original_token = request.get("case_token")
    fresh_token = normalized_request.get("case_token")
    saved_request_value = saved.get("request") if isinstance(saved, Mapping) else None
    saved_token = (
        saved_request_value.get("case_token")
        if isinstance(saved_request_value, Mapping)
        else None
    )

    def discard_fresh_token() -> None:
        if (
            is_replay_case_token(fresh_token)
            and fresh_token != original_token
            and fresh_token != saved_token
        ):
            discard_replay_case_handoff(fresh_token, thread_id=thread_id)

    # Validate any caller-provided identity candidate, but never use it as
    # the state that gets passed into the graph.  The canonical server-derived
    # identity below is the only identity persisted by this boundary.
    candidate_state = dict(state)
    candidate_state["thread_id"] = thread_id
    candidate_state["run_id"] = run_id
    candidate_state["request"] = normalized_request
    try:
        expected = _assert_identity(
            candidate_state, normalized_request, config, run_id=run_id
        )
    except BaseException:
        discard_fresh_token()
        raise

    if saved is not None:
        # Resolve and validate the saved identity before rejecting a repeated
        # Mapping invocation.  This makes the failure fail-closed while
        # ensuring no caller field can overwrite the checkpoint.
        saved_request = saved.get("request")
        if not isinstance(saved_request, Mapping):
            discard_fresh_token()
            raise GraphServerValidationError("graph_identity_missing")
        saved_run_id = str(saved.get("run_id") or saved_request.get("run_id") or thread_id)
        try:
            saved_expected = _assert_identity(
                saved, saved_request, config, run_id=saved_run_id
            )
        except BaseException:
            discard_fresh_token()
            raise
        if saved_expected != expected:
            discard_fresh_token()
            raise GraphServerValidationError("graph identity mismatch")
        # A repeated initial Mapping is rejected without mutating the saved
        # thread.  If this request created a fresh replay capability, release
        # that transient entry because it cannot be used by the rejected run.
        discard_fresh_token()
        raise GraphServerValidationError("graph thread already exists")

    return {
        "thread_id": thread_id,
        "run_id": run_id,
        "request": normalized_request,
        "identity": expected.to_dict(),
        "identity_digest": expected.digest,
    }


def _prepare_server_input(
    value: Any,
    config: Mapping[str, Any] | None,
    *,
    graph: CompiledStateGraph | None = None,
) -> tuple[Any, Mapping[str, Any] | None]:
    """Validate/normalize one initial or resume graph input.

    The second return value is ``None`` for an ordinary invocation and a
    saved safe state for an idempotent duplicate submission.
    """

    if isinstance(value, Command):
        # LangGraph Command resumes start at the interrupted node, so this
        # boundary must inspect the saved checkpoint before delegating.
        thread_id = _configurable(config).get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            raise GraphServerValidationError("invalid_thread_id")
        raise GraphServerValidationError(
            "server resume requires a graph-bound checkpointer"
        )
    if not isinstance(value, Mapping):
        raise GraphServerValidationError("invalid_graph_request")
    state, request = _state_request(value)
    thread_id = _transport_thread_id(state, config)
    saved = _saved_state_sync(graph, thread_id)
    return _canonical_initial_state(
        state,
        request,
        config,
        thread_id=thread_id,
        saved=saved,
    ), None


async def _prepare_server_input_async(
    value: Any,
    config: Mapping[str, Any] | None,
    *,
    graph: CompiledStateGraph | None = None,
) -> tuple[Any, Mapping[str, Any] | None]:
    """Async input boundary using the checkpointer's async state API."""

    if isinstance(value, Command):
        thread_id = _configurable(config).get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            raise GraphServerValidationError("invalid_thread_id")
        raise GraphServerValidationError(
            "server resume requires a graph-bound checkpointer"
        )
    if not isinstance(value, Mapping):
        raise GraphServerValidationError("invalid_graph_request")
    state, request = _state_request(value)
    thread_id = _transport_thread_id(state, config)
    saved = await _saved_state_async(graph, thread_id)
    return _canonical_initial_state(
        state,
        request,
        config,
        thread_id=thread_id,
        saved=saved,
    ), None


def _prepare_server_resume(
    graph: CompiledStateGraph,
    command: Command,
    config: Mapping[str, Any] | None,
) -> tuple[Command | None, Mapping[str, Any] | None]:
    thread_id = _configurable(config).get("thread_id")
    if not isinstance(thread_id, str) or not thread_id:
        raise GraphServerValidationError("invalid_thread_id")
    saved = _saved_state_sync(graph, thread_id)
    if not isinstance(saved, Mapping) or not saved:
        raise GraphServerValidationError("graph thread not found")
    return _prepare_server_resume_saved(command, config, thread_id=thread_id, saved=saved)


def _prepare_server_resume_saved(
    command: Command,
    config: Mapping[str, Any] | None,
    *,
    thread_id: str,
    saved: Mapping[str, Any],
) -> tuple[Command | None, Mapping[str, Any] | None]:
    """Validate one resume against an already-resolved checkpoint."""

    saved_thread = saved.get("thread_id")
    if saved_thread is not None and str(saved_thread) != thread_id:
        raise GraphServerValidationError("graph thread identity mismatch")
    request = saved.get("request")
    if not isinstance(request, Mapping):
        raise GraphServerValidationError("graph_identity_missing")
    run_id = str(saved.get("run_id") or request.get("run_id") or thread_id)
    if request.get("operation") in {"tool_replay", "single_turn_replay"}:
        case_token = request.get("case_token")
        if not isinstance(case_token, str) or not has_replay_case_handoff(
            thread_id, case_token
        ):
            raise GraphServerValidationError("replay_case_handoff_unavailable")
    expected = _assert_identity(saved, request, config, run_id=run_id)
    value = command.resume
    # ``CompiledStateGraph.invoke`` delegates to ``self.stream`` internally.
    # The stream override therefore sees the already-normalized Command a
    # second time.  Recognize our process-local token and preserve it without
    # parsing it as an AnswerSubmission (or allocating a second hand-off).
    if isinstance(value, str) and has_answer_handoff(thread_id, value):
        return command, None
    try:
        submission = AnswerSubmission.from_value(value, allow_legacy_string=False)
    except (TypeError, ValueError) as exc:
        raise GraphServerValidationError("invalid_answer_submission") from exc
    if submission.thread_id is not None and submission.thread_id != thread_id:
        raise GraphServerValidationError("graph thread identity mismatch")
    if submission.run_id is not None and submission.run_id != run_id:
        raise GraphServerValidationError("graph run identity mismatch")
    if submission.identity_digest is not None and submission.identity_digest != expected.digest:
        raise GraphServerValidationError("graph identity mismatch")
    submission_identity, submission_digest = _submission_identity(value)
    if submission_identity is not None and submission_identity != expected:
        raise GraphServerValidationError("graph identity mismatch")
    if submission_digest is not None and submission_digest != expected.digest:
        raise GraphServerValidationError("graph identity mismatch")
    previous = _submission_record(saved, submission.submission_id)
    if previous is not None:
        # The raw answer is deliberately not persisted, so a repeated
        # submission ID for the same question is idempotent even when its raw
        # answer differs.  A question change is observable from the safe
        # receipt and is a stable conflict.
        if previous.get("question_id") == submission.question_id:
            return None, saved
        raise GraphServerValidationError("submission_id_conflict")
    current_question_id = _pending_question_id(saved)
    if current_question_id is None:
        raise GraphServerValidationError("answer_not_expected")
    if submission.question_id != current_question_id:
        raise GraphServerValidationError("stale_answer_submission")
    try:
        token = put_answer_handoff(
            thread_id,
            submission.to_dict(include_answer=True),
        )
    except (TypeError, ValueError) as exc:
        raise GraphServerValidationError("answer_handoff_unavailable") from exc
    return _command_with_submission(command, submission, saved, token), None


async def _prepare_server_resume_async(
    graph: CompiledStateGraph,
    command: Command,
    config: Mapping[str, Any] | None,
) -> tuple[Command | None, Mapping[str, Any] | None]:
    thread_id = _configurable(config).get("thread_id")
    if not isinstance(thread_id, str) or not thread_id:
        raise GraphServerValidationError("invalid_thread_id")
    saved = await _saved_state_async(graph, thread_id)
    if not isinstance(saved, Mapping) or not saved:
        raise GraphServerValidationError("graph thread not found")
    return _prepare_server_resume_saved(
        command,
        config,
        thread_id=thread_id,
        saved=saved,
    )


def _server_resume_or_initial(
    graph: CompiledStateGraph,
    value: Any,
    config: Mapping[str, Any] | None,
) -> tuple[Any, Mapping[str, Any] | None]:
    if isinstance(value, Command):
        return _prepare_server_resume(graph, value, config)
    return _prepare_server_input(value, config, graph=graph)


async def _server_resume_or_initial_async(
    graph: CompiledStateGraph,
    value: Any,
    config: Mapping[str, Any] | None,
) -> tuple[Any, Mapping[str, Any] | None]:
    if isinstance(value, Command):
        return await _prepare_server_resume_async(graph, value, config)
    return await _prepare_server_input_async(value, config, graph=graph)


def _discard_prepared_handoff(
    prepared: Any, config: Mapping[str, Any] | None
) -> None:
    """Drop a token when graph execution fails before await_answer consumes it."""

    token = getattr(prepared, "resume", None)
    thread_id = _configurable(config).get("thread_id")
    if isinstance(token, str) and isinstance(thread_id, str):
        discard_answer_handoff(token, thread_id=thread_id)
    if isinstance(prepared, Mapping) and isinstance(thread_id, str):
        request = prepared.get("request")
        case_token = request.get("case_token") if isinstance(request, Mapping) else None
        if is_replay_case_token(case_token):
            discard_replay_case_handoff(case_token, thread_id=thread_id)


class _ValidatedServerGraph(CompiledStateGraph):
    """A compiled graph with a narrow Agent Server transport guard.

    This remains a ``Pregel``/``CompiledStateGraph`` instance so the Agent
    Server can inject its checkpointer and inspect the topology.  The guard
    is deliberately implemented at all execution entry points used by the
    server.  In particular, a native ``Command(resume=...)`` skips graph
    START nodes, so validating only ``bootstrap_and_validate`` is insufficient
    for a resume request.
    """

    def invoke(self, input: Any, config: Mapping[str, Any] | None = None, *args: Any, **kwargs: Any) -> Any:
        prepared, duplicate = _server_resume_or_initial(self, input, config)
        if duplicate is not None:
            return dict(duplicate)
        try:
            return super().invoke(prepared, config=config, *args, **kwargs)
        except Exception:
            _discard_prepared_handoff(prepared, config)
            raise

    async def ainvoke(
        self, input: Any, config: Mapping[str, Any] | None = None, *args: Any, **kwargs: Any
    ) -> Any:
        prepared, duplicate = await _server_resume_or_initial_async(self, input, config)
        if duplicate is not None:
            return dict(duplicate)
        try:
            return await super().ainvoke(prepared, config=config, *args, **kwargs)
        except Exception:
            _discard_prepared_handoff(prepared, config)
            raise

    def stream(
        self, input: Any, config: Mapping[str, Any] | None = None, *args: Any, **kwargs: Any
    ) -> Iterator[Any]:
        prepared, duplicate = _server_resume_or_initial(self, input, config)
        if duplicate is not None:
            yield {
                "kind": "answer_submission_duplicate",
                "status": str(duplicate.get("status", "paused")),
                "phase": str(duplicate.get("phase", "")),
            }
            return
        try:
            yield from super().stream(prepared, config=config, *args, **kwargs)
        except Exception:
            _discard_prepared_handoff(prepared, config)
            raise
        finally:
            _discard_prepared_handoff(prepared, config)

    async def astream(
        self, input: Any, config: Mapping[str, Any] | None = None, *args: Any, **kwargs: Any
    ) -> AsyncIterator[Any]:
        prepared, duplicate = await _server_resume_or_initial_async(self, input, config)
        if duplicate is not None:
            yield {
                "kind": "answer_submission_duplicate",
                "status": str(duplicate.get("status", "paused")),
                "phase": str(duplicate.get("phase", "")),
            }
            return
        try:
            async for item in super().astream(prepared, config=config, *args, **kwargs):
                yield item
        except Exception:
            _discard_prepared_handoff(prepared, config)
            raise
        finally:
            _discard_prepared_handoff(prepared, config)

    async def astream_events(
        self, input: Any, config: Mapping[str, Any] | None = None, *args: Any, **kwargs: Any
    ) -> AsyncIterator[Any]:
        prepared, duplicate = await _server_resume_or_initial_async(self, input, config)
        if duplicate is not None:
            # ``astream_events`` is an operator-facing LangChain surface.  Do
            # not return the saved state as an event because it may contain a
            # private domain checkpoint.
            yield {
                "event": "on_custom_event",
                "name": "answer_submission_duplicate",
                "data": {"kind": "answer_submission_duplicate"},
            }
            return
        try:
            async for item in super().astream_events(prepared, config=config, *args, **kwargs):
                yield item
        except Exception:
            _discard_prepared_handoff(prepared, config)
            raise
        finally:
            _discard_prepared_handoff(prepared, config)


def _validated_graph(base: CompiledStateGraph) -> CompiledStateGraph:
    """Clone ``base`` as a first-class compiled graph subclass.

    ``Pregel.copy`` (used by Agent Server to attach its managed checkpointer)
    preserves ``self.__class__`` and reconstructs it from ``__dict__``.  A
    shallow object clone here therefore keeps the normal server lifecycle and
    lets subsequent ``copy(update=...)`` calls retain the guard.
    """

    graph = object.__new__(_ValidatedServerGraph)
    graph.__dict__.update(base.__dict__)
    return graph


def _server_runner(state: Mapping[str, Any]) -> dict[str, Any]:
    """Execute the supported replay contract inside Agent Server.

    This second guard protects callers that construct the graph through
    ``build_graph(_server_runner)`` in tests or tooling instead of importing
    the validated export below.  The exported graph performs the same check
    before entering this node, so a normal server request fails before any
    provider or tool work.
    """

    request = state.get("request", {})
    if not isinstance(request, Mapping):
        return {"status": "failed", "failure_code": "invalid_graph_request", "state": {"phase": "failed"}}
    try:
        run_id = str(state.get("run_id") or request.get("run_id") or "")
        expected = server_graph_identity(request, run_id=run_id)
        supplied = state.get("identity")
        if not isinstance(supplied, Mapping):
            return {
                "status": "failed",
                "failure_code": "graph_identity_missing",
                "state": {"phase": "failed"},
            }
        actual = _identity_from_value(supplied)
        if actual != expected or state.get("identity_digest") != expected.digest:
            return {
                "status": "failed",
                "failure_code": "graph_identity_mismatch",
                "state": {"phase": "failed"},
            }
    except GraphServerValidationError as exc:
        return {
            "status": "failed",
            "failure_code": exc.code,
            "state": {"phase": "failed"},
        }
    if request.get("operation") == "live_assessment":
        from .live import run_live_assessment

        return run_live_assessment(state)  # type: ignore[arg-type]
    if request.get("operation") == "tool_replay":
        from .replay import run_replay_assessment

        return run_replay_assessment(state)  # type: ignore[arg-type]

    if request.get("operation") != "tool_replay":
        return {
            "status": "failed",
            "failure_code": "unsupported_graph_operation",
            "state": {"phase": "failed"},
        }
    from .replay import run_replay_assessment

    # The server uses the same compiled, one-step replay runner as local
    # graph execution.  ``_state_request`` has already supplied the frozen
    # question bank and normalized this transport alias to ``tool_replay``.
    return run_replay_assessment(state)  # type: ignore[arg-type]


# Stable import target for ``langgraph dev`` / Agent Server configuration.
graph = _validated_graph(build_graph(_server_runner))

__all__ = ["GraphServerValidationError", "graph", "server_graph_identity"]
