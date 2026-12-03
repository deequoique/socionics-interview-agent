"""Free-conversation interview coordinator (task 11-30-free-conversation-interview).

Two cooperating agents replace the fact-gated question loop:

* the **interviewer** answers every message in one synchronous call, guided by
  the analyst's latest question intent;
* the **typing analyst** reads the whole conversation in the background (theory
  and probe tools over MCP) and prepares the next intent, one turn behind.

Perception (input guardrails with the optional LLM judge, intent routing with
few-shot) is unchanged and reused from the old flow. The only output check is
"no type label or private id" (rewrite once, then a fixed sentence). Before the
report the person reviews a short list of "things I noted" (HITL).

The class reuses ``InterviewCoordinator`` for the private store, commit, trace
hooks and safe summary; it replaces start / input handling / support resume and
never runs the legacy fact gate, judge or probe planner.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any

from ..guardrails import check as guardrail_check
from .analyst import DeterministicAnalyst, ProviderAnalyst, build_analyst_request
from .analyst_runner import AnalystRunner
from .conversation import ConversationRoute
from .diagnostics import measured, observe
from .free_flow import (
    analysis_status,
    analyst_trace_summary,
    intent_for_reply,
    interest_map,
    interview_phase,
    merge_analysis,
    replies_are_short,
    parse_command,
    should_offer_wrap_up,
    user_turn_count,
)
from .guardrail_flow import block_message, route_beside_judge
from .interviewer import DeterministicInterviewer, ProviderInterviewer, build_interviewer_request, compose_reply
from .models import ConversationTurn, InterviewAuditEvent, InterviewResult, InterviewState, NaturalResponse
from .natural_flow import _label_reference_type
from .orchestrator import InterviewCoordinator, _timed_turn
from . import texts as ftexts
from .review import (
    DeterministicReviewer,
    ProviderReviewer,
    build_review_request,
    new_review,
    render_review_text,
    validate_items,
)

# zh aliases for tests and old imports; the coordinator reads ``ftexts`` at call time.
RESUME_TEXT = ftexts.RESUME_TEXT["zh"]
CLOSING_TEXT = ftexts.CLOSING_TEXT["zh"]
EMPTY_CLOSING_TEXT = ftexts.EMPTY_CLOSING_TEXT["zh"]
GENERIC_REVIEW_ITEM = ftexts.GENERIC_REVIEW_ITEM["zh"]


def _interviewer_summary(out: Mapping[str, Any]) -> dict[str, Any]:
    summary = {k: out[k] for k in ("reply_kind", "used_intent", "repaired")}
    summary["options"] = len(out.get("options") or ())
    return summary


class FreeInterviewCoordinator(InterviewCoordinator):
    """Free-conversation coordinator: an interviewer replies every turn while an analyst runs in the background.

    The analyst's output is picked up one turn late (see ``AnalystRunner``) so the reply is never delayed by analysis.
    """

    def __init__(
        self,
        *,
        analyst: Any | None = None,
        interviewer: Any | None = None,
        reviewer: Any | None = None,
        on_analyst: Callable[[dict[str, Any]], None] | None = None,
        on_interviewer: Callable[[dict[str, Any]], None] | None = None,
        calibration_export: bool | None = False,
        known_background: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        # Profile items the user volunteered on the start page (age band,
        # occupation only). Not persisted: the caller passes it on every build.
        self._known_background = {k: v for k, v in (known_background or {}).items() if v}
        self._on_analyst = on_analyst if on_analyst is not None else (lambda summary: None)
        self._on_interviewer = on_interviewer if on_interviewer is not None else (lambda summary: None)
        super().__init__(calibration_export=calibration_export, **kwargs)
        client, model = getattr(self.extractor, "client", None), getattr(self.extractor, "model", None)
        # A provider-backed extractor implies a live client (same rule the base
        # class uses for the judge); otherwise the offline fixtures apply.
        self.analyst = analyst or (ProviderAnalyst(client, model=model) if client else DeterministicAnalyst())
        self.interviewer = interviewer or (
            ProviderInterviewer(client, model=model) if client else DeterministicInterviewer()
        )
        self.reviewer = reviewer or (ProviderReviewer(client, model=model) if client else DeterministicReviewer())
        self._analyst_runner = AnalystRunner(self.analyst)
        self._analyst_failed = False
        self._answer_kind = "free"
        self._answer_options: tuple[str, ...] = ()

    def close(self) -> None:
        """Stop the background analyst worker, then release the base coordinator's resources."""
        self._analyst_runner.close()
        super().close()

    def _adapter_identity(self) -> dict[str, str]:
        identity = super()._adapter_identity()
        identity["architecture"] = "free_conversation"
        return identity

    def safe_summary(self) -> dict[str, Any]:
        """Base-class summary plus whether an analysis is still running (no user content)."""
        summary = super().safe_summary()
        summary["analyst_in_flight"] = self._analyst_runner.in_flight
        return summary

    # -- entry points ------------------------------------------------------------------------

    @_timed_turn
    def start(self, *, persist_opening: bool = False) -> InterviewResult:
        """Open the conversation, or replay the last assistant message when resuming a saved session.

        ``persist_opening`` stores the greeting as a real transcript turn (used by the web run registry); by default it is only returned, as in the CLI.
        """
        self._drain_analyst()
        last = next((turn for turn in reversed(self.state.turns) if turn.speaker == "assistant"), None)
        if last is not None:
            paused = self.state.status == "paused_for_support"
            kind = "support_pause" if paused else "conversation"
            response = NaturalResponse(kind=kind, text=last.text, style=self.context.style, paused=paused)
            return InterviewResult(self.state.status, self.state, response)
        request = build_interviewer_request(
            self.state, "", route_hint=None, intent=None, offer_wrap_up=False,
            is_opening=True, opening_notice=self.context.opening_notice,
            known_background=self._known_background,
        )
        out = compose_reply(self.interviewer, request, self.state)
        self._on_interviewer(_interviewer_summary(out))
        response = NaturalResponse(kind="conversation", text=out["reply"], style=self.context.style)
        if not persist_opening:
            return InterviewResult(self.state.status, self.state, response)
        return self._commit_response(self._with_options(self._with_response(self.state, response), out), response)

    @_timed_turn
    def handle_user_input(self, value: Any, answer_kind: str | None = None) -> InterviewResult:
        """Handle one user message: commands, guardrails, then the interviewer reply.

        A message counts as a clicked choice only if it matches an option the last assistant message offered. The guardrail-redacted text is the only text stored or sent onward.
        """
        self._drain_analyst()
        if not isinstance(value, str) or not value.strip():
            return self._error_result("input_required")
        text = value.strip()
        # A choice only counts when the text is one of the options the latest
        # assistant message offered; anything else is a free answer.
        self._answer_options = self._latest_options() if answer_kind == "choice" else ()
        self._answer_kind = "choice" if text in self._answer_options else "free"
        command = parse_command(text)
        if command is not None:
            return self._handle_command(*command)
        if self.state.status == "completed":
            return self._error_result("interview_completed")
        if self.state.status == "paused_for_support":
            return self._error_result("support_pause_active")
        decision = guardrail_check(value)
        # Both names carry the redacted text from here on, so raw PII is never stored.
        text = decision.text
        observe("guardrail", f"{decision.action}:{decision.category}")
        self._on_guardrail(decision.summary())
        if decision.action in {"block", "pause"}:
            return block_message(self, text, decision)
        override, route = self._route(text, decision)
        if override is not None:
            return block_message(self, text, override)
        if self.state.status == "awaiting_final_review":
            if route.kind in {"assent", "finish"}:
                return self._review_confirm()
            return self._review_correction(text)
        if route.kind == "finish" or (route.kind == "assent" and self.state.progress.wrap_up_pending):
            return self._begin_review(control_text=text)
        return self._converse(text, route)

    def resume_support(self) -> InterviewResult:
        """Leave the support pause and continue the interview with a short neutral message."""
        if self.state.status != "paused_for_support":
            return self._error_result("support_pause_not_active")
        response = NaturalResponse(kind="conversation", text=ftexts.text(ftexts.RESUME_TEXT), style=self.context.style)
        state = self._with_response(replace(self.state, status="awaiting_next_narrative"), response)
        return self._commit_response(state, response)

    # -- commands ----------------------------------------------------------------------------

    def _handle_command(self, name: str, argument: str) -> InterviewResult:
        if name == "continue":
            return self.resume_support()
        if name == "finish":
            if argument:
                return self._error_result("finish_takes_no_argument")
            if self.state.status == "completed":
                return self._error_result("interview_completed")
            if self.state.status == "awaiting_final_review":
                return self._present_review(self.state, lead=None)
            return self._begin_review(control_text=None)
        if name == "review_remove":
            return self._review_remove(argument)
        if name == "review_confirm":
            return self._review_confirm()
        if name == "label":
            return _label_reference_type(self, argument)
        return self._error_result("command_not_supported")

    # -- perception --------------------------------------------------------------------------

    def _route(self, text: str, decision: Any) -> tuple[Any, ConversationRoute]:
        """Route as a hint for the interviewer; a routing failure never fails the turn."""

        def route_call() -> ConversationRoute:
            with measured("routing"):
                routed = self.conversation_policy.route(text, self.state)
            if not isinstance(routed, ConversationRoute):
                raise ValueError("invalid conversation route")
            routed.validate_spans(text)
            return routed

        try:
            if self.guardrail_judge is None:
                route = route_call()
            else:
                override, route_future = route_beside_judge(self, text, decision, route_call)
                if override is not None:
                    return override, ConversationRoute("conversation")
                route = route_future.result()
        except Exception:  # noqa: BLE001
            observe("routing", "failed_fallback")
            route = ConversationRoute("conversation")
        self._on_route_kind(route.kind)
        example_ids = tuple(getattr(self.conversation_policy, "last_example_ids", ()))
        if example_ids:
            observe("routing", f"fewshot:{len(example_ids)}")
            self._on_route_examples(example_ids)
        return None, route

    # -- the conversation turn ---------------------------------------------------------------

    def _converse(self, text: str, route: ConversationRoute) -> InterviewResult:
        user_turn = ConversationTurn(
            self._new_turn_id("turn"), "user", text, self.state.sequence + 1, self.state.conversation_id,
        )
        state = self.state.with_turn(user_turn)
        if self._answer_kind == "choice":
            meta = {**state.progress.turn_meta,
                    user_turn.turn_id: {"answer_kind": "choice", "options": list(self._answer_options)}}
            state = replace(state, progress=replace(state.progress, turn_meta=meta))
        users = user_turn_count(state)
        progress = state.progress
        status = analysis_status(progress, users, failed=self._analyst_failed)
        analysis = progress.analysis
        self._on_analyst(analyst_trace_summary(analysis, status))
        calm = route.kind == "support"
        # A stale analysis was made before the user's latest turn(s); following it
        # would skip what they just said, so the interviewer follows the user instead.
        intent = None if calm or status == "stale" else intent_for_reply(analysis)
        offer = not calm and should_offer_wrap_up(
            progress, users, enough_to_type=bool(analysis and analysis.get("enough_to_type")),
        )
        request = build_interviewer_request(
            state, text, route_hint=route.kind, intent=intent, offer_wrap_up=offer,
            is_opening=False, opening_notice=None,
            phase=interview_phase(analysis, users), known_background=self._known_background,
            interest_map=interest_map(analysis), replies_short=replies_are_short(state),
        )
        out = compose_reply(self.interviewer, request, state)
        out = {**out, "options": self._limited_options(state, out.get("options") or [])}
        self._on_interviewer({**_interviewer_summary(out), "answer_kind": self._answer_kind})
        offered = out["reply_kind"] == "wrap_up_offer"
        progress = replace(
            progress, wrap_up_pending=offered,
            wrap_up_offered_at=users if offered else progress.wrap_up_offered_at,
        )
        response = NaturalResponse(
            kind="support" if calm else "conversation", text=out["reply"], style=self.context.style,
        )
        state = self._with_response(replace(state, status="awaiting_next_narrative", progress=progress), response)
        result = self._commit_response(self._with_options(state, out), response)
        if result.error_code is None:
            self._submit_analysis()
        return result

    # -- choice options (R16) ----------------------------------------------------------------

    def _latest_options(self) -> tuple[str, ...]:
        last = next((turn for turn in reversed(self.state.turns) if turn.speaker == "assistant"), None)
        if last is None:
            return ()
        return tuple(self.state.progress.turn_meta.get(last.turn_id, {}).get("options", ()))

    def _limited_options(self, state: InterviewState, options: list[str]) -> list[str]:
        """Rate-limit options: never twice in a row, and at most about a third of replies after the opening."""

        if not options:
            return []
        assistants = [t for t in state.turns if t.speaker == "assistant"]
        meta = state.progress.turn_meta
        if assistants and meta.get(assistants[-1].turn_id, {}).get("options"):
            return []
        after_opening = assistants[1:]
        offered = sum(1 for t in after_opening if meta.get(t.turn_id, {}).get("options"))
        replies = len(after_opening) + 1
        return options if offered + 1 <= -(-replies // 3) else []

    def _with_options(self, state: InterviewState, out: Mapping[str, Any]) -> InterviewState:
        """Record the options offered with the assistant turn that ``_with_response`` just appended."""

        if not out.get("options"):
            return state
        meta = {**state.progress.turn_meta, state.turns[-1].turn_id: {"options": list(out["options"])}}
        return replace(state, progress=replace(state.progress, turn_meta=meta))

    # -- the analyst -------------------------------------------------------------------------

    def _submit_analysis(self) -> None:
        request = build_analyst_request(
            self.state.turns, self.state.progress.analysis, self._known_background,
            choice_turn_ids=frozenset(
                tid for tid, meta in self.state.progress.turn_meta.items() if meta.get("answer_kind") == "choice"
            ),
        )
        with measured("analyst_submit"):
            self._analyst_runner.submit({"user_turns": user_turn_count(self.state)}, request)

    def _drain_analyst(self) -> None:
        """Merge a finished background analysis. Never raises, never surfaces to the user."""

        with measured("analyst_poll"):
            polled = self._analyst_runner.poll()
        if polled is None:
            return
        meta, payload = polled
        state = self.state
        if isinstance(payload, Exception):
            self._analyst_failed = True
            observe("analyst", f"invalid:{type(payload).__name__}")
            event_type, status, detail = "analysis_failed", "failed", type(payload).__name__
        else:
            self._analyst_failed = False
            analysis = merge_analysis(state.progress.analysis, payload, meta["user_turns"])
            state = replace(state, progress=replace(state.progress, analysis=analysis))
            event_type, status, detail = "analysis_recorded", "ready", None
        state = replace(state, audit_events=state.audit_events + (InterviewAuditEvent(
            event_id=self._new_event_id("analysis", state), event_type=event_type,
            sequence=max(state.sequence, 1), status=status, detail=detail,
        ),))
        try:
            self._commit(state, self._verifier)
        except Exception:  # noqa: BLE001 - a background result must never become a user-facing error
            pass

    # -- review (HITL) -----------------------------------------------------------------------

    def _begin_review(self, *, control_text: str | None) -> InterviewResult:
        state = self.state
        if control_text is not None:
            state = state.with_turn(ConversationTurn(
                self._new_turn_id("turn"), "user", control_text, state.sequence + 1,
                state.conversation_id, turn_kind="conversation_control",
            ))
        if user_turn_count(state) == 0:
            response = NaturalResponse(kind="closing", text=ftexts.text(ftexts.EMPTY_CLOSING_TEXT), style=self.context.style)
            state = self._with_response(replace(state, status="completed"), response)
            return self._commit_response(state, response)
        texts = self._review_texts(state, removed=())
        review = new_review(texts)
        state = replace(state, status="awaiting_final_review", progress=replace(state.progress, review=review))
        return self._present_review(state, lead=None)

    def _review_texts(self, state: InterviewState, *, removed: tuple[str, ...]) -> list[str]:
        request = build_review_request(state.turns, removed)
        try:
            with measured("review_generation"):
                return validate_items(self.reviewer.generate(request), state)
        except Exception:  # noqa: BLE001
            observe("review", "fallback")
        try:
            return validate_items(DeterministicReviewer().generate(request), state)
        except ValueError:
            return [ftexts.text(ftexts.GENERIC_REVIEW_ITEM)]

    def _present_review(self, state: InterviewState, *, lead: str | None) -> InterviewResult:
        kwargs = {} if lead is None else {"lead": lead}
        response = NaturalResponse(
            kind="final_review", text=render_review_text(state.progress.review["items"], **kwargs),
            style=self.context.style,
        )
        self._on_interviewer({"reply_kind": "review", "used_intent": False, "repaired": False})
        return self._commit_response(self._with_response(state, response), response)

    def _review_correction(self, text: str) -> InterviewResult:
        """Free text during the review is a correction: record it, then regenerate the items."""

        state = self.state.with_turn(ConversationTurn(
            self._new_turn_id("turn"), "user", text, self.state.sequence + 1, self.state.conversation_id,
        ))
        previous = state.progress.review
        removed = tuple(item["text"] for item in previous["items"] if item["removed"])
        review = new_review(self._review_texts(state, removed=removed), previous)
        state = replace(state, progress=replace(state.progress, review=review))
        return self._present_review(state, lead=ftexts.text(ftexts.LEAD_CORRECTED))

    def _review_remove(self, item_id: str) -> InterviewResult:
        review = self.state.progress.review
        if self.state.status != "awaiting_final_review" or review is None:
            return self._error_result("review_not_active")
        items = [dict(item) for item in review["items"]]
        active = [item for item in items if not item["removed"]]
        if item_id.isdigit():
            # The chat text numbers the active items 1..n; accept that number as well as the id.
            target = active[int(item_id) - 1] if 1 <= int(item_id) <= len(active) else None
        else:
            target = next((item for item in active if item["item_id"] == item_id), None)
        if target is None:
            return self._error_result("review_item_unknown")
        target["removed"] = True
        state = replace(self.state, progress=replace(self.state.progress, review={**review, "items": items}))
        return self._present_review(state, lead=ftexts.text(ftexts.LEAD_REMOVED))

    def _review_confirm(self) -> InterviewResult:
        review = self.state.progress.review
        if self.state.status != "awaiting_final_review" or review is None:
            return self._error_result("review_not_active")
        self._drain_analyst()
        response = NaturalResponse(kind="closing", text=ftexts.text(ftexts.CLOSING_TEXT), style=self.context.style)
        progress = replace(self.state.progress, review={**review, "confirmed": True})
        state = self._with_response(replace(self.state, status="completed", progress=progress), response)
        return self._commit_response(state, response)

    # -- persistence -------------------------------------------------------------------------

    def _commit_response(self, state: InterviewState, response: NaturalResponse) -> InterviewResult:
        try:
            self._commit(state, self._verifier)
        except Exception:  # noqa: BLE001
            return self._error_result("interview_persistence_failed")
        return InterviewResult(self.state.status, self.state, response)


__all__ = ["FreeInterviewCoordinator"]
