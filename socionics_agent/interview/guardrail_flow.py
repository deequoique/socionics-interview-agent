"""Non-evidence handling of messages stopped by the input guardrail."""

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
import contextvars
from dataclasses import replace
from typing import Any

from ..guardrails import GuardrailDecision, judge as judge_module, reply_for
from ..guardrails.judge import JudgeVerdict
from .diagnostics import observe
from .models import ConversationTurn, InterviewAuditEvent, InterviewResult, NaturalResponse


def block_message(coordinator, text: str, decision: GuardrailDecision) -> InterviewResult:
    """Record a blocked (or crisis) message as a ``guardrail_blocked`` turn and reply with fixed text.

    No router, extractor or provider call happens, and the ledger is untouched.
    ``text`` is already redacted. A block keeps the current status (so a
    pending final review survives); a crisis pause moves to ``paused_for_support``
    exactly like the renderer's support response.
    """

    pause = decision.action == "pause"
    response = NaturalResponse(
        kind="support_pause" if pause else "conversation",
        text=reply_for(decision),
        style=coordinator.context.style,
        paused=pause,
    )
    turn = ConversationTurn(coordinator._new_turn_id("guardrail"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="guardrail_blocked")
    state = coordinator.state
    state = replace(state, status="paused_for_support" if pause else state.status,
                    progress=replace(state.progress, confirmation=None)).with_turn(turn)
    state = replace(state, audit_events=state.audit_events + (InterviewAuditEvent(
        event_id=coordinator._new_event_id("guardrail"), event_type="guardrail_blocked",
        sequence=turn.sequence, turn_id=turn.turn_id, status="deferred",
        detail=f"{decision.category}"[:120],
    ),))
    state = coordinator._with_response(state, response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(state.status, state, response)


def _last_assistant_question(state) -> str | None:
    for turn in reversed(state.turns):
        if turn.speaker == "assistant":
            return turn.text
    return None


def _await_verdict(future: Future) -> JudgeVerdict:
    # Fail open: a judge that errors or overruns leaves the rules' decision standing.
    try:
        return future.result(timeout=judge_module.JUDGE_TIMEOUT_SECONDS)
    except TimeoutError:
        return JudgeVerdict(status="timeout", elapsed_ms=round(judge_module.JUDGE_TIMEOUT_SECONDS * 1000))
    except Exception:
        return JudgeVerdict(status="error")


def route_beside_judge(coordinator, text: str, decision: GuardrailDecision,
                       route_call: Callable[[], Any]) -> tuple[GuardrailDecision | None, Future]:
    """Run ``route_call`` and the guardrail judge concurrently.

    Returns ``(override, route_future)``. A flagged judge verdict is returned as
    ``override`` (a block/pause decision) and wins over the route, including a
    route that failed; the route future is then simply ignored, never cancelled.
    Otherwise ``override`` is ``None`` and the caller reads ``route_future``.
    ``route_call`` runs in a copy of this thread's context so trace
    attribution (``measured``) still works from the worker thread.
    """

    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="guardrail")
    try:
        route_future = pool.submit(contextvars.copy_context().run, route_call)
        judge_future = pool.submit(contextvars.copy_context().run, coordinator.guardrail_judge.classify,
                                   text, _last_assistant_question(coordinator.state))
        verdict = _await_verdict(judge_future)
    finally:
        pool.shutdown(wait=False)
    override = verdict.to_decision(text, decision.pii_counts) if verdict.flagged else None
    observe("guardrail_judge", f"{verdict.status}:{verdict.label}", elapsed_ms=verdict.elapsed_ms)
    summary = (override or decision).summary()
    summary["judge"] = verdict.summary(overrode_route=override is not None)
    coordinator._on_guardrail(summary)
    return override, route_future
