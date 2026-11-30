"""Small, observable nodes for the A1 LangGraph lifecycle.

The nodes in this module deliberately own *orchestration* concerns only:
validation at the graph boundary, human input hand-off, result normalization,
and safe persistence.  Assessment semantics still live in ``ToolExecutor``
and ``AssessmentPolicy``.  LangGraph owns the lifecycle loop and invokes the
injected runner for one provider or domain action at each applicable node;
the runner does not own routing or execute an entire assessment loop.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
from threading import Lock, Timer
from typing import Any, Sequence

from langgraph.config import get_stream_writer
from langgraph.types import interrupt

from .transport import (
    consume_answer_handoff,
    discard_replay_case_handoff,
    is_answer_handoff_token,
    is_replay_case_token,
)
from .state import (
    GRAPH_AUDIT_SCHEMA_VERSION,
    GRAPH_SCHEMA_VERSION,
    AnswerSubmission,
    GraphIdentity,
    GraphState,
    safe_event,
)


GraphRunner = Callable[[GraphState], Any]

# Keys which may carry respondent-authored or provider-private prose.  Domain
# checkpoints use ``[redacted]`` so their shape remains useful for recovery;
# graph result projections omit these keys entirely.
_PRIVATE_KEYS = frozenset({
    "answer",
    "answer_text",
    "text",
    "source_quote",
    "message",
    "raw",
    "payload",
    "reasoning",
    "response_metadata",
    "additional_kwargs",
    "_graph_private_answer",
})


@dataclass(frozen=True, slots=True)
class GraphNodeDependencies:
    """Per-compiled-graph dependencies.

    A runner is deliberately a callable rather than a serialized object.  It
    is resolved once when the graph is built and never enters GraphState.
    """

    runner: GraphRunner
    # Interrupt resumes must not make an answer durable graph state.  These
    # hand-offs live only for the current invocation and are keyed by thread
    # so concurrent graph runs never share respondent input.
    answer_handoffs: dict[str, Any] = field(default_factory=dict)
    _answer_handoffs_lock: Lock = field(
        default_factory=Lock,
        repr=False,
        compare=False,
    )
    max_age_seconds: float = field(default=120, repr=False, compare=False)
    # Provider tool-call arguments may include respondent-authored source
    # spans.  Keep the original call only for the current transaction; the
    # graph-visible pending call is always a scrubbed projection.  This is
    # initialized internally so the legacy positional constructor shape
    # (runner, answer_handoffs, lock) remains compatible.
    tool_call_handoffs: dict[str, tuple[dict[str, Any], ...]] = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )
    _answer_expiry_timers: dict[str, Timer] = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )
    _tool_call_expiry_timers: dict[str, Timer] = field(
        default_factory=dict,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        if self.max_age_seconds <= 0:
            raise ValueError("handoff max_age_seconds must be positive")

    @staticmethod
    def _cancel_timer(timers: dict[str, Timer], thread_id: str) -> None:
        timer = timers.pop(thread_id, None)
        if timer is not None:
            timer.cancel()

    def _start_expiry_timer(
        self,
        thread_id: str,
        *,
        timers: dict[str, Timer],
        values: dict[str, Any],
    ) -> None:
        self._cancel_timer(timers, thread_id)
        timer: Timer

        def expire() -> None:
            with self._answer_handoffs_lock:
                if timers.get(thread_id) is not timer:
                    return
                timers.pop(thread_id, None)
                values.pop(thread_id, None)

        timer = Timer(self.max_age_seconds, expire)
        timer.daemon = True
        timers[thread_id] = timer
        timer.start()

    def put_answer(self, thread_id: str, answer: Any) -> None:
        """Store one answer for a valid thread until its model call starts.

        The mapping is intentionally transient and graph-local.  The lock
        makes the put/peek/consume lifecycle safe when an Agent Server graph
        handles different threads concurrently; all operations remain scoped
        to the supplied thread key.
        """

        if not thread_id:
            return
        with self._answer_handoffs_lock:
            self.answer_handoffs[thread_id] = answer
            self._start_expiry_timer(
                thread_id,
                timers=self._answer_expiry_timers,
                values=self.answer_handoffs,
            )

    def peek_answer(self, thread_id: str) -> Any:
        """Read a pending answer without extending its lifetime."""

        if not thread_id:
            return None
        with self._answer_handoffs_lock:
            return self.answer_handoffs.get(thread_id)

    def consume_answer(self, thread_id: str) -> Any:
        """Atomically take an answer, ensuring it can be delivered once."""

        if not thread_id:
            return None
        with self._answer_handoffs_lock:
            value = self.answer_handoffs.pop(thread_id, None)
            self._cancel_timer(self._answer_expiry_timers, thread_id)
            return value

    def discard_answer(self, thread_id: str) -> None:
        """Remove an answer on every rejected, failed, or terminal path."""

        if not thread_id:
            return
        with self._answer_handoffs_lock:
            self.answer_handoffs.pop(thread_id, None)
            self._cancel_timer(self._answer_expiry_timers, thread_id)

    def put_tool_calls(self, thread_id: str, calls: Any) -> None:
        """Hold provider calls privately until normalization/transaction."""

        if not thread_id or not isinstance(calls, (list, tuple)):
            return
        private_calls = tuple(
            deepcopy(dict(call))
            for call in calls
            if isinstance(call, Mapping)
        )
        if not private_calls:
            return
        with self._answer_handoffs_lock:
            self.tool_call_handoffs[thread_id] = private_calls
            self._start_expiry_timer(
                thread_id,
                timers=self._tool_call_expiry_timers,
                values=self.tool_call_handoffs,
            )

    def peek_tool_calls(self, thread_id: str) -> tuple[dict[str, Any], ...]:
        """Read private provider calls without exposing them to GraphState."""

        if not thread_id:
            return ()
        with self._answer_handoffs_lock:
            return tuple(deepcopy(self.tool_call_handoffs.get(thread_id, ())))

    def discard_tool_calls(self, thread_id: str) -> None:
        """Drop private provider calls after a transaction or failure."""

        if not thread_id:
            return
        with self._answer_handoffs_lock:
            self.tool_call_handoffs.pop(thread_id, None)
            self._cancel_timer(self._tool_call_expiry_timers, thread_id)


def _thread_id(state: GraphState) -> str:
    """Return the graph thread key used for transient answer hand-offs."""

    return str(state.get("thread_id") or state.get("run_id") or "")


def _discard_replay_case(state: GraphState) -> None:
    request = state.get("request")
    token = request.get("case_token") if isinstance(request, Mapping) else None
    if is_replay_case_token(token):
        discard_replay_case_handoff(token, thread_id=_thread_id(state))


def _emit(event: Mapping[str, Any]) -> None:
    """Write a custom event when running under LangGraph.

    Unit callers may invoke a node outside a graph execution context.  The
    stream writer is unavailable there, so observability must not make pure
    state transition tests fail.
    """

    try:
        get_stream_writer()(dict(event))
    except Exception:
        return


def _events(state: GraphState, event: Mapping[str, Any]) -> list[dict[str, Any]]:
    current = state.get("events", ())
    result = [dict(item) for item in current if isinstance(item, Mapping)]
    result.append(dict(event))
    return result


def _node_update(
    state: GraphState,
    node: str,
    *,
    phase: str | None = None,
    status: str | None = None,
    message: str = "",
) -> dict[str, Any]:
    """Return a common node marker and emit its safe lifecycle event."""

    event = safe_event(
        "graph_node",
        phase=phase or str(state.get("orchestration_phase", node)),
        status=status or str(state.get("status", "")),
        message=node if not message else message,
    )
    _emit(event)
    return {
        "node": node,
        **({"orchestration_phase": phase} if phase is not None else {}),
        **({"status": status} if status is not None else {}),
        "events": _events(state, event),
    }


def _strip_request(request: Any) -> dict[str, Any]:
    """Remove the current answer from a private request hand-off."""

    if not isinstance(request, Mapping):
        return {}
    return {
        str(key): value
        for key, value in request.items()
        if str(key) not in _PRIVATE_KEYS and str(key) not in {
            "_graph_action",
            "_graph_tool_call",
        }
    }


def _private_answer_value(value: Any) -> Any:
    """Extract a transport answer while keeping the envelope opaque."""

    if isinstance(value, AnswerSubmission):
        return value.to_dict(include_answer=True)
    if isinstance(value, Mapping):
        # Keep only the fields understood by ``AnswerSubmission``.  This
        # prevents arbitrary request metadata from crossing the provider
        # boundary while allowing the server's structured resume payload.
        return {
            str(key): value[key]
            for key in (
                "schema_version",
                "version",
                "question_id",
                "submission_id",
                "answer",
                "thread_id",
                "run_id",
                "identity_digest",
            )
            if key in value
        }
    return value


def _runner_call(
    state: GraphState,
    dependencies: GraphNodeDependencies,
    action: str,
    *,
    answer: Any = None,
) -> Any:
    """Invoke one injected action with private, non-checkpointed context."""

    runner_state = dict(state)
    runner_state["_graph_action"] = action
    if answer is not None:
        private = _private_answer_value(answer)
        runner_state["_graph_private_answer"] = private
        # Compatibility runners from the parity suite still read the old
        # private request field.  This copy exists only for the duration of
        # the call and is stripped from every graph update.
        request = dict(state.get("request", {})) if isinstance(state.get("request"), Mapping) else {}
        if isinstance(private, Mapping) and "answer" in private:
            request["answer"] = private["answer"]
        elif isinstance(private, str):
            request["answer"] = private
        runner_state["request"] = request
    return dependencies.runner(runner_state)


def _runner_mapping(value: Any) -> dict[str, Any] | None:
    if hasattr(value, "to_dict"):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        return None
    # A runner must not return arbitrary SDK objects or an answer-bearing
    # request into graph state.  The recursive projection also handles a
    # provider adapter returning a mapping with message/tool calls.  A domain
    # checkpoint is retained as a separately scrubbed internal hand-off so
    # the persist node can carry it forward; it is removed from the public
    # result projection before a terminal/interrupt checkpoint is written.
    if value.get("outcome") == "provider_response":
        projected = {
            key: _safe_result(value[key])
            for key in (
                "outcome",
                "status",
                "tool_calls",
                "allowed_tool_names",
                "state",
                "retryable",
                "failure_code",
                "failure_message",
                "provider_attempt",
            )
            if key in value
        }
    else:
        projected = dict(_safe_result(value))
    checkpoint = value.get("_domain_checkpoint")
    if isinstance(checkpoint, Mapping):
        projected["_domain_checkpoint"] = _safe_checkpoint(checkpoint)
    return projected


def _private_tool_call(
    state: GraphState,
    dependencies: GraphNodeDependencies | None,
    call: Any,
) -> Any:
    """Recover the original provider call for the transaction boundary."""

    if dependencies is None:
        return call
    call_id = call.get("call_id") if isinstance(call, Mapping) else None
    for candidate in dependencies.peek_tool_calls(_thread_id(state)):
        if call_id is None or candidate.get("call_id") == call_id:
            return candidate
    return call


def _is_submit_turn_decision(call: Any) -> bool:
    return isinstance(call, Mapping) and call.get("name") == "submit_turn_decision"


def _has_private_tool_call(
    state: GraphState,
    dependencies: GraphNodeDependencies,
    call: Mapping[str, Any],
) -> bool:
    call_id = call.get("call_id")
    return any(
        call_id is None or candidate.get("call_id") == call_id
        for candidate in dependencies.peek_tool_calls(_thread_id(state))
    )


def _result_state(value: Mapping[str, Any]) -> Mapping[str, Any] | None:
    nested = value.get("state")
    return nested if isinstance(nested, Mapping) else None


# The audit is intentionally narrower than the graph result.  Keeping the
# allowlist here makes it difficult for a future provider adapter to
# accidentally persist arguments, answer text, or source metadata while
# adding a new diagnostic field.
_AUDIT_TOOL_NAMES = frozenset(
    {
        "select_question",
        "record_information_observations",
        "submit_turn_decision",
        "finalize_assessment",
    }
)
_AUDIT_ORIGINS = frozenset({"agent", "availability_retry", "runtime_replay"})
_AUDIT_OPERATION_NAMES = frozenset({"tool_replay", "single_turn_replay"})
_AUDIT_PROGRESS_IGNORED_KEYS = frozenset(
    {
        # These fields describe the audit/checkpoint machinery itself rather
        # than a semantic change to the assessment state.
        "checkpoint_history",
        "provider_telemetry",
        "tool_call_log",
        "decision_attempts",
        "created_sequence",
        "decided_sequence",
    }
)


def _audit_entries(state: GraphState) -> list[dict[str, Any]]:
    value = state.get("evaluation_audit", ())
    if not isinstance(value, (list, tuple)):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _domain_state_for_audit(state: GraphState) -> Mapping[str, Any]:
    result = state.get("result")
    if isinstance(result, Mapping) and isinstance(result.get("state"), Mapping):
        return result["state"]
    checkpoint = state.get("domain_checkpoint")
    if isinstance(checkpoint, Mapping) and isinstance(checkpoint.get("state"), Mapping):
        return checkpoint["state"]
    return {}


def _audit_phase(
    state: GraphState,
    value: Mapping[str, Any] | None = None,
) -> str:
    domain = _domain_state_for_audit(state)
    if not domain and isinstance(value, Mapping) and isinstance(value.get("state"), Mapping):
        domain = value["state"]
    phase = domain.get("phase")
    if isinstance(phase, str) and phase:
        return phase
    phase = state.get("phase")
    return phase if isinstance(phase, str) and phase else "unknown"


def _audit_action_stage_id(
    state: GraphState,
    value: Mapping[str, Any] | None = None,
) -> str:
    """Derive a stable opaque ID for one semantic action stage.

    Provider availability retries and decision repairs must remain attached to
    the same stage.  Turn IDs and question IDs are already opaque runtime
    identifiers; hashing the tuple also avoids making the audit depend on a
    respondent identifier's spelling.
    """

    domain = _domain_state_for_audit(state)
    if not domain and isinstance(value, Mapping) and isinstance(value.get("state"), Mapping):
        domain = value["state"]
    turn = domain.get("current_turn")
    turn_id = turn.get("turn_id") if isinstance(turn, Mapping) else None
    pending = domain.get("pending_question_ids", ())
    question_id = pending[0] if isinstance(pending, (list, tuple)) and pending else None
    answered = domain.get("answered_question_ids", ())
    answered_count = len(answered) if isinstance(answered, (list, tuple)) else 0
    token = turn_id or question_id or f"count:{answered_count}"
    payload = f"{_audit_phase(state, value)}\0{token}".encode("utf-8")
    return f"stage_{hashlib.sha256(payload).hexdigest()[:20]}"


def _audit_origin(state: GraphState) -> str:
    request = state.get("request")
    operation = request.get("operation") if isinstance(request, Mapping) else None
    if operation in _AUDIT_OPERATION_NAMES:
        return "runtime_replay"
    if state.get("orchestration_outcome") == "provider_retry":
        return "availability_retry"
    attempt = state.get("provider_attempt")
    if isinstance(attempt, int) and not isinstance(attempt, bool) and attempt > 0:
        return "availability_retry"
    return "agent"


def _audit_allowed_names(
    state: GraphState,
    value: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    supplied = value.get("allowed_tool_names") if isinstance(value, Mapping) else None
    if isinstance(supplied, (list, tuple)):
        names = tuple(name for name in supplied if isinstance(name, str) and name)
        if names:
            return names
    domain = _domain_state_for_audit(state)
    phase = domain.get("phase")
    config = domain.get("runtime_policy_config")
    shadow = isinstance(config, Mapping) and config.get("shadow_observation_mode") is True
    if phase == "selecting_seed":
        return ("select_question",)
    if phase == "analyzing":
        return (
            ("record_information_observations", "submit_turn_decision")
            if shadow
            else ("submit_turn_decision",)
        )
    if phase == "finalizing":
        return ("finalize_assessment",)
    return ()


def _audit_call_projection(
    call: Mapping[str, Any],
    *,
    allowed: tuple[str, ...],
    emitted_count: int,
    origin: str,
) -> dict[str, Any]:
    name = call.get("name", call.get("tool_name"))
    name = name if isinstance(name, str) and name else None
    call_id = call.get("call_id", call.get("id"))
    call_id = call_id if isinstance(call_id, str) and call_id else None
    selection_legal = emitted_count == 1 and name is not None and name in allowed
    return {
        "call_id": call_id,
        "tool_name": name,
        "selection_legal": bool(selection_legal),
        # Filled at the validate_action boundary.  Unknown tools remain N/A
        # (None), rather than being incorrectly counted as invalid params.
        "arguments_valid": None,
        "outcome": None,
        "error_code": None,
        "state_progressed": None,
        "origin": origin,
    }


def _json_schema_value_valid(value: Any, schema: Mapping[str, Any]) -> bool:
    """Validate the small provider tool schemas without a runtime dependency.

    The production executor remains the semantic source of truth.  This
    validator is deliberately limited to the JSON-Schema vocabulary used by
    ``single_turn_tool_definitions`` and is used only for the evaluator's
    parameter-validity projection (including wrong-phase calls).
    """

    expected = schema.get("type")
    expected_types = (
        tuple(expected)
        if isinstance(expected, (list, tuple))
        else (expected,)
        if expected is not None
        else ()
    )
    if expected_types:
        type_ok = any(
            (
                candidate == "null" and value is None
            )
            or (
                candidate == "object" and isinstance(value, Mapping)
            )
            or (
                candidate == "array" and isinstance(value, list)
            )
            or (
                candidate == "string" and isinstance(value, str)
            )
            or (
                candidate == "boolean" and isinstance(value, bool)
            )
            or (
                candidate == "integer"
                and isinstance(value, int)
                and not isinstance(value, bool)
            )
            or (
                candidate == "number"
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            )
            for candidate in expected_types
        )
        if not type_ok:
            return False
    enum = schema.get("enum")
    if isinstance(enum, (list, tuple)) and value not in enum:
        return False
    if isinstance(value, str):
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            return False
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            return False
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            import re

            if re.fullmatch(pattern, value) is None:
                return False
    if isinstance(value, list):
        if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            return False
        if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
            return False
        item_schema = schema.get("items")
        if isinstance(item_schema, Mapping) and not all(
            _json_schema_value_valid(item, item_schema) for item in value
        ):
            return False
    if isinstance(value, Mapping):
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            properties = {}
        required = schema.get("required", ())
        if isinstance(required, (list, tuple)) and any(key not in value for key in required):
            return False
        if schema.get("additionalProperties") is False and any(
            key not in properties for key in value
        ):
            return False
        for key, child in value.items():
            child_schema = properties.get(key)
            if isinstance(child_schema, Mapping) and not _json_schema_value_valid(child, child_schema):
                return False
    return True


def _audit_arguments_schema_valid(call: Mapping[str, Any]) -> bool:
    name = call.get("name", call.get("tool_name"))
    arguments = call.get("arguments", call.get("input", {}))
    if not isinstance(name, str) or name not in _AUDIT_TOOL_NAMES:
        return False
    if not isinstance(arguments, Mapping):
        return False
    try:
        from ..tools import single_turn_tool_definitions

        definition = next(
            item
            for item in single_turn_tool_definitions()
            if item.get("name") == name
        )
        parameters = definition.get("parameters")
        return isinstance(parameters, Mapping) and _json_schema_value_valid(arguments, parameters)
    except Exception:
        return False


def _audit_opportunity(
    state: GraphState,
    value: Mapping[str, Any] | None,
    *,
    outcome: str,
    error_code: str | None = None,
) -> dict[str, Any]:
    """Build one privacy-safe semantic provider opportunity projection."""

    raw_calls = value.get("tool_calls", ()) if isinstance(value, Mapping) else ()
    calls = tuple(item for item in raw_calls if isinstance(item, Mapping)) if isinstance(raw_calls, (list, tuple)) else ()
    allowed = _audit_allowed_names(state, value)
    origin = _audit_origin(state)
    entries = _audit_entries(state)
    stage_id = _audit_action_stage_id(state, value)
    run_id = str(state.get("run_id") or state.get("thread_id") or "")
    sequence = len(entries) + 1
    opaque = hashlib.sha256(
        f"{run_id}\0{stage_id}\0{sequence}".encode("utf-8")
    ).hexdigest()[:20]
    call_projections = [
        _audit_call_projection(
            call,
            allowed=allowed,
            emitted_count=len(calls),
            origin=origin,
        )
        for call in calls
    ]
    first = call_projections[0] if call_projections else None
    return {
        "audit_schema_version": GRAPH_AUDIT_SCHEMA_VERSION,
        "opportunity_id": f"opp_{opaque}",
        "action_stage_id": stage_id,
        "phase": _audit_phase(state, value),
        "allowed_tool_names": list(allowed),
        "emitted_count": len(calls),
        "tool_name": None if first is None else first["tool_name"],
        "call_id": None if first is None else first["call_id"],
        "selection_legal": False if first is None else first["selection_legal"],
        "arguments_valid": None,
        "outcome": outcome,
        "error_code": error_code,
        "state_progressed": False if error_code else None,
        "origin": origin,
        "calls": call_projections,
    }


def _append_audit(update: dict[str, Any], state: GraphState, entry: Mapping[str, Any]) -> None:
    entries = _audit_entries(state)
    # Construct a fresh JSON-shaped value.  This is both a defensive copy and
    # a privacy boundary should this helper ever receive a Mapping subclass.
    entries.append({str(key): deepcopy(value) for key, value in entry.items()})
    update["evaluation_audit"] = entries


def _audit_target_index(
    entries: list[dict[str, Any]],
    *,
    state: GraphState,
    call: Mapping[str, Any] | None = None,
) -> int | None:
    stage = _audit_action_stage_id(state)
    name = call.get("name", call.get("tool_name")) if isinstance(call, Mapping) else None
    call_id = call.get("call_id", call.get("id")) if isinstance(call, Mapping) else None
    for index in range(len(entries) - 1, -1, -1):
        entry = entries[index]
        if entry.get("action_stage_id") != stage:
            continue
        if call_id and entry.get("call_id") == call_id:
            return index
        if name and entry.get("tool_name") == name and entry.get("arguments_valid") is None:
            return index
        if name is None:
            return index
    return None


def _update_audit_validation(
    state: GraphState,
    call: Mapping[str, Any],
    *,
    validation_ok: bool,
    error_code: str | None,
) -> list[dict[str, Any]]:
    entries = _audit_entries(state)
    index = _audit_target_index(entries, state=state, call=call)
    if index is None:
        # A malformed/hand-crafted graph fixture may skip the call_model node;
        # preserve a useful audit rather than silently reporting no calls.
        fallback = _audit_opportunity(
            state,
            {"tool_calls": [call]},
            outcome="action_pending",
        )
        entries.append(fallback)
        index = len(entries) - 1
    entry = dict(entries[index])
    name = call.get("name", call.get("tool_name"))
    recognized = isinstance(name, str) and name in _AUDIT_TOOL_NAMES
    allowed = tuple(item for item in entry.get("allowed_tool_names", ()) if isinstance(item, str))
    schema_valid = _audit_arguments_schema_valid(call) if recognized else False
    # A wrong-phase call is a selection error only.  Its argument shape is
    # still scored independently, so a phase mistake is not double-penalized
    # as an invalid-parameter call.  Unknown tools remain N/A (None).
    argument_value = (
        (schema_valid if name not in allowed else schema_valid and bool(validation_ok))
        if recognized
        else None
    )
    entry["arguments_valid"] = argument_value
    if error_code and entry.get("error_code") is None:
        entry["error_code"] = error_code
    calls = [dict(item) for item in entry.get("calls", ()) if isinstance(item, Mapping)]
    updated_call = False
    for child in calls:
        if child.get("call_id") == call.get("call_id") or (
            not updated_call and child.get("tool_name") == name
        ):
            child["arguments_valid"] = argument_value
            if error_code and child.get("error_code") is None:
                child["error_code"] = error_code
            updated_call = True
            break
    if not updated_call:
        child = _audit_call_projection(
            call,
            allowed=allowed,
            emitted_count=int(entry.get("emitted_count", 1) or 1),
            origin=str(entry.get("origin") or "agent"),
        )
        child["arguments_valid"] = argument_value
        child["error_code"] = error_code
        calls.append(child)
    entry["calls"] = calls
    entries[index] = entry
    return entries


def _progress_signature(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _progress_signature(child)
            for key, child in value.items()
            if str(key) not in _AUDIT_PROGRESS_IGNORED_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_progress_signature(child) for child in value]
    return value


def _domain_progressed(before: GraphState, after: Mapping[str, Any] | None) -> bool:
    before_domain = _domain_state_for_audit(before)
    after_domain = after if isinstance(after, Mapping) else {}
    return _progress_signature(before_domain) != _progress_signature(after_domain)


def _update_audit_transaction(
    state: GraphState,
    pending_calls: Sequence[Mapping[str, Any]],
    value: Mapping[str, Any],
) -> list[dict[str, Any]]:
    entries = _audit_entries(state)
    after_domain = value.get("state")
    progressed = _domain_progressed(state, after_domain if isinstance(after_domain, Mapping) else None)
    results = value.get("tool_results", ())
    result_values = [item for item in results if isinstance(item, Mapping)] if isinstance(results, (list, tuple)) else []
    index = _audit_target_index(
        entries,
        state=state,
        call=pending_calls[0] if pending_calls else None,
    )
    if index is None:
        fallback = _audit_opportunity(
            state,
            {"tool_calls": list(pending_calls)},
            outcome=str(value.get("outcome") or "action_rejected"),
            error_code=(str(value.get("failure_code")) if value.get("failure_code") else None),
        )
        entries.append(fallback)
        index = len(entries) - 1
    entry = dict(entries[index])
    calls = [dict(item) for item in entry.get("calls", ()) if isinstance(item, Mapping)]
    if not calls:
        calls = [
            _audit_call_projection(
                call,
                allowed=tuple(item for item in entry.get("allowed_tool_names", ()) if isinstance(item, str)),
                emitted_count=len(pending_calls),
                origin=str(entry.get("origin") or "agent"),
            )
            for call in pending_calls
        ]
    for call_index, call in enumerate(pending_calls):
        call_id = call.get("call_id", call.get("id"))
        child_index = next(
            (
                index_value
                for index_value, child in enumerate(calls)
                if call_id and child.get("call_id") == call_id
            ),
            call_index if call_index < len(calls) else None,
        )
        if child_index is None:
            calls.append(
                _audit_call_projection(
                    call,
                    allowed=tuple(item for item in entry.get("allowed_tool_names", ()) if isinstance(item, str)),
                    emitted_count=len(pending_calls),
                    origin=str(entry.get("origin") or "agent"),
                )
            )
            child_index = len(calls) - 1
        child = dict(calls[child_index])
        result = result_values[call_index] if call_index < len(result_values) else {}
        ok = result.get("ok") is True
        child["outcome"] = "committed" if ok else "rejected"
        child["error_code"] = result.get("error_code")
        child["state_progressed"] = bool(progressed and call_index == 0 and ok)
        calls[child_index] = child
    entry["calls"] = calls
    entry["outcome"] = str(value.get("outcome") or entry.get("outcome") or "action_rejected")
    entry["error_code"] = value.get("failure_code") or entry.get("error_code")
    entry["state_progressed"] = bool(progressed and result_values and result_values[0].get("ok") is True)
    if result_values:
        entry["tool_name"] = result_values[0].get("name", entry.get("tool_name"))
        entry["call_id"] = result_values[0].get("call_id", entry.get("call_id"))
    entries[index] = entry
    return entries


def _safe_result(value: Any) -> Any:
    """Create a result projection without respondent text or provider bodies."""

    if isinstance(value, Mapping):
        return {
            str(key): _safe_result(child)
            for key, child in value.items()
            if str(key) not in _PRIVATE_KEYS and str(key) != "_domain_checkpoint"
        }
    if isinstance(value, (list, tuple)):
        return [_safe_result(child) for child in value]
    return value


def _safe_checkpoint(value: Any) -> Any:
    """Retain checkpoint shape while replacing private text with a sentinel."""

    if isinstance(value, Mapping):
        return {
            str(key): ("[redacted]" if str(key) in _PRIVATE_KEYS else _safe_checkpoint(child))
            for key, child in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_safe_checkpoint(child) for child in value]
    return value


def _failure(
    state: GraphState,
    node: str,
    code: str,
    *,
    dependencies: GraphNodeDependencies | None = None,
    message: str = "",
    result: Mapping[str, Any] | None = None,
    checkpoint: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a fail-closed update shared by all graph boundaries."""

    # A failed node may be reached before ``call_model`` gets a chance to
    # consume the hand-off (for example, an invalid resume payload or a
    # malformed normalized result).  Clear it before producing the failure
    # update so the dependency container never retains respondent text.
    if dependencies is not None:
        dependencies.discard_answer(_thread_id(state))
        dependencies.discard_tool_calls(_thread_id(state))
    _discard_replay_case(state)

    update = _node_update(
        state,
        node,
        phase="failed",
        status="failed",
        message=node,
    )
    decision_repair_attempt = state.get("decision_repair_attempt", 0)
    if not isinstance(decision_repair_attempt, int) or isinstance(decision_repair_attempt, bool):
        decision_repair_attempt = 0
    update.update(
        {
            "phase": "failed",
            "orchestration_phase": "failed",
            "request": _strip_request(state.get("request", {})),
            "error_code": code,
            # Exception class names are useful diagnostics without copying
            # provider payloads or user input into a checkpoint/event.
            "error_message": message,
            "result": _safe_result(dict(result or state.get("result", {}))),
            "domain_checkpoint": _safe_checkpoint(
                checkpoint if checkpoint is not None else state.get("domain_checkpoint", {})
            ),
            "execution_result": {},
            "execution_checkpoint": {},
            "normalized_result": {},
            "answer_ingested": False,
            "provider_retryable": False,
            "orchestration_outcome": "failed",
            # Keep the durable repair count for terminal diagnostics and
            # checkpoint recovery; only transient action payloads are cleared.
            "decision_repair_attempt": decision_repair_attempt,
            "pending_tool_call": {},
            "pending_tool_calls": [],
            "action_valid": False,
            "validation_result": {},
        }
    )
    failure_event = safe_event(
        "run_failed",
        phase="failed",
        status="failed",
        error_code=code,
    )
    _emit(failure_event)
    update["events"] = _events(state, failure_event)
    return update


