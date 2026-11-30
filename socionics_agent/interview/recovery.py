"""Durable, non-evidence fallback for failed natural turns."""

from dataclasses import replace

from .diagnostics import observe
from .models import ConversationTurn, InterviewAuditEvent, InterviewResult, NaturalResponse


TECHNICAL_FALLBACK = "这次处理遇到了技术问题，这条消息没有进入事实核对或推断。可以继续聊，也可以稍后重新提供要记录的内容。"


def preserve_failed_input(coordinator, text, code, *, detail=None):
    observe("fallback", "technical_failure")
    response = NaturalResponse(kind="conversation", text=TECHNICAL_FALLBACK, style=coordinator.context.style)
    turn = ConversationTurn(coordinator._new_turn_id("failed"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    state = replace(coordinator.state, status="awaiting_narrative",
                    progress=replace(coordinator.state.progress, confirmation=None),
                    last_error_code=code).with_turn(turn)
    state = replace(state, audit_events=state.audit_events + (InterviewAuditEvent(
        event_id=coordinator._new_event_id("failure"), event_type="turn_processing_failed",
        sequence=turn.sequence, turn_id=turn.turn_id, status="deferred", error_code=code,
        detail=detail,
    ),))
    state = coordinator._with_response(state, response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(state.status, state, response, error_code=code)
