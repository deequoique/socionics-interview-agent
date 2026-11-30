"""Natural-language transitions; the coordinator retains persistence and fact APIs."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
import hashlib
import json
import re
from typing import Any, TYPE_CHECKING

from ..constants import SOCIONICS_TYPES
from ..facts import FactCandidates, FactVerificationRequest
from .conversation import ConversationRoute, DeterministicConversationPolicy
from .models import (
    ConversationTurn,
    InterviewAuditEvent,
    InterviewResult,
    NaturalResponse,
    recent_active_facts,
)
from .compatibility import recover_incomplete_candidates
from .diagnostics import measured, observe
from .observations import rebase_observations_for_revision
from .recovery import preserve_failed_input
from ..guardrails import check as guardrail_check
from .guardrail_flow import block_message, route_beside_judge
from .draft_flow import resolve_unavailable_field, revise_draft, unavailable_field_status

if TYPE_CHECKING:
    from .orchestrator import InterviewCoordinator

_COMMAND_RE = re.compile(r"^:?([A-Za-z][A-Za-z_-]*)(?:\s+(.*))?$", re.DOTALL)


def handle_user_input(coordinator: InterviewCoordinator, value: Any) -> InterviewResult:
    """Route conversation before extraction; only a bound assent verifies."""
    coordinator._drain_observation_runner()
    coordinator._drain_judge_runner()
    if isinstance(value, (Mapping, FactVerificationRequest)):
        return coordinator.verify(value)
    if not isinstance(value, str) or not value.strip():
        return coordinator._error_result("input_required")
    text = value.strip()
    command = _COMMAND_RE.fullmatch(text)
    if command and (text.startswith(":") or _valid_legacy_command(coordinator, command)):
        name, remainder = command.group(1).lower(), (command.group(2) or "").strip()
        response_id = coordinator._new_turn_id("response")
        if name in {"confirm", "deny"}:
            if not remainder or " " in remainder:
                return coordinator._error_result("candidate_id_required")
            return coordinator.verify({"action": name, "candidate_id": remainder}, response_turn_id=response_id)
        if name == "correct":
            parts = remainder.split(None, 1)
            if len(parts) != 2:
                return coordinator._error_result("correction_required")
            try:
                correction = json.loads(parts[1])
            except json.JSONDecodeError:
                return coordinator._error_result("correction_json_invalid")
            return coordinator.correct(parts[0], correction, response_turn_id=response_id)
        if name == "continue":
            return coordinator.resume_support()
        if name == "retry":
            return coordinator.retry_inference()
        if name == "finish":
            if remainder:
                return coordinator._error_result("finish_takes_no_argument")
            return _finish(coordinator, text)
        if name == "label":
            return _label_reference_type(coordinator, remainder)
    if coordinator.state.status == "paused_for_support":
        return coordinator._error_result("support_pause_active")
    text = value  # Preserve exact original input, including private whitespace.
    decision = guardrail_check(value)
    # Both names carry the redacted text from here on: ``value`` feeds
    # preserve_failed_input and submit_narrative, so raw PII is never stored.
    text = value = decision.text
    observe("guardrail", f"{decision.action}:{decision.category}")
    coordinator._on_guardrail(decision.summary())
    if decision.action in {"block", "pause"}:
        return block_message(coordinator, value, decision)
    def route_call() -> ConversationRoute:
        with measured("routing"):
            routed = coordinator.conversation_policy.route(text, coordinator.state)
        if not isinstance(routed, ConversationRoute):
            raise ValueError("invalid conversation route")
        routed.validate_spans(text)
        return routed

    try:
        if coordinator.guardrail_judge is None:
            route = route_call()
        else:
            # Judge beside the router: a flagged verdict wins, even over a routing failure.
            override, route_future = route_beside_judge(coordinator, text, decision, route_call)
            if override is not None:
                return block_message(coordinator, value, override)
            route = route_future.result()
    except Exception:
        return preserve_failed_input(coordinator, value, "conversation_routing_failed")
    coordinator._on_route_kind(route.kind)
    example_ids = tuple(getattr(coordinator.conversation_policy, "last_example_ids", ()))
    if example_ids:
        observe("routing", f"fewshot:{len(example_ids)}")
        coordinator._on_route_examples(example_ids)
    if coordinator.state.status == "awaiting_final_review" and route.kind not in {"event_contribution", "mixed"}:
        return _handle_final_review_route(coordinator, text, route)
    if route.kind == "finish":
        return _finish(coordinator, text)
    if route.kind in {"assent", "denial"}:
        target = coordinator._bound_candidate()
        if target is not None:
            return coordinator.verify({"action": "confirm" if route.kind == "assent" else "deny",
                                "candidate_id": target.candidate_id},
                               response_turn_id=coordinator._new_turn_id("response"))
        if route.kind == "denial":
            # A bare denial that names no event is ambiguous, not a command
            # to withdraw the newest fact: only an explicit, in-range
            # target_index authorizes a withdrawal (see spec, denial
            # semantics). An out-of-range target_index (B3) is refused the
            # same way -- it names an event that isn't there, so guessing
            # the newest fact instead would risk withdrawing the wrong one.
            if route.target_index is None:
                return _ask_denial_clarification(coordinator, text)
            result = _deny_active_fact(coordinator, text, route)
            if result is not None:
                return result
            return _ask_denial_clarification(coordinator, text)
        return _conversation_reply(coordinator, text, ConversationRoute("clarification"))
    if route.kind == "correction":
        try:
            result = revise_draft(coordinator, text, route)
            if result is not None:
                return result
        except Exception:
            return preserve_failed_input(coordinator, value, "draft_revision_failed")
        return _revise_candidate(coordinator, text, route)
    if route.kind == "resume_review":
        return _resume_review(coordinator, text)
    if route.kind == "mixed":
        try:
            with measured("response"):
                reply = coordinator.conversation_policy.respond(route.conversation_text, route, coordinator.state)
            if not isinstance(reply, str) or not reply.strip():
                raise ValueError("invalid mixed reply")
        except Exception:
            observe("response", "mixed_local_fallback")
            reply = coordinator.renderer.render_notice(
                "解释部分暂时遇到技术问题；你提供的事件内容仍可单独核对。",
                coordinator.context, response_kind="conversation",
            ).text
        return coordinator.submit_narrative(
            route.factual_text, new_event=route.new_event,
            original_message=text, conversational_reply=reply,
        )
    if route.kind in {"conversation", "support", "clarification", "topic_change"}:
        observe("extraction", "conversation_bypass")
        if (route.kind == "support" and coordinator.state.progress.draft
                and coordinator.state.progress.requested_field
                and unavailable_field_status(text) is not None):
            return resolve_unavailable_field(coordinator, text)
        return _conversation_reply(coordinator, text, route)
    if route.kind != "event_contribution":
        return _conversation_reply(coordinator, text, ConversationRoute("clarification"))
    return coordinator.submit_narrative(value, new_event=route.new_event)


def _label_reference_type(coordinator: InterviewCoordinator, remainder: str) -> InterviewResult:
    """``:label <TYPE>`` -- owner-only calibration tool (PRD R6).

    Sets ``InterviewState.reference_type`` for this run without ever
    echoing the code back to the user: the acknowledgement is a fixed,
    neutral sentence regardless of which type was recorded. An invalid or
    missing code is refused with ``reference_type_invalid`` rather than
    guessed or silently ignored.
    """

    type_code = remainder.strip().upper()
    if not type_code or " " in type_code or type_code not in SOCIONICS_TYPES:
        return coordinator._error_result("reference_type_invalid")
    try:
        coordinator.set_reference_type(type_code)
    except Exception:
        return coordinator._error_result("reference_type_invalid")
    response = NaturalResponse(
        kind="conversation",
        text="好，这条记录我标好了。我们继续。",
        style=coordinator.context.style,
    )
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _valid_legacy_command(coordinator, command):
    name, remainder = command.group(1).lower(), (command.group(2) or "").strip()
    ids = {candidate.candidate_id for candidate in coordinator.state.candidates}
    if name in {"confirm", "deny"}:
        return remainder in ids
    if name == "correct":
        parts = remainder.split(None, 1)
        return len(parts) == 2 and parts[0] in ids and parts[1].startswith("{")
    return name in {"retry", "continue", "finish"} and not remainder


ESCALATE_CLARIFICATION_STREAK = 3


def _next_clarification_streak(state) -> int:
    """Streak including the clarification being handled now.

    Consecutive means the previous user turn is the one recorded as the last
    clarification, so any other user turn breaks the run without extra resets.
    """

    previous = next((turn for turn in reversed(state.turns) if turn.speaker == "user"), None)
    progress = state.progress
    if previous is not None and previous.turn_id == progress.clarification_turn_id:
        return progress.clarification_streak + 1
    return 1


def _conversation_reply(coordinator: InterviewCoordinator, text: str, route: ConversationRoute) -> InterviewResult:
    progress = replace(coordinator.state.progress, confirmation=None, recent_candidate_id=None)
    pending = coordinator.state.pending_candidate_ids
    user_turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                                 coordinator.state.sequence + 1, coordinator.state.conversation_id,
                                 turn_kind="conversation_control")
    if route.kind in {"topic_change", "support"}:
        progress = replace(progress, requested_field=None,
                           suspended_candidate_ids=tuple(dict.fromkeys(progress.suspended_candidate_ids + pending)))
        pending = ()
    if route.kind == "support" and progress.draft is not None:
        draft = progress.draft
        requested = coordinator.state.progress.requested_field
        if requested is not None and draft.field_statuses.get(requested) == "asked":
            # An emotional/support reply is not a real attempt at this field;
            # spend its remaining budget so resuming never re-asks it.
            draft = replace(draft, follow_up_counts={**draft.follow_up_counts, requested: 2})
        progress = replace(progress, suspended_drafts=progress.suspended_drafts + (draft,), draft=None)
    if route.kind == "topic_change":
        suspended = progress.suspended_drafts + ((progress.draft,) if progress.draft else ())
        progress = replace(progress, topic=text, draft=None, suspended_drafts=suspended,
                           clarification_streak=0, clarification_turn_id=None)
        response = coordinator.renderer.render_narrative_request(coordinator.context)
        if not isinstance(coordinator.conversation_policy, DeterministicConversationPolicy):
            try:
                with measured("response"):
                    response = replace(response, text=coordinator.conversation_policy.respond(text, route, coordinator.state))
            except Exception:
                return preserve_failed_input(coordinator, text, "conversation_provider_failed")
    else:
        try:
            streak = 0
            if route.kind == "clarification":
                streak = _next_clarification_streak(coordinator.state)
                progress = replace(progress, clarification_streak=streak, clarification_turn_id=user_turn.turn_id)
                observe("response", f"clarification_streak:{streak}")
            else:
                progress = replace(progress, clarification_streak=0, clarification_turn_id=None)
            if streak >= ESCALATE_CLARIFICATION_STREAK:
                # Still lost after repeated clarifications: ask the model for the simplest
                # restatement; the fixed notice is only a fallback for a failed or invalid call.
                try:
                    with measured("response"):
                        wording = coordinator.conversation_policy.respond(
                            text, route, coordinator.state, escalate_clarification=True)
                    if not isinstance(wording, str) or not wording.strip():
                        raise ValueError("empty response")
                except Exception:
                    observe("response", "clarification_budget_exhausted")
                    wording = coordinator.renderer.render_notice(
                        "这部分可以先放下，不需要反复解释。你可以直接补充想说的内容，或换个话题。",
                        coordinator.context, response_kind="conversation",
                    ).text
            else:
                with measured("response"):
                    wording = coordinator.conversation_policy.respond(text, route, coordinator.state)
            if not isinstance(wording, str) or not wording.strip():
                raise ValueError("empty response")
        except Exception:
            return preserve_failed_input(coordinator, text, "conversation_provider_failed")
        response = NaturalResponse(kind="support" if route.kind == "support" else "conversation",
                                   text=wording, style=coordinator.context.style)
    turn = user_turn
    state = replace(coordinator.state, progress=progress, pending_candidate_ids=pending,
                    status="awaiting_narrative").with_turn(turn)
    state = coordinator._check_probe_answer(state, route_kind=route.kind, anchor_turn=turn)
    state = coordinator._with_response(state, response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _resume_review(coordinator: InterviewCoordinator, text: str) -> InterviewResult:
    base_state = recover_incomplete_candidates(coordinator.state)
    progress = base_state.progress
    if not base_state.pending_candidate_ids and progress.suspended_candidate_ids:
        resumed_id = progress.suspended_candidate_ids[0]
        progress = replace(progress, suspended_candidate_ids=progress.suspended_candidate_ids[1:])
        base_state = replace(base_state, pending_candidate_ids=(resumed_id,), progress=progress)
    if base_state.pending_candidates:
        response = coordinator.renderer.render_confirmation(base_state.pending_candidates, coordinator.context)
        status = "awaiting_confirmation"
    else:
        draft = progress.draft
        if draft is None and progress.suspended_drafts:
            draft = progress.suspended_drafts[-1]
            progress = replace(progress, suspended_drafts=progress.suspended_drafts[:-1])
        if draft is None:
            return _conversation_reply(coordinator, text, ConversationRoute("clarification"))
        # Reviewing known details does not reopen unknown/declined fields.
        progress = replace(progress, draft=draft, requested_field=draft.next_field)
        response = coordinator._draft_question(replace(base_state, progress=progress))
        status = "awaiting_narrative"
    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    state = coordinator._with_response(replace(base_state, status=status, progress=progress).with_turn(turn), response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _resolve_target_candidate_id(
    coordinator: InterviewCoordinator, route: ConversationRoute, *, require_valid_target_index: bool = False
) -> str | None:
    """Order: ``target_index`` on an active fact, else ``recent_candidate_id``, else newest active fact.

    A bound pending candidate (the explicit legacy presentation path) is
    resolved separately by each caller before falling back to this order, so
    it is not repeated here.

    ``require_valid_target_index`` (denial only, B3): when the route names an
    explicit ``target_index`` that is out of range, refuse outright (return
    ``None``) instead of falling back to ``recent_candidate_id``/newest --
    guessing which event an out-of-range reference meant would silently
    withdraw the wrong one. Correction keeps the full fallback chain
    (spec's documented resolution order), so this only applies when a caller
    opts in.
    """

    active_ids = {f.candidate_id for f in coordinator.confirmed_facts.active_facts()}
    if route.target_index is not None:
        ordered = recent_active_facts(coordinator.state)
        if 1 <= route.target_index <= len(ordered):
            return ordered[route.target_index - 1].candidate_id
        if require_valid_target_index:
            return None
    recent = coordinator.state.progress.recent_candidate_id
    if recent is not None and recent in active_ids:
        return recent
    newest = recent_active_facts(coordinator.state, limit=1)
    return newest[0].candidate_id if newest else None


def _resolve_correction_target(coordinator: InterviewCoordinator, route: ConversationRoute):
    bound = coordinator._bound_candidate()
    if bound is not None:
        return bound
    candidate_id = _resolve_target_candidate_id(coordinator, route)
    if candidate_id is None:
        return None
    active = next((f for f in coordinator.confirmed_facts.active_facts() if f.candidate_id == candidate_id), None)
    if active is None:
        return None
    original = next((c for c in coordinator.state.candidates if c.candidate_id == candidate_id), None)
    if original is None:
        return None
    return replace(original, fact=replace(active.fact, verification_status="candidate"))


def _resolve_active_fact(coordinator: InterviewCoordinator, route: ConversationRoute):
    candidate_id = _resolve_target_candidate_id(coordinator, route, require_valid_target_index=True)
    if candidate_id is None:
        return None
    return next((f for f in coordinator.confirmed_facts.active_facts() if f.candidate_id == candidate_id), None)


def _prepare_revision(coordinator: InterviewCoordinator, text: str, route: ConversationRoute):
    """Build the accepted revision candidate without composing a reply yet.

    Returns ``None`` when nothing resolvable/valid, so callers can fall back
    to a clarification reply.
    """

    target = _resolve_correction_target(coordinator, route)
    if (target is None
            or route.correction_field not in {"situation", "actual_action", "decision_factors", "outcome"}
            or not route.correction_value):
        return None
    # A correction contributes evidence, but is never itself assent.
    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id)
    value = route.correction_value
    change = {route.correction_field: (value,) if route.correction_field == "decision_factors" else value}
    suffix = hashlib.sha256((target.candidate_id + turn.turn_id + text).encode()).hexdigest()[:24]
    fact = replace(target.fact, **change, event_id=f"event_{suffix}",
                   revision=target.fact.revision + 1, supersedes_event_id=None,
                   source_turns=tuple(dict.fromkeys(target.fact.source_turns + (turn.turn_id,))))
    rebased_observations = rebase_observations_for_revision(
        target.raw_element_observations,
        corrected_field=route.correction_field,
        previous_field_value=getattr(target.fact, route.correction_field),
    )
    revised = replace(target, candidate_id=f"cand_{suffix}", fact=fact, missing_fields=(),
                      raw_element_observations=rebased_observations)
    verifier = coordinator._verifier_from_state(coordinator.state)
    state = coordinator.state.with_turn(turn)
    state = replace(state, audit_events=state.audit_events + (InterviewAuditEvent(
        event_id=coordinator._new_event_id("revise"), event_type="candidate_revised",
        sequence=turn.sequence, turn_id=turn.turn_id,
        candidate_ids=(target.candidate_id, revised.candidate_id), status="awaiting_confirmation",
    ),))
    active = any(f.candidate_id == target.candidate_id for f in coordinator.confirmed_facts.active_facts())
    if active:
        withdrawal = ConversationTurn(coordinator._new_turn_id("withdrawal", state), "user",
                                      "[fact_verification] withdraw for natural correction",
                                      state.sequence + 1, state.conversation_id, turn_kind="verification")
        verifier.deny(target.candidate_id, response_turn_id=withdrawal.turn_id)
        state = state.with_turn(withdrawal)
    verifier.add_candidates(FactCandidates(candidates=(revised,), conversation_id=state.conversation_id))
    remaining = tuple(cid for cid in state.pending_candidate_ids if cid != target.candidate_id)
    recent = state.progress.recent_candidate_id
    state = replace(state, candidates=verifier.candidates, confirmed_facts=verifier.confirmed_facts,
                    pending_candidate_ids=remaining,
                    progress=replace(state.progress, confirmation=None,
                                     recent_candidate_id=None if recent == target.candidate_id else recent))
    return state, verifier, revised


def _revise_candidate(coordinator: InterviewCoordinator, text: str, route: ConversationRoute) -> InterviewResult:
    prepared = _prepare_revision(coordinator, text, route)
    if prepared is None:
        return _conversation_reply(coordinator, text, ConversationRoute("clarification"))
    state, verifier, revised = prepared
    # The revision is accepted immediately; it never waits for assent.
    state = coordinator._accept_candidate(state, verifier, revised)
    return coordinator._continue_after_acceptance(state, verifier, revised)


def _withdraw_active_fact(coordinator: InterviewCoordinator, text: str, route: ConversationRoute):
    """Deny the targeted active fact for a bare denial with no bound candidate.

    Returns ``(state, verifier, withdrawn_fact)`` or ``None`` when no active
    fact is resolvable.
    """

    target = _resolve_active_fact(coordinator, route)
    if target is None:
        return None
    verifier = coordinator._verifier_from_state(coordinator.state)
    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    state = coordinator.state.with_turn(turn)
    withdrawal = ConversationTurn(coordinator._new_turn_id("withdrawal", state), "user",
                                  "[fact_verification] withdraw for natural denial",
                                  state.sequence + 1, state.conversation_id, turn_kind="verification")
    verifier.deny(target.candidate_id, response_turn_id=withdrawal.turn_id)
    state = state.with_turn(withdrawal)
    recent = state.progress.recent_candidate_id
    state = replace(
        state,
        candidates=verifier.candidates,
        confirmed_facts=verifier.confirmed_facts,
        inference_state=None,
        question_intent=None,
        inference_status="not_started",
        inference_error_code=None,
        progress=replace(state.progress, confirmation=None,
                         recent_candidate_id=None if recent == target.candidate_id else recent),
        audit_events=state.audit_events + (InterviewAuditEvent(
            event_id=coordinator._new_event_id("withdraw", state),
            event_type="fact_withdrawn", sequence=withdrawal.sequence, turn_id=withdrawal.turn_id,
            candidate_ids=(target.candidate_id,), status="denied",
        ),),
    )
    return state, verifier, target


def _deny_active_fact(coordinator: InterviewCoordinator, text: str, route: ConversationRoute) -> InterviewResult | None:
    result = _withdraw_active_fact(coordinator, text, route)
    if result is None:
        return None
    state, verifier, target = result
    response = coordinator.renderer.render_withdrawal_question(coordinator.context, fact=target.fact, state=state)
    new_status = "paused_for_support" if response.paused else "awaiting_narrative"
    state = coordinator._with_response(replace(state, status=new_status), response)
    try:
        coordinator._commit(state, verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _ask_denial_clarification(coordinator: InterviewCoordinator, text: str) -> InterviewResult:
    """Answer a bare denial that names no event without touching the ledger.

    Only an explicit ``target_index`` authorizes a withdrawal; an unresolved
    denial asks which part is wrong instead of guessing (defect 5).
    """

    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    state = coordinator.state.with_turn(turn)
    response = coordinator.renderer.render_denial_clarification(coordinator.context, state=state)
    new_status = "paused_for_support" if response.paused else "awaiting_narrative"
    state = coordinator._with_response(replace(state, status=new_status), response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _final_review_response(coordinator: InterviewCoordinator, state) -> NaturalResponse:
    active = state.confirmed_facts.active_facts()
    if not active:
        return coordinator.renderer.render_closing(coordinator.context, state=state)
    return coordinator.renderer.render_final_review(
        tuple(item.fact for item in active), coordinator.context, state=state,
    )


def _finish(coordinator: InterviewCoordinator, text: str) -> InterviewResult:
    """Enter the final review, or close immediately when nothing was accepted."""

    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    state = coordinator.state.with_turn(turn)
    active = state.confirmed_facts.active_facts()
    if not active:
        # The user is ending with nothing left to review: give any
        # in-flight/wanted judgement a bounded chance to land -- and be
        # recorded via the normal drain -- before the closing summary is
        # built. ``_await_judge_before_finish`` commits any drained result
        # onto ``coordinator.state`` itself, so this turn is rebuilt on top
        # of it (never dropping a judgement that landed during the wait).
        coordinator._await_judge_before_finish()
        state = coordinator.state.with_turn(turn)
        response = coordinator.renderer.render_closing(coordinator.context, state=state)
        state = replace(state, status="completed")
    else:
        response = _final_review_response(coordinator, state)
        state = replace(state, status="awaiting_final_review")
    state = coordinator._with_response(state, response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _close_review(coordinator: InterviewCoordinator, text: str) -> InterviewResult:
    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    # The user is closing the final review: same bounded wait as ``_finish``
    # (see its comment) before the closing summary is built, so the last
    # judgement a long interview waited for is not lost to a one-poll race.
    coordinator._await_judge_before_finish()
    state = coordinator.state.with_turn(turn)
    response = coordinator.renderer.render_closing(coordinator.context, state=state)
    state = coordinator._with_response(replace(state, status="completed"), response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _continue_review(coordinator: InterviewCoordinator, text: str, route: ConversationRoute) -> InterviewResult:
    """Answer a non-closing route while staying inside the final review (defect 6).

    Only ``assent``/``finish`` close the review; everything else (including
    an unresolved denial) gets a normal conversational answer with the
    review question appended again, and the committed status stays
    ``awaiting_final_review``.
    """

    turn = ConversationTurn(coordinator._new_turn_id("turn"), "user", text,
                            coordinator.state.sequence + 1, coordinator.state.conversation_id,
                            turn_kind="conversation_control")
    state = coordinator.state.with_turn(turn)
    if route.kind == "denial":
        wording = coordinator.renderer.render_denial_clarification(coordinator.context, state=state).text
    else:
        try:
            with measured("response"):
                wording = coordinator.conversation_policy.respond(
                    text, route, coordinator.state, statement_only=True
                )
            if not isinstance(wording, str) or not wording.strip():
                raise ValueError("empty response")
        except Exception:
            wording = None
    review = _final_review_response(coordinator, state)
    response = replace(review, text=review.text if not wording else wording + "\n\n" + review.text)
    state = coordinator._with_response(replace(state, status="awaiting_final_review"), response)
    try:
        coordinator._commit(state, coordinator._verifier)
    except Exception:
        return coordinator._error_result("interview_persistence_failed")
    return InterviewResult(coordinator.state.status, coordinator.state, response)


def _handle_final_review_route(
    coordinator: InterviewCoordinator, text: str, route: ConversationRoute
) -> InterviewResult:
    """Handle one turn while ``status == "awaiting_final_review"``.

    ``event_contribution``/``mixed`` are excluded by the caller and processed
    normally, leaving the review.
    """

    if route.kind == "correction":
        try:
            result = revise_draft(coordinator, text, route)
            if result is not None:
                return result
        except Exception:
            return preserve_failed_input(coordinator, text, "draft_revision_failed")
        prepared = _prepare_revision(coordinator, text, route)
        if prepared is None:
            return _conversation_reply(coordinator, text, ConversationRoute("clarification"))
        state, verifier, revised = prepared
        state = coordinator._accept_candidate(state, verifier, revised)
        return coordinator._continue_after_acceptance(
            state, verifier, revised,
            responder=lambda inferred: _final_review_response(coordinator, inferred),
            status_override="awaiting_final_review",
        )
    if route.kind == "denial" and route.target_index is not None:
        result = _withdraw_active_fact(coordinator, text, route)
        if result is not None:
            state, verifier, _target = result
            response = _final_review_response(coordinator, state)
            # Withdrawing the last remaining event leaves nothing left to review.
            new_status = "awaiting_final_review" if state.confirmed_facts.active_facts() else "completed"
            state = coordinator._with_response(replace(state, status=new_status), response)
            try:
                coordinator._commit(state, verifier)
            except Exception:
                return coordinator._error_result("interview_persistence_failed")
            return InterviewResult(coordinator.state.status, coordinator.state, response)
    if route.kind in {"assent", "finish"}:
        return _close_review(coordinator, text)
    # denial without a resolvable target, conversation, clarification,
    # support, topic_change, resume_review -> answer and stay in review.
    return _continue_review(coordinator, text, route)