def _answer_resubmission_update(
    state: GraphState,
    node: str,
    *,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Return a privacy-safe pause when transient answer context is gone."""

    if dependencies is not None:
        dependencies.discard_answer(_thread_id(state))
        dependencies.discard_tool_calls(_thread_id(state))
    _discard_replay_case(state)
    safe_result = _safe_result(state.get("result", {}))
    result = dict(safe_result) if isinstance(safe_result, Mapping) else {}
    result.update(
        {
            "outcome": "answer_resubmission_required",
            "status": "paused",
            "failure_code": "answer_resubmission_required",
        }
    )
    checkpoint = state.get("execution_checkpoint")
    if not isinstance(checkpoint, Mapping) or not checkpoint:
        checkpoint = state.get("domain_checkpoint", {})
    receipt = state.get("pending_answer_submission")
    safe_receipt = _safe_result(receipt) if isinstance(receipt, Mapping) else {}
    update = _node_update(
        state,
        node,
        phase="awaiting_answer",
        status="paused",
    )
    update.update(
        {
            "phase": "awaiting_answer",
            "orchestration_phase": "awaiting_answer",
            "status": "paused",
            "request": _strip_request(state.get("request", {})),
            "result": result,
            "domain_checkpoint": _safe_checkpoint(checkpoint),
            "execution_result": {},
            "execution_checkpoint": {},
            "normalized_result": {},
            "pending_tool_call": {},
            "pending_tool_calls": [],
            "last_tool_results": [],
            "answer_ingested": False,
            "pending_answer_submission": safe_receipt,
            "provider_retryable": False,
            "provider_error_code": "",
            "orchestration_outcome": "answer_resubmission_required",
            "error_code": "answer_resubmission_required",
            "error_message": "",
            "action_valid": False,
            "validation_result": {},
        }
    )
    return update


# Public alias for integrations/tests that need to construct the stable pause
# projection without depending on the private helper name.
answer_resubmission_update = _answer_resubmission_update


def _answer_question_id(state: GraphState) -> str | None:
    """Return the current question from either pre- or post-ingest state."""

    result = state.get("result", {})
    domain = result.get("state", {}) if isinstance(result, Mapping) else {}
    if not isinstance(domain, Mapping):
        return None
    pending = domain.get("pending_question_ids", ())
    if isinstance(pending, (list, tuple)) and pending:
        return str(pending[0])
    turn = domain.get("current_turn")
    question_id = turn.get("question_id") if isinstance(turn, Mapping) else None
    return str(question_id) if question_id else None


def _needs_answer_resubmission(state: GraphState) -> bool:
    result = state.get("result")
    result_code = result.get("failure_code") if isinstance(result, Mapping) else None
    return "answer_resubmission_required" in {
        state.get("orchestration_outcome"),
        state.get("error_code"),
        result_code,
    }


def bootstrap_and_validate(state: GraphState) -> dict[str, Any]:
    """Validate the graph envelope before any domain/provider execution."""

    thread_id = str(state.get("thread_id") or state.get("run_id") or "")
    if not thread_id:
        return _failure(state, "bootstrap_and_validate", "invalid_thread_id")
    run_id = str(state.get("run_id") or thread_id)
    update = _node_update(
        state,
        "bootstrap_and_validate",
        phase="bootstrap",
        status="running",
    )
    update.update(
        {
            "graph_schema_version": GRAPH_SCHEMA_VERSION,
            "thread_id": thread_id,
            "run_id": run_id,
            "status": "running",
            "phase": "bootstrap",
            "orchestration_phase": "route",
        }
    )
    raw_identity = state.get("identity")
    if raw_identity:
        try:
            identity = GraphIdentity.from_mapping(raw_identity)
            if identity.run_id != run_id:
                raise ValueError("graph identity run_id mismatch")
        except (TypeError, ValueError):
            return _failure(state, "bootstrap_and_validate", "graph_identity_invalid")
        update["identity"] = identity.to_dict()
        update["identity_digest"] = identity.digest
    elif state.get("identity_digest"):
        # A digest without its canonical fields cannot be checked safely.
        return _failure(state, "bootstrap_and_validate", "graph_identity_missing")
    return update


def route_phase(state: GraphState) -> dict[str, Any]:
    """Mark the routing boundary; the pure decision lives in ``routing.py``."""

    return _node_update(state, "route_phase", phase="route")


def answer_interrupt(state: GraphState) -> dict[str, Any]:
    """Expose an explicit interrupt preparation node for topology inspection."""

    return _node_update(
        state,
        "answer_interrupt",
        phase="awaiting_answer",
        status="paused",
    )


def await_answer(state: GraphState, dependencies: GraphNodeDependencies | None = None) -> dict[str, Any]:
    """Pause for one answer using native LangGraph interrupt/resume."""

    question_id = _answer_question_id(state)
    payload = {
        "kind": (
            "answer_resubmission_required"
            if _needs_answer_resubmission(state)
            else "answer_required"
        ),
        "question_id": question_id,
        "run_id": state.get("run_id"),
    }
    # The answer is intentionally held only in the private request hand-off
    # until ``ingest_answer`` and ``prepare_action`` finish.  The latter's
    # failure/persistence boundary always strips it from the durable result.
    answer = interrupt(payload)
    # Local and Agent Server transports replace the raw submission in
    # ``Command(resume=...)`` with an opaque, process-local token.  Resolve it
    # at the interrupt boundary, before validation, so LangGraph never treats
    # the token as respondent prose (and a missing/evicted token fails closed
    # instead of becoming an answer by accident).
    if is_answer_handoff_token(answer):
        answer = consume_answer_handoff(_thread_id(state), answer)
        if answer is None:
            return _answer_resubmission_update(
                state,
                "await_answer",
                dependencies=dependencies,
            )
    try:
        submission = AnswerSubmission.from_value(
            answer,
            allow_legacy_string=True,
            current_question_id=str(question_id) if question_id else None,
            thread_id=_thread_id(state),
            run_id=str(state.get("run_id") or _thread_id(state)),
            identity_digest=(
                str(state.get("identity_digest"))
                if state.get("identity_digest")
                else None
            ),
        )
    except (TypeError, ValueError):
        return _failure(
            state,
            "await_answer",
            "answer_must_not_be_empty",
            dependencies=dependencies,
        )
    if dependencies is not None:
        dependencies.put_answer(_thread_id(state), submission.to_dict(include_answer=True))
    # Never copy the interrupt payload into a LangGraph checkpoint.  Nodes
    # that need it receive a transient copy from ``answer_handoffs``.
    update = _node_update(
        state,
        "await_answer",
        phase="answer_received",
        status="running",
    )
    update.update(
        {
            "phase": "answer_received",
            "request": _strip_request(state.get("request", {})),
            "answer_ingested": False,
            "pending_answer_submission": submission.safe_dict(),
        }
    )
    return update


def replay_answer(
    state: GraphState,
    dependencies: GraphNodeDependencies,
) -> dict[str, Any]:
    """Acquire exactly one replay answer without checkpointing its text.

    The replay runner's response is deliberately inspected before
    ``_runner_mapping`` because that safe projection removes the private
    answer hand-off.  The raw mapping lives only for this synchronous node
    call; the returned update contains receipt metadata only.
    """

    thread_id = _thread_id(state)
    try:
        raw_value = _runner_call(state, dependencies, "replay_answer")
        raw_mapping = (
            raw_value.to_dict() if hasattr(raw_value, "to_dict") else raw_value
        )
        if not isinstance(raw_mapping, Mapping):
            raise ValueError("invalid replay answer result")
        if raw_mapping.get("outcome") != "answer_available":
            raise ValueError("replay answer unavailable")
        private_answer = raw_mapping.get("_graph_private_answer")
        if not isinstance(private_answer, Mapping):
            raise ValueError("replay answer missing")
        submission = AnswerSubmission.from_mapping(private_answer)

        result = state.get("result", {})
        domain_state = result.get("state", {}) if isinstance(result, Mapping) else {}
        pending = (
            domain_state.get("pending_question_ids", ())
            if isinstance(domain_state, Mapping)
            else ()
        )
        if not isinstance(pending, (list, tuple)) or not pending:
            return _failure(
                state,
                "replay_answer",
                "answer_not_expected",
                dependencies=dependencies,
            )
        if submission.question_id != str(pending[0]):
            return _failure(
                state,
                "replay_answer",
                "answer_question_mismatch",
                dependencies=dependencies,
            )
        if submission.thread_id not in (None, thread_id):
            return _failure(
                state,
                "replay_answer",
                "answer_thread_mismatch",
                dependencies=dependencies,
            )
        run_id = str(state.get("run_id") or thread_id)
        if submission.run_id not in (None, run_id):
            return _failure(
                state,
                "replay_answer",
                "answer_run_mismatch",
                dependencies=dependencies,
            )
        identity_digest = str(state.get("identity_digest") or "")
        if (
            submission.identity_digest is not None
            and identity_digest
            and submission.identity_digest != identity_digest
        ):
            return _failure(
                state,
                "replay_answer",
                "answer_identity_mismatch",
                dependencies=dependencies,
            )
    except Exception as exc:
        return _failure(
            state,
            "replay_answer",
            "replay_answer_invalid",
            dependencies=dependencies,
            message=type(exc).__name__,
        )

    dependencies.put_answer(
        thread_id,
        submission.to_dict(include_answer=True),
    )
    update = _node_update(
        state,
        "replay_answer",
        phase="answer_received",
        status="running",
    )
    update.update(
        {
            "phase": "answer_received",
            "pending_answer_submission": submission.safe_dict(),
            "answer_ingested": False,
        }
    )
    return update


def ingest_answer(state: GraphState, dependencies: GraphNodeDependencies | None = None) -> dict[str, Any]:
    """Validate the resume payload before it can reach the domain runner."""

    result = state.get("result", {})
    domain_state = result.get("state", {}) if isinstance(result, Mapping) else {}
    pending = domain_state.get("pending_question_ids", []) if isinstance(domain_state, Mapping) else []
    current_turn = domain_state.get("current_turn") if isinstance(domain_state, Mapping) else None
    pending_question_id = (
        str(pending[0])
        if isinstance(pending, (list, tuple)) and pending
        else None
    )
    decision_question_id = (
        str(current_turn.get("question_id"))
        if isinstance(current_turn, Mapping)
        and current_turn.get("status") == "pending_decision"
        and current_turn.get("question_id")
        else None
    )
    expected_question_id = pending_question_id or decision_question_id
    if expected_question_id is None:
        return _failure(
            state,
            "ingest_answer",
            "answer_not_expected",
            dependencies=dependencies,
        )

    answer = (
        dependencies.peek_answer(_thread_id(state))
        if dependencies is not None
        else state.get("request", {}).get("answer") if isinstance(state.get("request"), Mapping) else None
    )
    if dependencies is not None and answer is None:
        return _answer_resubmission_update(
            state,
            "ingest_answer",
            dependencies=dependencies,
        )
    if isinstance(answer, Mapping):
        try:
            answer_submission = AnswerSubmission.from_mapping(answer)
        except (TypeError, ValueError):
            answer_submission = None
    elif isinstance(answer, str) and answer.strip():
        # Direct node callers and old local wrappers may still hand in a
        # string.  The interrupt node normally stores the structured form.
        try:
            answer_submission = AnswerSubmission.from_value(
                answer,
                allow_legacy_string=True,
                current_question_id=expected_question_id,
                thread_id=_thread_id(state),
                run_id=str(state.get("run_id") or _thread_id(state)),
            )
        except (TypeError, ValueError):
            answer_submission = None
    else:
        answer_submission = None
    if answer_submission is None:
        return _failure(
            state,
            "ingest_answer",
            "answer_must_not_be_empty",
            dependencies=dependencies,
        )
    if answer_submission.question_id != expected_question_id:
        return _failure(
            state,
            "ingest_answer",
            "answer_question_mismatch",
            dependencies=dependencies,
        )
    if answer_submission.thread_id not in (None, _thread_id(state)):
        return _failure(
            state,
            "ingest_answer",
            "answer_thread_mismatch",
            dependencies=dependencies,
        )
    if answer_submission.run_id not in (None, str(state.get("run_id") or _thread_id(state))):
        return _failure(
            state,
            "ingest_answer",
            "answer_run_mismatch",
            dependencies=dependencies,
        )
    update = _node_update(state, "ingest_answer", phase="answer_ingest", status="running")
    # Commit the answer as a separate durable domain action.  The raw
    # envelope is passed only through the injected dependency and is never
    # copied into the graph update.
    if dependencies is not None:
        try:
            value = _runner_mapping(
                _runner_call(
                    state,
                    dependencies,
                    "ingest_answer",
                    answer=answer_submission.to_dict(include_answer=True),
                )
            )
        except Exception as exc:
            return _failure(
                state,
                "ingest_answer",
                "graph_runner_error",
                dependencies=dependencies,
                message=type(exc).__name__,
            )
        if value is None:
            return _failure(state, "ingest_answer", "invalid_graph_result", dependencies=dependencies)
        outcome = str(value.get("outcome", "answer_committed"))
        if outcome not in {"answer_committed", "domain_ready"} or value.get("failure_code"):
            return _failure(
                state,
                "ingest_answer",
                str(value.get("failure_code") or "answer_submission_failed"),
                dependencies=dependencies,
                message=str(value.get("failure_message") or ""),
                result=value,
                checkpoint=value.get("_domain_checkpoint"),
            )
        update["execution_result"] = _safe_result(value)
        checkpoint = value.get("_domain_checkpoint")
        if isinstance(checkpoint, Mapping):
            update["execution_checkpoint"] = _safe_checkpoint(checkpoint)
            # Answer ingestion is itself a durable ToolExecutor transaction.
            # Carry its checkpoint into the graph envelope before routing to
            # analysis; otherwise the next provider node would reconstruct
            # the pre-answer ``awaiting_answer`` state and return no decision.
            update["domain_checkpoint"] = _safe_checkpoint(checkpoint)
        nested = _result_state(value)
        if nested is not None:
            update["result"] = _safe_result(value)
        update["orchestration_outcome"] = outcome
    update["answer_ingested"] = True
    update["pending_answer_submission"] = answer_submission.safe_dict()
    return update


def domain_execution(state: GraphState) -> dict[str, Any]:
    """Declare the domain execution boundary before the model call seam."""

    return _node_update(state, "domain_execution", phase="domain_execution", status="running")


def select_question_request(state: GraphState) -> dict[str, Any]:
    """Mark the strict selection request boundary before provider work."""

    return _node_update(state, "select_question_request", phase="select_question", status="running")


def analysis_request(state: GraphState) -> dict[str, Any]:
    """Mark the answer-visible analysis request boundary."""

    return _node_update(state, "analysis_request", phase="analysis", status="running")


def finalization_request(state: GraphState) -> dict[str, Any]:
    """Mark the strict finalisation request boundary."""

    return _node_update(state, "finalization_request", phase="finalization", status="running")


def call_model(
    state: GraphState,
    dependencies: GraphNodeDependencies,
    *,
    retain_answer: bool = False,
) -> dict[str, Any]:
    """Perform one provider call through the injected provider boundary.

    Retry decisions are graph edges.  This node never invokes a model more
    than once, and keeps the current answer transient until the transaction
    or terminal node has consumed it.
    """

    thread_id = _thread_id(state)
    handoff = dependencies.peek_answer(thread_id)
    try:
        raw_value = _runner_call(
            state, dependencies, "provider_call", answer=handoff
        )
        raw_mapping = raw_value.to_dict() if hasattr(raw_value, "to_dict") else raw_value
        raw_mapping_for_audit = raw_mapping if isinstance(raw_mapping, Mapping) else {}
        raw_outcome = str(raw_mapping_for_audit.get("outcome", "provider_error"))
        raw_error = raw_mapping_for_audit.get("failure_code")
        audit_entry = _audit_opportunity(
            state,
            raw_mapping_for_audit,
            outcome=raw_outcome,
            error_code=raw_error if isinstance(raw_error, str) else None,
        )
        if (
            isinstance(raw_mapping, Mapping)
            and raw_mapping.get("outcome") == "provider_response"
        ):
            # ``source_quote`` is respondent-authored text and must not enter
            # GraphState, but it is required by ToolExecutor's atomic
            # transaction validation.  Keep the original provider calls in a
            # graph-local hand-off until that transaction completes.
            dependencies.put_tool_calls(thread_id, raw_mapping.get("tool_calls"))
        value = _runner_mapping(raw_mapping)
        if value is None:
            raise TypeError("graph runner must return a mapping or to_dict value")
        checkpoint = value.get("_domain_checkpoint")
        outcome = str(value.get("outcome", "legacy_result"))
        update = _node_update(state, "call_model", phase="model_call", status="running")
        update.update(
            {
                "execution_result": value,
                "execution_checkpoint": (
                    _safe_checkpoint(checkpoint) if isinstance(checkpoint, Mapping) else {}
                ),
                # The provider attempt checkpoint is the source of truth for
                # the transaction node that follows.  Carry it forward so a
                # retry's telemetry is not lost when that node reconstructs
                # its engine from ``domain_checkpoint``.
                "domain_checkpoint": (
                    _safe_checkpoint(checkpoint) if isinstance(checkpoint, Mapping) else state.get("domain_checkpoint", {})
                ),
                "orchestration_phase": "prepare_action",
                "orchestration_outcome": outcome,
                "provider_error_code": str(value.get("failure_code") or ""),
                "provider_retryable": bool(value.get("retryable", False)),
            }
        )
        # Append at the model boundary, before normalization or transaction.
        # This guarantees that zero-call responses and provider failures stay
        # visible in the opportunity denominator.
        _append_audit(update, state, audit_entry)
        if isinstance(value.get("provider_attempt"), int):
            update["provider_attempt"] = int(value["provider_attempt"])
        return update
    except Exception as exc:
        update = _failure(
            state,
            "call_model",
            "graph_runner_error",
            dependencies=dependencies,
            message=type(exc).__name__,
        )
        # Keep an execution-time failure auditable without copying the
        # exception text, provider payload, or arguments into graph state.
        _append_audit(
            update,
            state,
            _audit_opportunity(
                state,
                {},
                outcome="graph_runner_error",
                error_code="graph_runner_error",
            ),
        )
        return update
    finally:
        # Compiled live graphs retain the answer until the transaction node
        # has consumed it (repairs need to rehydrate the same answer).  Direct
        # unit callers use the historical one-shot helper semantics unless
        # they explicitly ask to retain the hand-off.
        if not retain_answer:
            dependencies.consume_answer(thread_id)


def prepare_action(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Capture and normalize one provider result before action validation.

    This is the single graph boundary for the two former response-preparation
    steps.  Provider calls with private arguments are kept in the transient
    dependency hand-off while GraphState receives only scrubbed, canonical
    ``ToolCall`` projections.
    """

    value = state.get("execution_result")
    if not isinstance(value, Mapping):
        return _failure(
            state,
            "prepare_action",
            "invalid_graph_result",
            dependencies=dependencies,
        )

    outcome = str(value.get("outcome", state.get("orchestration_outcome", "legacy_result")))
    if outcome == "provider_response":
        # Validate the provider's original shape before consulting the
        # private hand-off.  The hand-off intentionally stores only Mapping
        # calls, so filtering first would silently turn a mixed valid/bad
        # response into a different, executable response.
        provider_calls = value.get("tool_calls")
        if not isinstance(provider_calls, (list, tuple)) or not provider_calls:
            return _failure(
                state,
                "prepare_action",
                "agent_no_tool_call",
                dependencies=dependencies,
            )
        if any(not isinstance(call, Mapping) for call in provider_calls):
            return _failure(
                state,
                "prepare_action",
                "invalid_tool_call",
                dependencies=dependencies,
            )
        raw_calls = (
            dependencies.peek_tool_calls(_thread_id(state))
            if dependencies is not None
            else provider_calls
        )
        if not raw_calls:
            raw_calls = provider_calls

        # Keep the graph-visible calls safe, then validate/canonicalize the
        # same projections through the provider-neutral ToolCall contract.
        safe_calls = [
            dict(_safe_result(call))
            for call in raw_calls
            if isinstance(call, Mapping)
        ]
        if not safe_calls:
            return _failure(
                state,
                "prepare_action",
                "invalid_tool_call",
                dependencies=dependencies,
            )
        try:
            from ..tools import ToolCall

            normalized_calls = [
                ToolCall.from_dict(item).to_dict() for item in safe_calls
            ]
        except Exception:
            return _failure(
                state,
                "prepare_action",
                "invalid_tool_call",
                dependencies=dependencies,
            )
        normalized: dict[str, Any] = {
            "outcome": "action_pending",
            "status": "running",
            "tool_calls": normalized_calls,
        }
    else:
        normalized_value = _safe_result(dict(value))
        if not isinstance(normalized_value, Mapping):  # pragma: no cover
            return _failure(
                state,
                "prepare_action",
                "invalid_graph_result",
                dependencies=dependencies,
            )
        normalized = dict(normalized_value)
        if outcome not in {
            "legacy_result",
            "domain_ready",
            "answer_committed",
            "action_committed",
            "action_rejected",
            "persistence_error",
            "provider_error",
            "answer_resubmission_required",
            "unsupported_graph_action",
        }:
            return _failure(
                state,
                "prepare_action",
                "invalid_graph_status",
                dependencies=dependencies,
            )

    status = normalized.get("status")
    if status is not None and status not in {"running", "paused", "completed", "failed"}:
        return _failure(
            state,
            "prepare_action",
            "invalid_graph_status",
            dependencies=dependencies,
        )

    update = _node_update(
        state,
        "prepare_action",
        phase="validate_action",
        status="running",
    )
    update["normalized_result"] = normalized
    update["orchestration_outcome"] = (
        "action_pending" if outcome == "provider_response" else outcome
    )
    if outcome == "provider_response":
        update["pending_tool_calls"] = [dict(item) for item in safe_calls]
        update["pending_tool_call"] = dict(safe_calls[0])
    return update


def execute_domain_run(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Materialize a provider response as a pending graph action."""

    value = state.get("execution_result")
    if not isinstance(value, Mapping):
        return _failure(
            state,
            "execute_domain_run",
            "invalid_graph_result",
            dependencies=dependencies,
        )
    outcome = str(value.get("outcome", "legacy_result"))
    if outcome == "provider_response":
        raw_calls = (
            dependencies.peek_tool_calls(_thread_id(state))
            if dependencies is not None
            else value.get("tool_calls", ())
        )
        if not raw_calls:
            raw_calls = value.get("tool_calls", ())
        if not isinstance(raw_calls, list) or not raw_calls:
            if not isinstance(raw_calls, tuple) or not raw_calls:
                return _failure(state, "execute_domain_run", "agent_no_tool_call", dependencies=dependencies)
        safe_calls = [
            dict(_safe_result(call))
            for call in raw_calls
            if isinstance(call, Mapping)
        ]
        if not safe_calls:
            return _failure(state, "execute_domain_run", "invalid_tool_call", dependencies=dependencies)
        update = _node_update(
            state,
            "execute_domain_run",
            phase="normalize_result",
            status="running",
        )
        update.update(
            {
                "pending_tool_calls": safe_calls,
                "pending_tool_call": safe_calls[0],
                "orchestration_outcome": "provider_response",
                "orchestration_phase": "normalize_result",
            }
        )
        return update
    # Compatibility runners return a complete result directly.  It still
    # crosses a real capture boundary before normalization and persistence.
    update = _node_update(
        state,
        "execute_domain_run",
        phase="normalize_result",
        status="running",
    )
    update["orchestration_outcome"] = outcome
    return update


def execute_transaction(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Run exactly one ToolExecutor transaction through the graph runner."""

    if dependencies is None:
        # Keep direct node callers useful for topology/unit tests.  Compiled
        # graphs always bind dependencies and therefore execute the real
        # transaction branch below.
        return _node_update(state, "execute_transaction", phase="transaction", status="running")
    handoff = dependencies.peek_answer(_thread_id(state))
    pending_call = state.get("pending_tool_call")
    pending_calls_value = state.get("pending_tool_calls")
    pending_calls: list[Mapping[str, Any]] = (
        [item for item in pending_calls_value if isinstance(item, Mapping)]
        if isinstance(pending_calls_value, list)
        else []
    )
    if not isinstance(pending_call, Mapping):
        if pending_calls:
            pending_call = pending_calls[0]
    elif not pending_calls:
        pending_calls = [pending_call]
    if (
        isinstance(pending_call, Mapping)
        and _is_submit_turn_decision(pending_call)
        and (
            handoff is None
            or not _has_private_tool_call(state, dependencies, pending_call)
        )
    ):
        return _answer_resubmission_update(
            state,
            "execute_transaction",
            dependencies=dependencies,
        )
    pending_call = _private_tool_call(state, dependencies, pending_call)
    try:
        value = _runner_mapping(
            _runner_call(
                {**state, "pending_tool_call": pending_call},
                dependencies,
                "execute_transaction",
                answer=handoff,
            )
        )
    except Exception as exc:
        return _failure(
            state,
            "execute_transaction",
            "graph_runner_error",
            dependencies=dependencies,
            message=type(exc).__name__,
        )
    if value is None:
        return _failure(
            state,
            "execute_transaction",
            "invalid_graph_result",
            dependencies=dependencies,
        )
    outcome = str(value.get("outcome", "action_rejected"))
    status = str(value.get("status", "running"))
    update = _node_update(
        state,
        "execute_transaction",
        phase="transaction",
        status="failed" if outcome == "persistence_error" else "running",
    )
    update.update(
        {
            "execution_result": value,
            "execution_checkpoint": (
                _safe_checkpoint(value.get("_domain_checkpoint"))
                if isinstance(value.get("_domain_checkpoint"), Mapping)
                else {}
            ),
            "normalized_result": value,
            "orchestration_outcome": outcome,
            "orchestration_phase": "persist_result",
            "last_tool_results": [
                dict(item)
                for item in value.get("tool_results", ())
                if isinstance(item, Mapping)
            ],
        }
    )
    update["evaluation_audit"] = _update_audit_transaction(
        state,
        pending_calls or ([pending_call] if isinstance(pending_call, Mapping) else []),
        value,
    )
    if status == "completed" or outcome == "action_committed":
        # A committed call has crossed the answer visibility boundary.  The
        # result is now represented only by opaque IDs in graph state.  Keep
        # the hand-off only while the same answered turn remains pending
        # (e.g. a shadow observation); a committed decision has moved the
        # turn to history and no later provider request may need its text.
        nested = value.get("state")
        current_turn = nested.get("current_turn") if isinstance(nested, Mapping) else None
        keep_for_current_decision = (
            outcome == "action_committed"
            and status == "running"
            and isinstance(current_turn, Mapping)
            and current_turn.get("status") == "pending_decision"
        )
        if not keep_for_current_decision:
            dependencies.discard_answer(_thread_id(state))
    if outcome in {"persistence_error", "answer_rejected"}:
        dependencies.discard_answer(_thread_id(state))
    dependencies.discard_tool_calls(_thread_id(state))
    return update


def provider_retry(state: GraphState) -> dict[str, Any]:
    """Advance the durable provider retry counter before one new call."""

    attempt = state.get("provider_attempt", 0)
    if not isinstance(attempt, int) or isinstance(attempt, bool):
        attempt = 0
    update = _node_update(state, "provider_retry", phase="provider_retry", status="running")
    update.update(
        {
            "provider_attempt": attempt + 1,
            "provider_error_code": "",
            "orchestration_outcome": "provider_retry",
            "orchestration_phase": "model_call",
        }
    )
    return update


def repair_decision(state: GraphState) -> dict[str, Any]:
    """Advance the durable repair boundary for the same answer."""

    attempt = state.get("decision_repair_attempt", 0)
    if not isinstance(attempt, int) or isinstance(attempt, bool):
        attempt = 0
    update = _node_update(state, "repair_decision", phase="repair_decision", status="running")
    update.update(
        {
            "decision_repair_attempt": attempt + 1,
            "orchestration_outcome": "decision_repair",
            "orchestration_phase": "model_call",
            "provider_attempt": 0,
        }
    )
    return update


def normalize_model_response(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Normalize a runner result into the versioned graph result envelope."""

    value = state.get("execution_result")
    if not isinstance(value, Mapping):
        return _failure(
            state,
            "normalize_model_response",
            "invalid_graph_result",
            dependencies=dependencies,
        )
    normalized = _safe_result(dict(value))
    if not isinstance(normalized, Mapping):  # pragma: no cover - guarded above
        return _failure(
            state,
            "normalize_model_response",
            "invalid_graph_result",
            dependencies=dependencies,
        )
    outcome = str(normalized.get("outcome", state.get("orchestration_outcome", "legacy_result")))
    if outcome == "provider_response":
        calls = normalized.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            return _failure(
                state,
                "normalize_model_response",
                "agent_no_tool_call",
                dependencies=dependencies,
            )
        try:
            # Normalize through the provider-neutral ToolCall contract while
            # retaining only JSON values in GraphState.
            from ..tools import ToolCall

            normalized_calls = [ToolCall.from_dict(item).to_dict() for item in calls]
        except Exception:
            return _failure(
                state,
                "normalize_model_response",
                "invalid_tool_call",
                dependencies=dependencies,
            )
        normalized = {
            "outcome": "action_pending",
            "status": "running",
            "tool_calls": normalized_calls,
        }
    elif outcome not in {
        "legacy_result",
        "domain_ready",
        "answer_committed",
        "action_committed",
        "action_rejected",
        "persistence_error",
        "provider_error",
        "answer_resubmission_required",
        "unsupported_graph_action",
    }:
        return _failure(
            state,
            "normalize_model_response",
            "invalid_graph_status",
            dependencies=dependencies,
        )
    status = normalized.get("status")
    if status is not None and status not in {"running", "paused", "completed", "failed"}:
        return _failure(
            state,
            "normalize_model_response",
            "invalid_graph_status",
            dependencies=dependencies,
        )
    update = _node_update(
        state,
        "normalize_model_response",
        phase="validate_action",
        status="running",
    )
    update["normalized_result"] = dict(normalized)
    update["orchestration_outcome"] = "action_pending" if outcome == "provider_response" else outcome
    return update


def validate_action(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Validate the normalized status/result shape without redoing ToolExecutor rules."""

    value = state.get("normalized_result")
    if not isinstance(value, Mapping):
        return _failure(
            state,
            "validate_action",
            "invalid_graph_result",
            dependencies=dependencies,
        )
    outcome = str(value.get("outcome", state.get("orchestration_outcome", "legacy_result")))
    if outcome != "action_pending":
        nested = value.get("state")
        if value.get("status") in {"paused", "completed", "failed", "running"} and (
            nested is None or not isinstance(nested, Mapping)
        ):
            return _failure(
                state,
                "validate_action",
                "invalid_graph_state",
                dependencies=dependencies,
            )
        return _node_update(state, "validate_action", phase="persist_result", status="running")
    raw_calls = value.get("tool_calls", ())
    if not isinstance(raw_calls, list) or not raw_calls:
        return _failure(state, "validate_action", "invalid_tool_call", dependencies=dependencies)
    call = raw_calls[0]
    if (
        dependencies is not None
        and _is_submit_turn_decision(call)
        and (
            dependencies.peek_answer(_thread_id(state)) is None
            or not _has_private_tool_call(state, dependencies, call)
        )
    ):
        return _answer_resubmission_update(
            state,
            "validate_action",
            dependencies=dependencies,
        )
    update = _node_update(state, "validate_action", phase="action_validation", status="running")
    update["pending_tool_calls"] = [dict(item) for item in raw_calls if isinstance(item, Mapping)]
    update["pending_tool_call"] = dict(call) if isinstance(call, Mapping) else {}
    if dependencies is None:
        update["action_valid"] = True
        return update
    validation_call = _private_tool_call(state, dependencies, call)
    validation_state = {**state, "pending_tool_call": validation_call}
    try:
        result = _runner_mapping(
            _runner_call(validation_state, dependencies, "validate_action")
        )
    except Exception as exc:
        return _failure(
            state,
            "validate_action",
            "graph_runner_error",
            dependencies=dependencies,
            message=type(exc).__name__,
        )
    if result is None:
        return _failure(state, "validate_action", "invalid_graph_result", dependencies=dependencies)
    validation_outcome = str(result.get("outcome", "validation_ok"))
    update["action_valid"] = validation_outcome == "validation_ok"
    update["validation_result"] = result
    update["orchestration_outcome"] = "action_pending"
    update["orchestration_phase"] = "transaction"
    update["evaluation_audit"] = _update_audit_validation(
        state,
        call,
        validation_ok=validation_outcome == "validation_ok",
        error_code=(
            str(result.get("failure_code"))
            if result.get("failure_code")
            else None
        ),
    )
    return update


def persist_sanitized_state(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Commit only the safe result/domain checkpoint and clear hand-off data."""

    value = (
        state.get("result")
        if state.get("orchestration_outcome") == "answer_resubmission_required"
        else state.get("normalized_result")
    )
    if not isinstance(value, Mapping):
        value = state.get("execution_result")
    if not isinstance(value, Mapping):
        return _failure(
            state,
            "persist_sanitized_state",
            "invalid_graph_result",
            dependencies=dependencies,
        )
    result = dict(_safe_result(value))
    outcome = str(result.get("outcome", state.get("orchestration_outcome", "legacy_result")))
    status = result.get("status")
    if outcome in {"action_rejected", "provider_error", "answer_committed", "domain_ready", "action_committed", "action_pending"} and status == "running":
        graph_status = "running"
    else:
        graph_status = "completed" if status == "completed" else "paused" if status == "paused" else "failed"
    nested = result.get("state", {})
    domain_phase = str(nested.get("phase", "failed" if graph_status == "failed" else graph_status)) if isinstance(nested, Mapping) else graph_status
    provider_attempt = state.get("provider_attempt", 0)
    if not isinstance(provider_attempt, int) or isinstance(provider_attempt, bool):
        provider_attempt = 0
    event_kind = (
        "run_completed"
        if graph_status == "completed"
        else "run_paused"
        if graph_status == "paused"
        else "run_failed"
        if graph_status == "failed"
        else "graph_transition"
    )
    event = safe_event(event_kind, phase=domain_phase, status=graph_status, error_code=str(result.get("failure_code", "")))
    _emit(event)
    update = _node_update(
        state,
        "persist_sanitized_state",
        phase=domain_phase,
        status=graph_status,
    )
    update.update(
        {
            "phase": domain_phase,
            "orchestration_phase": "route",
            "status": graph_status,
            "request": _strip_request(state.get("request", {})),
            "result": result,
            "domain_checkpoint": _safe_checkpoint(
                state.get("execution_checkpoint")
                if isinstance(state.get("execution_checkpoint"), Mapping)
                and state.get("execution_checkpoint")
                else result.get("_domain_checkpoint", state.get("domain_checkpoint", {}))
            ),
            "execution_result": {},
            "execution_checkpoint": {},
            "normalized_result": {},
            "answer_ingested": False,
            "orchestration_outcome": outcome,
            # ``provider_attempt`` is scoped to the current provider action.
            # A successful/rejected transaction has crossed that action
            # boundary, so the next model request starts at attempt zero.
            "provider_attempt": provider_attempt if outcome == "provider_error" else 0,
            "provider_retryable": (
                bool(state.get("provider_retryable"))
                if outcome == "provider_error"
                else False
            ),
            "error_code": (
                "answer_resubmission_required"
                if outcome == "answer_resubmission_required"
                else ""
            ),
            "error_message": "",
        }
    )
    # ``_node_update`` already records the persist node itself.  Append the
    # safe run outcome after it so both the durable boundary and its
    # completed/paused/failed marker remain observable.
    update["events"] = [
        dict(item)
        for item in update.get("events", ())
        if isinstance(item, Mapping)
    ]
    update["events"].append(event)
    if graph_status == "failed":
        update["error_code"] = str(result.get("failure_code", "graph_runner_error"))
        update["error_message"] = str(result.get("failure_message", ""))
    elif outcome == "action_rejected":
        repair_attempt = state.get("decision_repair_attempt", 0)
        if not isinstance(repair_attempt, int) or isinstance(repair_attempt, bool):
            repair_attempt = 0
        request = state.get("request")
        max_repairs = request.get("max_decision_repairs", 4) if isinstance(request, Mapping) else 4
        if not isinstance(max_repairs, int) or isinstance(max_repairs, bool) or max_repairs < 0:
            max_repairs = 4
        update["error_code"] = (
            "decision_repair_exhausted"
            if repair_attempt >= max_repairs
            else str(result.get("failure_code") or "tool_rejected")
        )
        update["error_message"] = str(result.get("failure_message") or "")
    # A rejection is a repair input, not a new provider result.  Preserve the
    # safe tool result while clearing the answer text from the request.
    if isinstance(result.get("tool_results"), list):
        update["last_tool_results"] = [
            dict(item) for item in result["tool_results"] if isinstance(item, Mapping)
        ]
    return update


def route_after_persist(state: GraphState) -> dict[str, Any]:
    """Mark the terminal/interrupt routing boundary."""

    return _node_update(state, "route_after_persist", phase=str(state.get("phase", "")))


def completed(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Explicit successful terminal node."""

    if dependencies is not None:
        dependencies.discard_answer(_thread_id(state))
        dependencies.discard_tool_calls(_thread_id(state))
    _discard_replay_case(state)
    update = _node_update(state, "completed", phase="completed", status="completed")
    update["phase"] = "completed"
    return update


def failed(
    state: GraphState,
    dependencies: GraphNodeDependencies | None = None,
) -> dict[str, Any]:
    """Explicit fail-closed terminal node."""

    update = _failure(
        state,
        "failed",
        str(state.get("error_code") or state.get("result", {}).get("failure_code") or "graph_failure"),
        dependencies=dependencies,
        message=str(state.get("error_message", "")),
    )
    return update


__all__ = [
    "GraphNodeDependencies",
    "GraphRunner",
    "answer_interrupt",
    "analysis_request",
    "answer_resubmission_update",
    "await_answer",
    "bootstrap_and_validate",
    "call_model",
    "completed",
    "domain_execution",
    "execute_domain_run",
    "execute_transaction",
    "finalization_request",
    "failed",
    "ingest_answer",
    "normalize_model_response",
    "prepare_action",
    "persist_sanitized_state",
    "provider_retry",
    "replay_answer",
    "repair_decision",
    "route_after_persist",
    "route_phase",
    "select_question_request",
    "validate_action",
]
