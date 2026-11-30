"""Pure conditional-edge decisions for the explicit A1 graph."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .state import GraphState


def _result_status(state: GraphState) -> str | None:
    result = state.get("result")
    if not isinstance(result, Mapping):
        return None
    value = result.get("status")
    return value if isinstance(value, str) else None


def _is_tool_replay(state: GraphState) -> bool:
    """Return whether the graph request uses the incremental replay source."""

    request = state.get("request")
    return isinstance(request, Mapping) and request.get("operation") == "tool_replay"


def route_after_bootstrap(state: GraphState) -> str:
    """Choose the first work node after envelope validation."""

    # ``GraphRuntime.invoke(..., resume=True)`` may intentionally continue a
    # paused non-human runner (for example a deterministic replay fixture)
    # without supplying an interrupt answer.  The runtime marks that local
    # control path explicitly; live answer resumes use ``Command(resume=...)``
    # and therefore never take this branch.
    if state.get("resume_without_answer") is True:
        return "call_model"
    status = state.get("status")
    if status == "failed":
        return "failed"
    if status == "completed":
        return "completed"
    request = state.get("request")
    if isinstance(request, Mapping) and request.get("answer") is not None:
        return "ingest_answer"
    if status == "paused" or _result_status(state) == "paused":
        return "replay_answer" if _is_tool_replay(state) else "await_answer"
    return "call_model"


def route_after_ingest(state: GraphState) -> str:
    """Continue only after a validated answer hand-off."""

    if state.get("status") == "paused":
        return "await_answer"
    return "call_model" if state.get("status") != "failed" else "failed"


def route_after_await(state: GraphState) -> str:
    """Resume ingestion or issue a fresh interrupt after hand-off loss."""

    if state.get("status") == "paused":
        return "await_answer"
    return "failed" if state.get("status") == "failed" else "ingest_answer"


def route_model_request(state: GraphState) -> str:
    """Compatibility route for callers that used the old request markers.

    Phase-specific tool selection now happens inside the provider boundary's
    domain request construction, so every request enters ``call_model``.
    """

    return "call_model"


def route_after_validation(state: GraphState) -> str:
    """Route one normalized provider response to its next graph boundary.

    A policy rejection is still a real transaction: ``ToolExecutor`` must
    record the rejected call and consume the decision-repair budget.  Only a
    malformed response with no normalized action can bypass the transaction
    node and fail directly.
    """

    if state.get("orchestration_outcome") == "answer_resubmission_required":
        return "persist_sanitized_state"
    value = state.get("normalized_result")
    if not isinstance(value, Mapping):
        return "failed"
    if value.get("outcome") != "action_pending":
        # The original graph fixture contract expects one visible transaction
        # marker even for a generic injected runner.  Supported live/replay
        # operations already return a complete safe result and must not invoke
        # their runner a second time here.
        request = state.get("request")
        operation = request.get("operation") if isinstance(request, Mapping) else None
        return "persist_sanitized_state" if operation else "execute_transaction"
    call = state.get("pending_tool_call")
    if not isinstance(call, Mapping):
        calls = state.get("pending_tool_calls")
        if isinstance(calls, list) and calls:
            call = calls[0]
    return "execute_transaction" if isinstance(call, Mapping) else "failed"


def _request_int(state: GraphState, key: str, default: int) -> int:
    request = state.get("request")
    value = request.get(key) if isinstance(request, Mapping) else None
    if isinstance(value, int) and not isinstance(value, bool):
        return max(value, 0)
    return default


def _domain_state(state: GraphState) -> Mapping[str, Any]:
    result = state.get("result")
    if not isinstance(result, Mapping):
        return {}
    value = result.get("state")
    return value if isinstance(value, Mapping) else {}


def route_after_persist(state: GraphState) -> str:
    """Route after a safe result/checkpoint has crossed the graph boundary.

    The live single-turn runner returns ``running`` while the domain phase is
    selecting the next question, analysing the current answer, or waiting for
    finalization.  Those are not failures: each must return to the explicit
    request/provider/normalization/validation/transaction path.  Provider
    retries and decision repairs are bounded by durable graph/domain counters,
    so no node needs an orchestration loop.
    """

    status = state.get("status")
    if status == "completed":
        return "completed"
    if status == "paused":
        return "replay_answer" if _is_tool_replay(state) else "await_answer"
    if status == "failed":
        return "failed"

    outcome = state.get("orchestration_outcome")
    if not isinstance(outcome, str):
        result = state.get("result")
        outcome = result.get("outcome") if isinstance(result, Mapping) else None

    if outcome == "provider_error":
        retryable = state.get("provider_retryable") is True
        attempt = state.get("provider_attempt", 0)
        if not isinstance(attempt, int) or isinstance(attempt, bool):
            attempt = 0
        if retryable and attempt < _request_int(state, "max_retries", 1):
            return "provider_retry"
        return "failed"

    if outcome == "action_rejected":
        domain = _domain_state(state)
        turn = domain.get("current_turn")
        # Only a rejected decision has a per-answer repair budget.  Selection
        # and finalization failures are terminal unless their caller provides
        # a separately supported recovery operation.
        if (
            isinstance(turn, Mapping)
            and turn.get("status") == "pending_decision"
            and domain.get("phase") == "analyzing"
        ):
            # The graph counter is the durable repair boundary.  A provider
            # repair can reconstruct the domain engine from an older domain
            # checkpoint, so relying on ``turn.decision_attempts`` alone can
            # accidentally re-enter the same rejection forever.  Once the
            # graph has issued the configured number of repairs, terminate
            # before another provider request is scheduled.
            repair_attempt = state.get("decision_repair_attempt", 0)
            if not isinstance(repair_attempt, int) or isinstance(repair_attempt, bool):
                repair_attempt = 0
            if repair_attempt >= _request_int(state, "max_decision_repairs", 4):
                return "failed"
            attempts = turn.get("decision_attempts", 0)
            if not isinstance(attempts, int) or isinstance(attempts, bool):
                attempts = 0
            # ToolExecutor increments the durable attempt as it records the
            # rejection.  Five failed attempts (the default max of four
            # repairs plus the initial decision) are terminal and are marked
            # failed by the live helper before reaching this edge.
            if attempts < _request_int(state, "max_decision_repairs", 4) + 1:
                return "repair_decision"
        return "failed"

    # A committed information observation or decision advances the domain
    # phase, while the graph remains running.  The next provider call is the
    # next explicit graph boundary.
    if status == "running":
        return "call_model"
    return "failed"


__all__ = [
    "route_after_bootstrap",
    "route_after_await",
    "route_after_ingest",
    "route_after_persist",
    "route_model_request",
    "route_after_validation",
]
