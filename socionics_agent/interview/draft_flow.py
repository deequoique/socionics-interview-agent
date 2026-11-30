"""Bounded field collection and local revisions without verification authority."""

from dataclasses import replace
import re

from ..facts import FactCandidates
from .models import ConversationTurn, InterviewResult
from .progress import EVENT_FIELDS


def unavailable_field_status(text):
    """Return an explicit field status, never infer one from a support turn."""
    value = text.strip()
    if re.fullmatch(
        r"(?:不适用|不涉及|这件事不适用|not applicable|does not apply|n/?a)[。.!！]?",
        value,
        re.I,
    ):
        return "not_applicable"
    if re.search(
        r"不想说|不方便说|拒绝|先跳过|先不说|(?:暂时)?跳过|rather not|don't want to|decline|skip",
        value,
        re.I,
    ):
        return "declined"
    if re.fullmatch(
        r"(?:我)?(?:不确定|不知道|没想好|还没(?:有)?结果|目前还不知道|暂时不清楚|不清楚|uncertain|not sure|don't know|not yet|no outcome yet)[。.!！]?",
        value,
        re.I,
    ):
        return "unknown"
    return None


def finish_draft_turn(coordinator, state, verifier, *, prefix=""):
    """Present a complete draft or spend at most one remaining field probe."""
    progress = state.progress
    draft = progress.draft
    if not draft.missing_fields:
        candidate = draft.to_candidate(state.conversation_id)
        verifier.add_candidates(FactCandidates(candidates=(candidate,), conversation_id=state.conversation_id))
        progress = replace(progress, draft=None, requested_field=None,
                           completed_drafts=progress.completed_drafts + (draft,))
        state = replace(state, candidates=verifier.candidates, confirmed_facts=verifier.confirmed_facts,
                        progress=progress, status="awaiting_narrative")
        # A completed draft accepts immediately; it never waits for assent.
        state = coordinator._accept_candidate(state, verifier, candidate)
        return coordinator._continue_after_acceptance(state, verifier, candidate, prefix=prefix)
    else:
        field = draft.next_field
        if draft.is_exhausted:
            # Every remaining missing field spent its follow-up budget (an
            # explicit unknown/declined/not-applicable answer is not this
            # case): move on instead of leaving the draft stuck with nothing
            # left to ask.
            progress = replace(progress, draft=None, requested_field=None, confirmation=None,
                               suspended_drafts=progress.suspended_drafts + (draft,))
            state = replace(state, progress=progress, status="awaiting_narrative")
            response = coordinator.renderer.render_draft_exhausted(draft, state.conversation_context, state=state)
        else:
            progress = replace(progress, requested_field=field, confirmation=None)
            state = replace(state, progress=progress, status="awaiting_narrative")
            response = coordinator._draft_question(state)
        if prefix:
            response = replace(response, text=prefix + response.text)
    state = coordinator._with_response(state, response)
    try:
        coordinator._commit(state, verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(state.status, state, response)


def resolve_unavailable_field(coordinator, text):
    progress = coordinator.state.progress
    status = unavailable_field_status(text)
    if status is None:
        raise ValueError("support turn does not answer the requested field")
    draft = progress.draft.mark_field(progress.requested_field, status)
    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    state = replace(coordinator.state, progress=replace(progress, draft=draft, requested_field=None)).with_turn(turn)
    if status == "declined":
        progress = replace(state.progress, draft=None, requested_field=None, confirmation=None,
                           suspended_drafts=progress.suspended_drafts + (draft,),
                           suspended_candidate_ids=tuple(dict.fromkeys(
                               progress.suspended_candidate_ids + state.pending_candidate_ids)))
        response = coordinator.renderer.render_notice(
            "这部分先不问了，已说过的内容会保留。我们可以聊别的。",
            coordinator.context, response_kind="support", state=state,
        )
        state = coordinator._with_response(replace(state, progress=progress, pending_candidate_ids=(),
                                                    status="awaiting_narrative"), response)
        try:
            coordinator._commit(state, coordinator._verifier)
        except Exception:
            return coordinator._error_result("interview_persistence_failed")
        return InterviewResult(state.status, state, response)
    notice = coordinator.renderer.render_notice(
        "这部分先保留为未知，不当作没有原因，也不用于判断你。",
        coordinator.context, state=state,
    ).text
    return finish_draft_turn(coordinator, state, coordinator._verifier_from_state(state), prefix=notice)


def revise_draft(coordinator, text, route):
    draft = coordinator.state.progress.draft
    if draft is None or route.correction_field not in EVENT_FIELDS or not route.correction_value:
        return None
    if route.correction_value not in text:
        raise ValueError("draft correction must quote original user input")
    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id)
    field = route.correction_field
    value = (route.correction_value,) if field == "decision_factors" else route.correction_value
    revised = replace(draft, **{field: value}, revision=draft.revision + 1,
                      source_turns=draft.source_turns + (turn.turn_id,),
                      field_statuses={**draft.field_statuses, field: "known"})
    requested = coordinator.state.progress.requested_field
    if requested and requested != field and requested in revised.missing_fields:
        # A side correction does not change the referent of the outstanding question.
        state = replace(coordinator.state, progress=replace(coordinator.state.progress, draft=revised,
                                                           confirmation=None)).with_turn(turn)
        response = coordinator.renderer.render_notice(
            "已按你这次的说法改好，仍是未确认的草稿。",
            coordinator.context, state=state,
        )
        state = coordinator._with_response(state, response)
        try:
            coordinator._commit(state, coordinator._verifier)
        except Exception:
            return coordinator._error_result("interview_persistence_failed")
        return InterviewResult(state.status, state, response)
    state = replace(coordinator.state, progress=replace(coordinator.state.progress, draft=revised,
                    requested_field=None, confirmation=None)).with_turn(turn)
    return finish_draft_turn(coordinator, state, coordinator._verifier_from_state(state))
