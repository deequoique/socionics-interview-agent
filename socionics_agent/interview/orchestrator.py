"""Executable three-layer interview coordinator.

The coordinator is deliberately transactional at the boundaries:

``narrative -> candidates -> acceptance (default or explicit verification) ->
confirmed facts -> inference -> question intent -> rendering``.

A complete event candidate is accepted by default as soon as it exists
(present-and-continue); explicit ``verify``/``confirm``/``deny``/``correct``
remain for programmatic callers and for resuming a checkpoint that still
holds pending candidates. Candidate and provider failures leave the prior
durable state untouched.  A renderer response is only an expression-layer
output; it is never fed back to the theory adapter as evidence.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from functools import wraps
import json
from pathlib import Path
import threading
import time
from typing import Any

from .. import config
from ..constants import SOCIONICS_TYPES
from ..errors import FactGateError, SchemaError, ValidationError
from ..facts import (
    ConfirmedFacts,
    FactCandidate,
    FactCandidates,
    FactVerificationRequest,
    FactVerifier,
    RawElementObservation,
)
from ..inference import InferenceEngine, QuestionPlanner
from ..probe_bank import ProbeBank, ProbeItem, load_probe_bank
from .extractor import DeterministicFactExtractor
from .bayes import BayesParams, SHADOW_POSTERIOR_HISTORY_LIMIT, posterior as bayes_posterior
from .conversation import DeterministicConversationPolicy
from .convergence import decide as convergence_decide, probe_available_for_top2, select_probe
from .judge import (
    DeterministicJudge,
    JudgeProvider,
    JudgeRunner,
    ProviderJudge,
    build_request,
    prune_stale_citations,
    _validate_judgement,
)
from .observation_extractor import (
    DeterministicObservationExtractor,
    ObservationExtractor,
    ObservationRunner,
    ProviderObservationExtractor,
    build_observation_request,
)
from .models import (
    ConversationContext,
    ConversationTurn,
    Dialogue,
    InterviewAuditEvent,
    InterviewResult,
    InterviewState,
    NaturalResponse,
)
from .observations import ElementObservation, SubstitutionHint, build_profile, live_observations, locate_verbatim_span
from .progress import ConfirmationBinding, DraftExtraction, EventDraft, OutstandingProbe, SourceSpan, candidate_digest
from .natural_flow import handle_user_input
from .compatibility import recover_incomplete_candidates
from .renderer import ConversationRenderer
from .store import InterviewStoreError, PrivateInterviewStore
from . import texts as interview_texts
from .sufficiency import gate as sufficiency_gate
from .theory import DeterministicTheoryAdapter
from .diagnostics import measured, observe
from .recovery import preserve_failed_input


# Calibration export directory override (design SS2/PRD R6): ``None`` means
# "use ``config.calibration_dir()``" (git-ignored, local data only, default
# ``data/calibration``); tests patch this module attribute directly to
# redirect a run's export to a temporary directory without touching the
# environment.
_CALIBRATION_DIR: Path | None = None


class InterviewInputError(ValidationError):
    """Raised internally for a user action that is not legal in this state."""


_SAFE_ADAPTER_CODES = frozenset({
    "adapter_error",
    "fact_provider_error",
    "fact_provider_unavailable",
    "judge_provider_error",
    "judge_provider_unavailable",
    "observation_provider_error",
    "observation_provider_unavailable",
    "provider_configuration_error",
    "provider_credentials_missing",
    "provider_sdk_missing",
    "theory_provider_error",
    "theory_provider_unavailable",
})


def _safe_code(error: Exception, default: str) -> str:
    code = getattr(error, "code", None)
    if isinstance(code, str) and code in _SAFE_ADAPTER_CODES:
        return code
    if isinstance(error, FactGateError):
        return "fact_gate_rejected"
    return default


# Only exceptions raised by our own validation code (never provider output or
# user text) carry a message that is safe to surface in an audit event's
# ``detail``; every other exception type is reduced to its class name.
_SAFE_DETAIL_MESSAGE_TYPES = (SchemaError, ValidationError)


_JUDGE_FINISH_POLL_INTERVAL_SECONDS = 0.2


def _judge_finish_wait_seconds() -> float:
    """Bounded wait (seconds) for an in-flight/wanted judge at finish (design amendment).

    ``0`` disables the wait entirely. An invalid value falls back to the
    default rather than raising -- this only ever delays how promptly an
    interview closes, never a turn-path error.
    """

    return config.judge_finish_wait_seconds()


def _safe_failure_detail(error: Exception) -> str:
    class_name = type(error).__name__
    if isinstance(error, _SAFE_DETAIL_MESSAGE_TYPES):
        message = str(error).strip()
        if message:
            return f"{class_name}: {message[:80]}"
    return class_name


_turn_depth = threading.local()


def _timed_turn(method):
    """Method decorator: time one whole public entry point as ``turn_total`` (PRD R3).

    Wraps the *call*, never the body, so no existing method needs
    re-indenting and this cannot itself change what the method does --
    ``measured("turn_total")`` logs on every exit path (normal return or a
    raised exception) exactly as it does for any other stage.

    Re-entrant per thread: ``handle_user_input`` (``natural_flow.py``) itself
    calls ``coordinator.submit_narrative(...)`` for an ``event_contribution``
    or ``mixed`` route, so one HTTP turn can reach this decorator twice on
    the same call stack. Only the outermost call on the current thread is
    timed; a nested call runs unmeasured, so exactly one ``turn_total``
    record exists per processed turn (a background judge/observation worker
    thread never calls ``start``/``submit_narrative``/``handle_user_input``,
    so ``threading.local`` alone -- no coordinator-instance state -- is
    enough to track this).
    """

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        depth = getattr(_turn_depth, "value", 0)
        _turn_depth.value = depth + 1
        try:
            if depth:
                return method(self, *args, **kwargs)
            with measured("turn_total"):
                return method(self, *args, **kwargs)
        finally:
            _turn_depth.value = depth

    return wrapper


def _candidate_promotes_draft(candidate: FactCandidate, draft: EventDraft) -> bool:
    return (candidate.candidate_kind == "event_fact" and not candidate.missing_fields
            and candidate.candidate_id == draft.scope_id)


def _draft_matches_scope(candidate: EventDraft, active: EventDraft) -> bool:
    return candidate.scope_id == active.scope_id


def _reconcile_suspended_drafts(
    existing: tuple[EventDraft, ...],
    additions: tuple[EventDraft, ...],
    completed_scope_ids: set[str],
) -> tuple[EventDraft, ...]:
    """Keep independent event scopes distinct even when their sources overlap."""

    drafts = [draft for draft in existing if draft.scope_id not in completed_scope_ids]
    for draft in additions:
        if draft.scope_id in completed_scope_ids:
            continue
        index = next((i for i, current in enumerate(drafts)
                      if current.scope_id == draft.scope_id), None)
        if index is None:
            drafts.append(draft)
        else:
            drafts[index] = drafts[index].merge(draft)
    return tuple(drafts)


def _json_safe(value: Any) -> Any:
    """Convert frozen mappings/sequences into private-audit JSON values."""

    if isinstance(value, Mapping):
        return {str(key): _json_safe(child) for key, child in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json_safe(child) for child in value]
    return value


def _verification_turn_text(
    original: FactVerificationRequest | Mapping[str, Any] | str,
    request: FactVerificationRequest,
) -> str:
    """Keep the submitted verification payload private without exposing it in safe output."""

    if isinstance(original, str):
        return "[fact_verification] " + original.strip()
    if isinstance(original, Mapping):
        payload = _json_safe(original)
    else:
        payload = {
            "action": request.action,
            "candidate_id": request.candidate_id,
            "correction": _json_safe(request.correction),
            "response_turn_id": request.response_turn_id,
        }
    return "[fact_verification] " + json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


class InterviewCoordinator:
    """Run one persistent fact-gated interview session."""

    def __init__(
        self,
        *,
        extractor: Any | None = None,
        theory_adapter: Any | None = None,
        judge: JudgeProvider | None = None,
        observation_extractor: ObservationExtractor | None = None,
        probe_bank: ProbeBank | None = None,
        renderer: ConversationRenderer | None = None,
        conversation_policy: Any | None = None,
        planner: QuestionPlanner | None = None,
        inference_engine: InferenceEngine | None = None,
        store: PrivateInterviewStore | None = None,
        checkpoint_dir: str | Path = Path("data/checkpoints-fact-gated"),
        run_id: str = "interview_local",
        conversation_id: str | None = None,
        context: ConversationContext | Mapping[str, Any] | None = None,
        resume: bool = False,
        calibration_export: bool | None = None,
        on_plan: Callable[[Any, Any], None] | None = None,
        on_guardrail: Callable[[dict[str, Any]], None] | None = None,
        on_route_examples: Callable[[tuple[str, ...]], None] | None = None,
        on_route_kind: Callable[[str], None] | None = None,
        guardrail_judge: Any | None = None,
    ) -> None:
        # Optional LLM safety classifier run beside routing (see
        # ``guardrails/judge.py``); ``None`` (default) means rules only.
        self.guardrail_judge = guardrail_judge
        # Coordinator-level hook, no-op by default (``09-26-turn-trace``
        # design): invoked from ``_plan_and_render`` with the gate result and
        # the selected probe (or ``None``) right after planning, purely as a
        # side effect. Nothing here ever reads its return value or lets it
        # change what is asked -- a caller that never supplies one (every
        # pre-existing caller) gets byte-identical behaviour.
        self._on_plan = on_plan if on_plan is not None else (lambda gate_result, probe: None)
        # Same shape as ``on_plan``: receives the content-free guardrail summary.
        self._on_guardrail = on_guardrail if on_guardrail is not None else (lambda summary: None)
        # Receives the ids of the few-shot examples the router used this turn.
        self._on_route_examples = on_route_examples if on_route_examples is not None else (lambda ids: None)
        # Receives the routed intent kind (a fixed enum string, never user text).
        self._on_route_kind = on_route_kind if on_route_kind is not None else (lambda kind: None)
        self.extractor = extractor or DeterministicFactExtractor()
        # A provider-backed extractor (has a live ``client``) implies a real
        # interview worth collecting calibration data from; a deterministic/
        # offline extractor (tests, the evaluation harness) implies a
        # synthetic run that must never pollute the calibration dataset.
        # An explicit ``calibration_export`` always wins over this default.
        self._calibration_export_enabled = (
            calibration_export if calibration_export is not None else hasattr(self.extractor, "client")
        )
        self.theory_adapter = theory_adapter or DeterministicTheoryAdapter()
        if judge is not None:
            self.judge = judge
        elif hasattr(self.extractor, "client"):
            # Same rule as the conversation policy default below: a
            # provider-backed extractor implies a live client, so default the
            # judge to a provider call on the same client/model rather than
            # silently staying on the offline fixture (design §1/§8).
            self.judge = ProviderJudge(self.extractor.client, model=self.extractor.model)
        else:
            self.judge = DeterministicJudge()
        if observation_extractor is not None:
            self.observation_extractor = observation_extractor
        elif hasattr(self.extractor, "client"):
            # Same rule as ``judge``/``conversation_policy`` above: a
            # provider-backed extractor implies a live client, so default the
            # background observation extractor to a provider call on the
            # same client/model (design Amendment 2).
            self.observation_extractor = ProviderObservationExtractor(self.extractor.client, model=self.extractor.model)
        else:
            self.observation_extractor = DeterministicObservationExtractor()
        self._observation_runner = ObservationRunner(self.observation_extractor)
        # The shared probe bank JSON file is loaded lazily and defensively:
        # a caller that supplies one explicitly (tests, production wiring)
        # always gets exactly that bank; otherwise the real file is loaded on
        # first actual need and any load failure degrades to "no probes
        # available" (generic forward questions) rather than breaking every
        # interview turn, since most turns never reach the gate at all.
        self._probe_bank_instance: ProbeBank | None = probe_bank
        self._probe_bank_load_failed = False
        self._judge_runner = JudgeRunner(self.judge)
        if conversation_policy is None and hasattr(self.extractor, "client"):
            from .conversation_provider import ProviderConversationPolicy
            conversation_policy = ProviderConversationPolicy(self.extractor.client, model=self.extractor.model)
        self.conversation_policy = conversation_policy or DeterministicConversationPolicy()
        if renderer is None:
            composer = self.conversation_policy if hasattr(self.conversation_policy, "compose") else None
            renderer = ConversationRenderer(composer=composer)
        self.renderer = renderer
        self.planner = planner or QuestionPlanner()
        self.inference_engine = inference_engine or InferenceEngine()
        self.store = store or PrivateInterviewStore(checkpoint_dir, run_id)
        self.run_id = self.store.run_id
        self.conversation_id = conversation_id or f"conversation_{self.run_id}"
        self.context = ConversationContext.from_value(context)
        self._presentation_visible = not resume
        self._verifier: FactVerifier
        if resume:
            self.state = self.store.load()
            self._check_identity()
            # The checkpoint is authoritative for relationship-layer state;
            # a caller cannot accidentally reset pressure or style on resume.
            self.context = self.state.conversation_context
            self._verifier = self._verifier_from_state(self.state)
            recovered = recover_incomplete_candidates(self.state)
            if recovered is not self.state:
                self._commit(recovered, self._verifier)
            if self.state.pending_judge_trigger is not None:
                # The crashed/restarted process's in-flight computation is
                # gone; re-submit from the persisted trigger (design §2).
                profile = build_profile(
                    self.state.element_observations, self.state.confirmed_facts, self.state.event_life_domains,
                )
                last_judgement = self.state.judgements[-1] if self.state.judgements else None
                request = build_request(self.state, profile, last_judgement)
                live_ids = tuple(
                    item.observation_id
                    for item in live_observations(self.state.element_observations, self.state.confirmed_facts)
                )
                self._judge_runner.submit(self.state.pending_judge_trigger, request, live_ids)
            if self.state.pending_observation_ids:
                # Same rationale as the judge trigger above: the crashed/
                # restarted process's in-flight observation calls are gone,
                # re-submit one per still-pending confirmation id.
                turns_by_id = {turn.turn_id: turn for turn in self.state.turns}
                confirmed_by_id = {
                    fact.confirmation_id: fact for fact in self.state.confirmed_facts.all_facts()
                }
                for confirmation_id in self.state.pending_observation_ids:
                    fact = confirmed_by_id.get(confirmation_id)
                    if fact is None:
                        continue
                    source_texts = tuple(
                        turns_by_id[turn_id].text
                        for turn_id in fact.fact.source_turns
                        if turn_id in turns_by_id
                    )
                    request = build_observation_request(
                        situation=fact.fact.situation,
                        actual_action=fact.fact.actual_action,
                        decision_factors=fact.fact.decision_factors,
                        outcome=fact.fact.outcome,
                        source_texts=source_texts,
                    )
                    self._observation_runner.submit(confirmation_id, request)
        else:
            if self.store.exists:
                raise InterviewInputError("interview run already exists; use resume")
            self.state = InterviewState(
                run_id=self.run_id,
                conversation_id=self.conversation_id,
                conversation_context=self.context,
                adapter_identity=self._adapter_identity(),
            )
            self._verifier = FactVerifier()
            self._persist(self.state)

    @classmethod
    def resume(
        cls,
        *,
        checkpoint_dir: str | Path,
        run_id: str,
        extractor: Any | None = None,
        theory_adapter: Any | None = None,
        judge: JudgeProvider | None = None,
        observation_extractor: ObservationExtractor | None = None,
        probe_bank: ProbeBank | None = None,
        renderer: ConversationRenderer | None = None,
        planner: QuestionPlanner | None = None,
        inference_engine: InferenceEngine | None = None,
        context: ConversationContext | Mapping[str, Any] | None = None,
        conversation_policy: Any | None = None,
        calibration_export: bool | None = None,
        on_plan: Callable[[Any, Any], None] | None = None,
        on_guardrail: Callable[[dict[str, Any]], None] | None = None,
        on_route_examples: Callable[[tuple[str, ...]], None] | None = None,
        on_route_kind: Callable[[str], None] | None = None,
        guardrail_judge: Any | None = None,
    ) -> "InterviewCoordinator":
        """Rehydrate without running extraction or inference."""

        return cls(
            extractor=extractor,
            theory_adapter=theory_adapter,
            judge=judge,
            observation_extractor=observation_extractor,
            probe_bank=probe_bank,
            renderer=renderer,
            conversation_policy=conversation_policy,
            planner=planner,
            inference_engine=inference_engine,
            checkpoint_dir=checkpoint_dir,
            run_id=run_id,
            context=context,
            resume=True,
            calibration_export=calibration_export,
            on_plan=on_plan,
            on_guardrail=on_guardrail,
            on_route_examples=on_route_examples,
            on_route_kind=on_route_kind,
            guardrail_judge=guardrail_judge,
        )

    def close(self) -> None:
        """Release the background judge and observation runners' worker threads."""

        self._judge_runner.close()
        self._observation_runner.close()

    def _get_probe_bank(self) -> ProbeBank | None:
        if self._probe_bank_instance is not None or self._probe_bank_load_failed:
            return self._probe_bank_instance
        try:
            self._probe_bank_instance = load_probe_bank()
        except Exception:
            self._probe_bank_load_failed = True
            observe("probe_bank", "load_failed")
            return None
        observe("probe_bank", "loaded")
        return self._probe_bank_instance

    @property
    def confirmed_facts(self) -> ConfirmedFacts:
        return self.state.confirmed_facts

    @property
    def pending_candidates(self) -> tuple[FactCandidate, ...]:
        return self.state.pending_candidates

    @_timed_turn
    def start(self, *, persist_opening: bool = False) -> InterviewResult:
        """Return the current prompt, persisting any renewed presentation scope.

        ``persist_opening`` (default ``False``, so every existing caller --
        the CLI, every pre-existing test -- keeps its exact prior behaviour)
        additionally commits the opening prompt as an assistant turn on a
        session that has no turns at all yet. Without it, a brand-new
        session's opening line is only ever returned in this call's own
        ``InterviewResult`` and never enters ``state.turns`` (the CLI just
        prints it once). The web run registry (``09-26-interview-runs-api``)
        needs that opening line to survive as a real transcript turn --
        including across an eviction/resume cycle, since it calls
        ``start(persist_opening=True)`` once per coordinator build, fresh or
        resumed alike (the same call shape ``cli._interview`` already uses
        unconditionally after construction). The ``not self.state.turns``
        guard makes this a no-op on a resumed session that already has
        turns, so this never double-commits or replays a stale prompt.
        """

        self._drain_observation_runner()
        self._drain_judge_runner()
        recovered = recover_incomplete_candidates(self.state)
        if recovered is not self.state:
            try:
                self._commit(recovered, self._verifier)
            except Exception:
                return self._error_result("interview_persistence_failed")
        response = self._response_for_state()
        should_commit = (
            response.kind == "fact_confirmation"
            or self.state.progress.draft is not None
            or (persist_opening and not self.state.turns)
        )
        if should_commit:
            try:
                state = self.state
                if response.kind == "question" and state.progress.draft is not None:
                    state = replace(state, progress=replace(state.progress, requested_field=(
                        state.progress.requested_field or state.progress.draft.next_field)))
                self._commit(self._with_response(state, response), self._verifier)
            except Exception:
                return self._error_result("interview_persistence_failed")
        self._presentation_visible = response.kind == "fact_confirmation"
        return InterviewResult(self.state.status, self.state, response)

    @_timed_turn
    def submit_narrative(
        self,
        text: str,
        *,
        turn_id: str | None = None,
        context: ConversationContext | Mapping[str, Any] | None = None,
        new_event: bool = False,
        original_message: str | None = None,
        conversational_reply: str | None = None,
    ) -> InterviewResult:
        """Extract from one event scope; drafts cannot enter verification."""

        self._drain_observation_runner()
        self._drain_judge_runner()
        if self.state.status == "paused_for_support":
            return self._error_result("support_pause_active")
        if not isinstance(text, str) or not text.strip():
            return self._error_result("narrative_required")
        next_context = ConversationContext.from_value(context) if context is not None else self.context
        base_state = self.state
        source_span = None
        if original_message is not None:
            if not isinstance(original_message, str) or original_message.count(text) != 1 or not conversational_reply:
                return self._error_result("invalid_mixed_contribution")
            original_turn = ConversationTurn(
                self._new_turn_id("mixed"), "user", original_message,
                base_state.sequence + 1, base_state.conversation_id, turn_kind="conversation_control",
            )
            base_state = base_state.with_turn(original_turn)
            start = original_message.index(text)
            source_span = SourceSpan(original_turn.turn_id, start, start + len(text))
        proposed_turn = ConversationTurn(
            turn_id=turn_id or self._new_turn_id("turn"),
            speaker="user",
            text=text,
            sequence=base_state.sequence + 1,
            conversation_id=self.state.conversation_id,
            source_span=source_span,
        )
        previous = self.state.progress.draft if not new_event else None
        sources = set(previous.source_turns) if previous else set()
        dialogue = Dialogue(
            self.state.conversation_id,
            tuple(turn for turn in self.state.turns if turn.turn_id in sources) + (proposed_turn,),
            requested_field=self.state.progress.requested_field if previous else None,
            active_scope_id=previous.scope_id if previous else None,
        )
        try:
            with measured("extraction"):
                extracted = self.extractor.extract(dialogue)
            if not isinstance(extracted, (FactCandidates, DraftExtraction)):
                raise SchemaError("fact extractor returned an invalid result")
            extracted_candidates = extracted.candidates
            extracted_drafts = extracted.drafts if isinstance(extracted, DraftExtraction) else ()
            incomplete = tuple(c for c in extracted_candidates if c.candidate_kind == "event_fact" and c.missing_fields)
            extracted_drafts += tuple(EventDraft.from_candidate(candidate) for candidate in incomplete)
            extracted_candidates = tuple(c for c in extracted_candidates if c not in incomplete)
            eligible = set(dialogue.source_user_turn_ids)
            for item in (*extracted_drafts, *(c.fact for c in extracted_candidates)):
                if not item.source_turns or not set(item.source_turns) <= eligible:
                    raise SchemaError("extraction cites ineligible sources")
            # An unrelated partial must not replace the active scope simply
            # because a complete event was also extracted from this turn.
            if previous is None:
                active_draft = extracted_drafts[0] if extracted_drafts else None
                deferred_drafts = extracted_drafts[1:]
            else:
                matching = next((draft for draft in extracted_drafts
                                 if _draft_matches_scope(draft, previous)), None)
                promoted = any(_candidate_promotes_draft(candidate, previous)
                               for candidate in extracted_candidates)
                if promoted:
                    active_draft = None
                    deferred_drafts = tuple(draft for draft in extracted_drafts
                                            if not _draft_matches_scope(draft, previous))
                elif matching is not None:
                    active_draft = previous.merge(matching)
                    deferred_drafts = tuple(draft for draft in extracted_drafts
                                            if not _draft_matches_scope(draft, previous))
                else:
                    active_draft = previous
                    deferred_drafts = extracted_drafts
            completed_drafts = ()
            if active_draft is not None and not active_draft.missing_fields:
                extracted_candidates += (active_draft.to_candidate(dialogue.conversation_id),)
                completed_drafts = (active_draft,)
                active_draft = None
            trial_verifier = self._verifier_from_state(self.state)
            trial_verifier.add_candidates(FactCandidates(
                candidates=extracted_candidates,
                conversation_id=dialogue.conversation_id,
                auxiliary_signals=extracted.auxiliary_signals,
                extraction_version=getattr(extracted, "extraction_version", "conversation-draft.v1"),
            ))
            event_candidates = tuple(
                candidate
                for candidate in extracted_candidates
                if candidate.candidate_kind == "event_fact"
            )
            # Present-and-continue: a complete event accepts immediately and
            # never waits in the confirmation queue.
            complete_candidates = tuple(candidate for candidate in event_candidates if not candidate.missing_fields)
        except Exception as exc:
            return preserve_failed_input(
                self, original_message or text, _safe_code(exc, "fact_extraction_invalid"),
                detail=_safe_failure_detail(exc),
            )

        if extracted.auxiliary_signals is not None:
            next_context = self._context_from_signals(next_context, extracted.auxiliary_signals)
        completed_scope_ids = {candidate.candidate_id for candidate in complete_candidates}
        suspended = _reconcile_suspended_drafts(
            self.state.progress.suspended_drafts,
            deferred_drafts,
            completed_scope_ids,
        )
        if new_event and self.state.progress.draft:
            suspended += (self.state.progress.draft,)
        progress = replace(self.state.progress, draft=active_draft, suspended_drafts=suspended,
                           completed_drafts=self.state.progress.completed_drafts + completed_drafts,
                           requested_field=None, confirmation=None, recent_candidate_id=None,
                           clarification_streak=0, clarification_turn_id=None)
        trial_state = replace(
            base_state,
            conversation_context=next_context,
            auxiliary_signals=extracted.auxiliary_signals or self.state.auxiliary_signals,
            candidates=trial_verifier.candidates,
            pending_candidate_ids=self.state.pending_candidate_ids,
            progress=progress,
            confirmed_facts=trial_verifier.confirmed_facts,
            status="awaiting_narrative",
            audit_events=self.state.audit_events
            + (
                InterviewAuditEvent(
                    event_id=self._new_event_id("extract"),
                    event_type="candidates_extracted",
                    sequence=proposed_turn.sequence,
                    turn_id=proposed_turn.turn_id,
                    candidate_ids=tuple(candidate.candidate_id for candidate in extracted_candidates),
                    status="awaiting_narrative",
                ),
            ),
        ).with_turn(proposed_turn)
        accepted_extraction_version = getattr(extracted, "extraction_version", "conversation-draft.v1")
        for candidate in complete_candidates:
            trial_state = self._accept_candidate(
                trial_state, trial_verifier, candidate, extraction_version=accepted_extraction_version,
            )
        if trial_state.progress.outstanding_probe is not None:
            accepted_ids = {candidate.candidate_id for candidate in complete_candidates}
            new_confirmation_ids = frozenset(
                fact.confirmation_id
                for fact in trial_state.confirmed_facts.active_facts()
                if fact.candidate_id in accepted_ids
            )
            trial_state = self._check_probe_answer(
                trial_state, route_kind="event_contribution", anchor_turn=proposed_turn,
                new_confirmation_ids=new_confirmation_ids,
            )

        if complete_candidates and active_draft is None:
            return self._continue_after_acceptance(
                trial_state, trial_verifier, complete_candidates[-1], prefix=conversational_reply,
            )
        if active_draft is not None and active_draft.is_exhausted:
            # Every remaining missing field has spent its follow-up budget
            # (e.g. the user keeps answering a different field than asked):
            # move on instead of dead-ending into a non-question reply.
            progress = replace(trial_state.progress, draft=None, requested_field=None,
                               suspended_drafts=trial_state.progress.suspended_drafts + (active_draft,))
            trial_state = replace(trial_state, progress=progress)
            response = self.renderer.render_draft_exhausted(active_draft, next_context, state=trial_state)
        elif active_draft is not None:
            missing = active_draft.next_field
            progress = replace(trial_state.progress, requested_field=missing)
            trial_state = replace(trial_state, progress=progress)
            response = self._draft_question(trial_state)
        elif extracted_candidates:
            response = self.renderer.render_non_event(extracted_candidates, next_context, state=trial_state)
        else:
            response = self.renderer.render_narrative_request(next_context, state=trial_state)
        if response.paused:
            trial_state = replace(trial_state, status="paused_for_support")
        if conversational_reply:
            trial_state = trial_state.with_response_turn(conversational_reply, kind="conversation")
        trial_state = self._with_response(trial_state, response)
        try:
            self._commit(trial_state, trial_verifier)
        except Exception:
            return self._error_result("interview_persistence_failed")
        if conversational_reply:
            response = replace(response, text=conversational_reply + "\n\n" + response.text)
        return InterviewResult(self.state.status, self.state, response)

    def verify(
        self,
        response: FactVerificationRequest | Mapping[str, Any] | str,
        *,
        response_turn_id: str | None = None,
    ) -> InterviewResult:
        """Apply one explicit confirm/deny/correct action transactionally."""

        try:
            request = FactVerificationRequest.from_value(response)
        except Exception as exc:
            return self._error_result(_safe_code(exc, "fact_verification_invalid"))
        if request.candidate_id is None:
            return self._error_result("candidate_id_required")
        known_ids = {candidate.candidate_id for candidate in self.state.candidates}
        if request.candidate_id not in known_ids:
            return self._error_result("unknown_fact_candidate")
        pending_ids = set(self.state.pending_candidate_ids) | set(self.state.progress.suspended_candidate_ids)
        active_ids = {item.candidate_id for item in self.state.confirmed_facts.active_facts()}
        if request.action == "confirm" and request.candidate_id not in pending_ids:
            return self._error_result("candidate_not_pending")
        if request.action == "deny" and request.candidate_id not in pending_ids | active_ids:
            return self._error_result("candidate_not_editable")
        if request.action == "correct" and request.candidate_id not in pending_ids | active_ids:
            return self._error_result("candidate_not_editable")
        if request.action == "correct" and not self._correction_sources_are_valid(request.correction):
            return self._error_result("invalid_fact_source_turn")

        if response_turn_id is not None and request.response_turn_id is not None:
            if response_turn_id != request.response_turn_id:
                return self._error_result("response_turn_id_conflict")
        verification_id = response_turn_id or request.response_turn_id
        if verification_id is None:
            return self._error_result("response_turn_id_required")
        if verification_id in {turn.turn_id for turn in self.state.turns}:
            return self._error_result("response_turn_id_already_used")
        trial_request = replace(request, response_turn_id=verification_id)
        trial_verifier = self._verifier_from_state(self.state)
        before_active = self._active_projection(self.state.confirmed_facts)
        try:
            trial_facts = trial_verifier.verify(None, trial_request)
        except Exception as exc:
            return self._error_result(_safe_code(exc, "fact_verification_rejected"))
        after_active = self._active_projection(trial_facts)
        ledger_changed = trial_facts.ledger_version != self.state.confirmed_facts.ledger_version
        remaining = tuple(candidate_id for candidate_id in self.state.pending_candidate_ids if candidate_id != request.candidate_id)
        verification = trial_facts.verification_history[-1] if trial_facts.verification_history else None
        proposed_turn = ConversationTurn(
            turn_id=verification_id,
            speaker="user",
            text=_verification_turn_text(response, trial_request),
            sequence=self.state.sequence + 1,
            conversation_id=self.state.conversation_id,
            turn_kind="verification",
        )
        trial_state = replace(
            self.state,
            progress=replace(self.state.progress, confirmation=None, recent_candidate_id=request.candidate_id,
                             suspended_candidate_ids=tuple(cid for cid in self.state.progress.suspended_candidate_ids
                                                           if cid != request.candidate_id)),
            candidates=trial_verifier.candidates,
            pending_candidate_ids=remaining,
            confirmed_facts=trial_facts,
            sequence=self.state.sequence,
            turns=self.state.turns,
            audit_events=self.state.audit_events
            + (
                InterviewAuditEvent(
                    event_id=self._new_event_id("verify"),
                    event_type=f"fact_{request.action}",
                    sequence=self.state.sequence + 1,
                    turn_id=verification_id,
                    candidate_ids=(request.candidate_id,),
                    operation_id=None if verification is None else verification.operation_id,
                    resulting_fact_ids=tuple(
                        item.confirmation_id for item in trial_facts.active_facts()
                    ),
                    status="confirmed" if request.action in {"confirm", "correct"} else "denied",
                ),
            ),
        ).with_turn(proposed_turn)

        if remaining:
            if ledger_changed:
                # A ranking that cites a withdrawn or superseded fact must
                # never remain visible while another candidate is pending.
                trial_state = replace(
                    trial_state,
                    inference_state=None,
                    question_intent=None,
                    inference_status="not_started",
                    inference_error_code=None,
                )
            response_out = self.renderer.render_confirmation(
                tuple(candidate for candidate in trial_verifier.candidates if candidate.candidate_id in set(remaining)),
                trial_state.conversation_context,
            )
            if response_out.paused:
                trial_state = replace(trial_state, status="paused_for_support")
            else:
                trial_state = replace(trial_state, status="awaiting_confirmation")
            trial_state = self._with_response(trial_state, response_out)
            try:
                self._commit(trial_state, trial_verifier)
            except Exception:
                return self._error_result("interview_persistence_failed")
            return InterviewResult(self.state.status, self.state, response_out)

        active_changed = before_active != after_active
        new_inference = self.state.inference_state
        new_intent = self.state.question_intent
        response_out: NaturalResponse
        needs_inference = bool(after_active) and (
            active_changed or ledger_changed or self.state.inference_state is None
        )
        if needs_inference:
            # Fact verification is an independent durable boundary.  Commit
            # it before submitting the judge so a judge failure cannot erase
            # the user's confirmed fact. The judge only ever runs off the
            # turn path (PRD R3); this mirrors _continue_after_acceptance.
            fact_state = replace(
                trial_state,
                status="awaiting_next_narrative",
                inference_state=None,
                question_intent=None,
                inference_status="pending",
                inference_error_code=None,
            )
            fact_state = self._maybe_submit_judge(fact_state)
            try:
                self._commit(fact_state, trial_verifier)
            except Exception:
                return self._error_result("interview_persistence_failed")
            response_out, probe = self._plan_and_render(fact_state)
            new_status = "paused_for_support" if response_out.paused else "awaiting_next_narrative"
            trial_state = self._with_response(replace(fact_state, status=new_status), response_out, probe=probe)
            try:
                self._commit(trial_state, trial_verifier)
            except Exception:
                return self._error_result("interview_persistence_failed")
            return InterviewResult(self.state.status, self.state, response_out)
        elif active_changed and not after_active:
            new_inference = None
            new_intent = None
            response_out = self.renderer.render_narrative_request(self.context, state=trial_state)
            new_status = "paused_for_support" if response_out.paused else "awaiting_narrative"
        elif remaining:
            response_out = self.renderer.render_confirmation((), self.context)  # pragma: no cover
            new_status = "awaiting_confirmation"
        else:
            response_out = self.renderer.render_narrative_request(self.context, state=trial_state)
            new_status = "paused_for_support" if response_out.paused else "awaiting_narrative"

        trial_state = replace(
            trial_state,
            status=new_status,
            inference_state=new_inference,
            question_intent=new_intent,
            inference_status=(
                "not_started"
                if active_changed
                else self.state.inference_status
            ),
            inference_error_code=None if active_changed else self.state.inference_error_code,
        )
        if response_out.kind != "fact_confirmation":
            trial_state = self._with_response(trial_state, response_out)
        try:
            self._commit(trial_state, trial_verifier, engine=None)
        except Exception:
            return self._error_result("interview_persistence_failed")
        return InterviewResult(self.state.status, self.state, response_out)

    def confirm(self, candidate_id: str, *, response_turn_id: str | None = None) -> InterviewResult:
        return self.verify(
            FactVerificationRequest("confirm", candidate_id, response_turn_id=response_turn_id),
        )

    def deny(self, candidate_id: str, *, response_turn_id: str | None = None) -> InterviewResult:
        return self.verify(
            FactVerificationRequest("deny", candidate_id, response_turn_id=response_turn_id),
        )

    def correct(
        self,
        candidate_id: str,
        correction: Mapping[str, Any],
        *,
        response_turn_id: str | None = None,
    ) -> InterviewResult:
        if not isinstance(correction, Mapping):
            return self._error_result("correction_object_required")
        # Parsing belongs inside verify's recoverable input boundary.
        return self.verify({"action": "correct", "candidate_id": candidate_id,
                            "correction": correction, "response_turn_id": response_turn_id})

    def retry_inference(self) -> InterviewResult:
        """Force a fresh judge submission, ignoring the profile-digest dedup.

        ``:retry`` now means "re-submit the judge" (PRD R3): the judge only
        ever runs off the turn path, so this still has a one-turn lag before
        its result is visible to the planner.
        """

        if self.state.pending_candidate_ids:
            return self._error_result("confirmation_required_before_inference_retry")
        active = self.state.confirmed_facts.active_facts()
        if not active:
            return self._error_result("no_confirmed_facts")
        profile = build_profile(self.state.element_observations, self.state.confirmed_facts, self.state.event_life_domains)
        last_judgement = self.state.judgements[-1] if self.state.judgements else None
        trigger = f"retry:{profile.profile_digest}"
        request = build_request(self.state, profile, last_judgement)
        live_ids = tuple(
            item.observation_id
            for item in live_observations(self.state.element_observations, self.state.confirmed_facts)
        )
        self._judge_runner.submit(trigger, request, live_ids)
        state = replace(
            self.state, pending_judge_trigger=trigger, last_judge_attempt_digest=profile.profile_digest,
        )
        response, probe = self._plan_and_render(state)
        next_state = self._with_response(
            replace(state, status="paused_for_support" if response.paused else "awaiting_next_narrative"),
            response, probe=probe,
        )
        try:
            self._commit(next_state, self._verifier)
        except Exception:
            return self._error_result("interview_persistence_failed")
        return InterviewResult(self.state.status, self.state, response)

    @_timed_turn
    def handle_user_input(self, value: Any) -> InterviewResult:
        return handle_user_input(self, value)

    def _bound_candidate(self) -> FactCandidate | None:
        binding = self.state.progress.confirmation
        if binding is None or not self.state.turns or not self._presentation_visible:
            return None
        if self.state.turns[-1].turn_id != binding.presentation_turn_id:
            return None
        return next((c for c in self.pending_candidates if binding.matches(c)), None)

    def resume_support(self) -> InterviewResult:
        """Resume the pending non-analytic step after a support pause."""

        if self.state.status != "paused_for_support":
            return self._error_result("support_pause_not_active")
        if self.state.pending_candidate_ids:
            response = self.renderer.render_confirmation(self.state.pending_candidates, self.context)
            status = "awaiting_confirmation"
        elif self.state.question_intent is not None:
            response = self.renderer.render(self.state.question_intent, self.context, state=self.state)
            status = "paused_for_support" if response.paused else "awaiting_next_narrative"
        else:
            response = self.renderer.render_narrative_request(self.context, state=self.state)
            status = "paused_for_support" if response.paused else "awaiting_narrative"
        trial_state = self._with_response(replace(self.state, status=status), response)
        try:
            self._commit(trial_state, self._verifier)
        except Exception:
            return self._error_result("interview_persistence_failed")
        return InterviewResult(self.state.status, self.state, response)

    def safe_summary(self) -> dict[str, Any]:
        summary = self.state.to_safe_dict()
        # ``InterviewState`` cannot know about the runner (it is pure data);
        # this is coordinator-level, live status of the background judge.
        summary["judge_in_flight"] = self._judge_runner.in_flight
        return summary

    def _with_response(
        self, state: InterviewState, response: NaturalResponse, *, probe: ProbeItem | None = None,
    ) -> InterviewState:
        if response.kind == "question" and state.progress.draft and state.progress.requested_field:
            state = replace(state, progress=replace(state.progress,
                draft=state.progress.draft.asked(state.progress.requested_field)))
        state = state.with_response_turn(response.text, kind=response.kind)
        binding = None
        if response.kind == "fact_confirmation" and len(response.candidate_ids) == 1:
            candidate = next(c for c in state.pending_candidates if c.candidate_id == response.candidate_ids[0])
            binding = ConfirmationBinding(candidate.candidate_id, candidate.fact.revision,
                                          candidate_digest(candidate), state.turns[-1].turn_id,
                                          self.renderer.presentation_version)
        outstanding = state.progress.outstanding_probe
        asked_probe_ids = state.progress.asked_probe_ids
        asked_probe_elements = state.asked_probe_elements
        asked_contrast_keys = state.asked_contrast_keys
        if probe is not None:
            outstanding = OutstandingProbe(
                item_id=probe.item_id, element=probe.element, prompt_style=probe.prompt_style,
                asked_turn_id=state.turns[-1].turn_id,
            )
            if probe.item_id not in asked_probe_ids:
                # Additive: a probe is only ever asked once (one-shot rule,
                # see ``asked_probe_ids`` below), so each new item_id bumps
                # its element's count exactly once.
                asked_probe_elements = dict(asked_probe_elements)
                asked_probe_elements[probe.element] = asked_probe_elements.get(probe.element, 0) + 1
                if probe.role == "contrast_probe" and probe.contrast_key is not None:
                    asked_contrast_keys = tuple(dict.fromkeys(asked_contrast_keys + (probe.contrast_key,)))
            asked_probe_ids = tuple(dict.fromkeys(asked_probe_ids + (probe.item_id,)))
        return replace(
            state,
            asked_probe_elements=asked_probe_elements,
            asked_contrast_keys=asked_contrast_keys,
            progress=replace(
                state.progress, confirmation=binding, outstanding_probe=outstanding, asked_probe_ids=asked_probe_ids,
            ),
        )

    def _draft_question(self, state: InterviewState) -> NaturalResponse:
        draft = state.progress.draft
        started = time.perf_counter()
        # Local exact quotation needs no provider round trip and adds no premise.
        anchors = [turn.text for turn in state.turns if turn.is_source_turn
                   and turn.turn_id in draft.source_turns and len(turn.text) <= 200]
        response = self.renderer.render_draft_question(draft, state.conversation_context,
                                                   anchor_quote=anchors[-1] if anchors else None,
                                                   requested_field=state.progress.requested_field,
                                                   state=state)
        # Reason/stage kept exactly as before (draft handling coverage gap
        # closed by adding real ``elapsed_ms`` here, design R3); this still
        # includes whatever the renderer spent on a provider-composed
        # ``expression`` sub-stage, timed separately by ``_compose``.
        observe("draft_response", "local_grounded_question", elapsed_ms=(time.perf_counter() - started) * 1000)
        return response

    def _accept_candidate(
        self,
        state: InterviewState,
        verifier: FactVerifier,
        candidate: FactCandidate,
        *,
        extraction_version: str = "conversation-draft.v1",
    ) -> InterviewState:
        """Accept one complete ``event_fact`` candidate without waiting for assent.

        Present-and-continue: the candidate must already be known to
        ``verifier`` (via ``add_candidates``).  Confirmation is recorded
        through the same ledger contract as an explicit confirm, but the
        audit event type marks it as a default acceptance so
        ``safe_summary`` can distinguish the two.

        Any ``candidate.raw_element_observations`` are synthesized into full
        :class:`ElementObservation` rows tied to the newly minted
        ``confirmation_id`` and appended onto the returned state in the same
        transaction (never a separate ``store.save`` call); ``life_domain``,
        when set, is recorded alongside it. ``extraction_version`` identifies
        the extractor call that produced those observations; callers that
        did not run a fresh extraction (draft completion, correction
        revision) accept the default.
        """

        # A default acceptance is an application-recorded action, not user
        # narrative: it must not become an extraction source turn, so it is
        # recorded as a system verification turn.  The private store's
        # verification-turn contract accepts either a user verification turn
        # or a system turn with this exact accepted-by-default prefix (see
        # PrivateInterviewStore._require_verification_turn).
        turn = ConversationTurn(
            turn_id=self._new_turn_id("accept", state),
            speaker="system",
            text=f"[fact_verification] accepted_by_default {candidate.candidate_id}",
            sequence=state.sequence + 1,
            conversation_id=state.conversation_id,
            turn_kind="verification",
        )
        event_id = self._new_event_id("accept", state)
        new_state = state.with_turn(turn)
        verifier.confirm(candidate.candidate_id, response_turn_id=turn.turn_id)
        new_confirmation = next(
            item for item in verifier.confirmed_facts.active_facts()
            if item.candidate_id == candidate.candidate_id
        )
        turns_by_id = {item.turn_id: item for item in new_state.turns}
        source_texts = tuple(
            turns_by_id[turn_id].text
            for turn_id in candidate.fact.source_turns
            if turn_id in turns_by_id
        )
        verified_raw_observations: list[RawElementObservation] = []
        for raw in candidate.raw_element_observations:
            matched_span: str | None = None
            for text in source_texts:
                matched_span = locate_verbatim_span(raw.evidence_span, text)
                if matched_span is not None:
                    break
            if matched_span is None:
                observe("observations", "span_not_verbatim")
                continue
            if matched_span != raw.evidence_span:
                raw = replace(raw, evidence_span=matched_span)
            verified_raw_observations.append(raw)
        new_observations = tuple(
            ElementObservation.from_raw(
                raw,
                confirmation_id=new_confirmation.confirmation_id,
                index=index,
                extraction_version=extraction_version,
            )
            for index, raw in enumerate(verified_raw_observations)
        )
        event_life_domains = dict(new_state.event_life_domains)
        if candidate.life_domain is not None:
            event_life_domains[new_confirmation.confirmation_id] = candidate.life_domain
        # Background observation extraction (design Amendment 2): every
        # accepted event fact gets its own dedicated, smaller call, run off
        # the turn path via ``ObservationRunner``/``_drain_observation_runner``.
        # Any ``candidate.raw_element_observations`` above are kept too (they
        # are cheap when the fact call happens to return them), but coverage
        # no longer depends on the fact-extraction call alone.
        observation_request = build_observation_request(
            situation=candidate.fact.situation,
            actual_action=candidate.fact.actual_action,
            decision_factors=candidate.fact.decision_factors,
            outcome=candidate.fact.outcome,
            source_texts=source_texts,
        )
        with measured("observation_submit"):
            self._observation_runner.submit(new_confirmation.confirmation_id, observation_request)
        pending_observation_ids = tuple(
            dict.fromkeys(new_state.pending_observation_ids + (new_confirmation.confirmation_id,))
        )
        return replace(
            new_state,
            candidates=verifier.candidates,
            confirmed_facts=verifier.confirmed_facts,
            pending_candidate_ids=tuple(
                cid for cid in new_state.pending_candidate_ids if cid != candidate.candidate_id
            ),
            progress=replace(new_state.progress, recent_candidate_id=candidate.candidate_id, confirmation=None),
            element_observations=new_state.element_observations + new_observations,
            event_life_domains=event_life_domains,
            pending_observation_ids=pending_observation_ids,
            audit_events=new_state.audit_events
            + (
                InterviewAuditEvent(
                    event_id=event_id,
                    event_type="fact_accepted_by_default",
                    sequence=turn.sequence,
                    turn_id=turn.turn_id,
                    candidate_ids=(candidate.candidate_id,),
                    resulting_fact_ids=tuple(
                        item.confirmation_id for item in verifier.confirmed_facts.active_facts()
                    ),
                    status="confirmed",
                ),
            ),
        )

    def _continue_after_acceptance(
        self,
        state: InterviewState,
        verifier: FactVerifier,
        newest_candidate: FactCandidate,
        *,
        prefix: str | None = None,
        responder: Callable[[InterviewState], NaturalResponse] | None = None,
        status_override: str | None = None,
    ) -> InterviewResult:
        """Commit an acceptance and reply with a probe or a forward question.

        The synchronous per-acceptance theory call is retired (PRD R3): the
        judge only ever runs off the turn path, via ``_maybe_submit_judge``/
        ``_drain_judge_runner``. ``responder``/``status_override`` let a
        caller (e.g. a correction raised during final review) replace the
        default reply with a different composed reply and status while still
        going through the same commit boundary.
        """

        if prefix:
            state = state.with_response_turn(prefix, kind="conversation")
        fact_state = replace(
            state,
            status="awaiting_next_narrative",
            inference_state=None,
            question_intent=None,
            inference_status="pending",
            inference_error_code=None,
        )
        fact_state = self._maybe_submit_judge(fact_state)
        try:
            self._commit(fact_state, verifier)
        except Exception:
            return self._error_result("interview_persistence_failed")
        probe: ProbeItem | None = None
        if responder is not None:
            response = responder(fact_state)
        else:
            newest = next(
                (
                    item
                    for item in fact_state.confirmed_facts.active_facts()
                    if item.candidate_id == newest_candidate.candidate_id
                ),
                None,
            )
            response, probe = self._plan_and_render(
                fact_state, newest_fact=newest.fact if newest is not None else None,
            )
        new_status = "paused_for_support" if response.paused else (status_override or "awaiting_next_narrative")
        final_state = self._with_response(replace(fact_state, status=new_status), response, probe=probe)
        try:
            self._commit(final_state, verifier)
        except Exception:
            return self._error_result("interview_persistence_failed")
        if prefix:
            response = replace(response, text=prefix + "\n\n" + response.text)
        return InterviewResult(self.state.status, self.state, response)

    def _asked_probe_counts(self, state: InterviewState) -> dict[str, int]:
        """Map each element to how many probes targeting it were actually asked.

        Used by the sufficiency gate's ``elements_covered`` alternative
        clause (defect 6): "probed twice counts as covered" must count real
        asked probes (``progress.asked_probe_ids`` resolved through the
        probe bank), never reflective observations recorded on that element.

        ``state.asked_probe_elements`` is now maintained incrementally by
        ``_with_response`` and is the source of truth. The bank-based
        resolution below is only a fallback for checkpoints written before
        that field existed (empty ``asked_probe_elements`` but a non-empty
        ``progress.asked_probe_ids``).
        """

        if state.asked_probe_elements:
            return dict(state.asked_probe_elements)
        if not state.progress.asked_probe_ids:
            return {}
        bank = self._get_probe_bank()
        if bank is None:
            return {}
        by_id = {item.item_id: item for item in bank.items}
        counts: dict[str, int] = {}
        for item_id in state.progress.asked_probe_ids:
            item = by_id.get(item_id)
            if item is not None:
                counts[item.element] = counts.get(item.element, 0) + 1
        return counts

    def _maybe_submit_judge(self, state: InterviewState) -> InterviewState:
        """Submit the judge iff the gate is open and the profile actually changed.

        Subsumes both PRD triggers (gate-open, contrast-probe-answered) into
        one digest check (design §2): any accepted event or answered probe
        changes ``profile.profile_digest``, re-opening this check.

        ``JudgeRunner.submit`` never abandons a running judge call: if one is
        already in flight, this newest request is simply stashed as
        ``_wanted`` and started the moment the in-flight one is delivered.
        Either way, ``pending_judge_trigger`` is set to this trigger --
        "pending" means "wanted or in-flight", not "actively running" --
        so a finish-time wait or a later drain still knows a judgement for
        this profile is still outstanding.
        """

        profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
        last_judgement = state.judgements[-1] if state.judgements else None
        with measured("gate_evaluation"):
            gate_result = sufficiency_gate(
                profile, last_judgement=last_judgement, asked_probe_counts=self._asked_probe_counts(state),
                asked_contrast_keys=state.asked_contrast_keys,
            )
        if gate_result.open and profile.profile_digest != state.last_judge_attempt_digest:
            trigger = f"judge:{profile.profile_digest}"
            request = build_request(state, profile, last_judgement)
            live_ids = tuple(
                item.observation_id
                for item in live_observations(state.element_observations, state.confirmed_facts)
            )
            with measured("judge_submit"):
                self._judge_runner.submit(trigger, request, live_ids)
            state = replace(state, pending_judge_trigger=trigger, last_judge_attempt_digest=profile.profile_digest)
        return state

    def _recompute_shadow(self, state: InterviewState) -> InterviewState:
        """Recompute the Bayesian shadow posterior snapshot (design SS3, PRD R3).

        Shadow-only: this never feeds ``sufficiency.gate``,
        ``convergence.decide``/``select_probe``, or ``_plan_and_render`` --
        only the plain dict snapshot stored on ``state.shadow_posterior`` is
        later read by ``convergence.build_final_report``. Called at the end
        of ``_drain_observation_runner`` and whenever a substitution hint is
        recorded (``_check_probe_answer``), inside the same transaction as
        the caller's own state changes (design §2: "in the same
        transaction"). Never raises and never blocks a turn: a disabled/
        misconfigured posterior mode or any computation failure just leaves
        the previous snapshot (or ``None``) in place.
        """

        try:
            mode = config.posterior_mode()
        except Exception:
            return state
        if mode not in ("shadow", "advisory"):
            return state
        try:
            with measured("shadow_posterior"):
                live = live_observations(state.element_observations, state.confirmed_facts)
                result = bayes_posterior(live, state.substitution_hints, BayesParams())
                snapshot = result.to_dict()
        except Exception:
            observe("shadow_posterior", "compute_failed")
            return state
        history = (state.shadow_posterior_history + (snapshot,))[-SHADOW_POSTERIOR_HISTORY_LIMIT:]
        return replace(state, shadow_posterior=snapshot, shadow_posterior_history=history)

    def merge_questionnaire_observations(
        self, observations: Sequence[ElementObservation]
    ) -> InterviewState:
        """Merge an owner-imported questionnaire's observations into the ledger.

        Called by the web import job (``09-26-questionnaire-import``
        design), outside the normal turn path, once background extraction
        of the imported answers finishes -- the caller is expected to hold
        the run's own lock around this call so it never races a real turn's
        state mutation. Appends every row whose ``observation_id`` is new
        (idempotent against a duplicate call), audits
        ``questionnaire_observations_recorded`` with a count, and
        recomputes the shadow posterior exactly like
        ``_drain_observation_runner`` does. Deliberately does **not** call
        ``_maybe_submit_judge``: unlike a turn-path observation merge, this
        must not itself trigger a judge submission -- the next real turn's
        own drain/gate check is what may do that, keeping "judge only on
        profile change after a turn" intact even for this out-of-band
        merge. A no-op (returns the unchanged state) when every row is
        already present.
        """

        existing_ids = {item.observation_id for item in self.state.element_observations}
        new_rows = tuple(item for item in observations if item.observation_id not in existing_ids)
        if not new_rows:
            return self.state
        state = replace(
            self.state,
            element_observations=self.state.element_observations + new_rows,
            audit_events=self.state.audit_events + (
                InterviewAuditEvent(
                    event_id=self._new_event_id("questionnaire-obs"),
                    event_type="questionnaire_observations_recorded",
                    sequence=max(self.state.sequence, 1),
                    status="ready",
                    detail=f"count={len(new_rows)}",
                ),
            ),
        )
        state = self._recompute_shadow(state)
        self._commit(state, self._verifier)
        return self.state

    def set_reference_type(self, type_code: str) -> InterviewState:
        """Owner-only calibration tool: label this run with a trusted type (PRD R6).

        Never surfaced to the user as a conclusion -- ``:label``/
        ``--reference-type`` wiring (batch 2) only ever acknowledges the
        action, never echoing the code back in chat text. Validated eagerly
        so a typo fails loudly for the owner rather than silently no-op'ing.
        """

        if not isinstance(type_code, str) or type_code not in SOCIONICS_TYPES:
            raise ValidationError("reference_type must be a known socionics type")
        state = replace(self.state, reference_type=type_code)
        self._commit(state, self._verifier)
        return self.state

    def _drain_observation_runner(self) -> None:
        """Poll for completed background observation extractions and merge them.

        Drained at the start of every turn, before ``_drain_judge_runner``
        (design Amendment 2): newly merged observations can change the gate
        and immediately trigger a judge submission in the same drain. Never
        raises and never surfaces to the user: a failure is recorded as an
        ``observations_failed`` audit event and the fact's pending id is
        simply dropped (the fact itself is untouched; nothing retries a
        failed observation call). A superseded/withdrawn fact's arriving
        request is ignored -- its pending id is cleared with no observations
        added and no audit event.
        """

        with measured("observation_poll"):
            results = self._observation_runner.poll()
        if not results:
            return
        state = self.state
        changed = False
        for confirmation_id, payload in results:
            pending_ids = tuple(cid for cid in state.pending_observation_ids if cid != confirmation_id)
            active_by_id = {
                fact.confirmation_id: fact for fact in state.confirmed_facts.active_facts()
            }
            fact = active_by_id.get(confirmation_id)
            if fact is None:
                state = replace(state, pending_observation_ids=pending_ids)
                changed = True
                continue
            if isinstance(payload, Exception):
                error_code = _safe_code(payload, "observation_invalid")
                state = replace(
                    state,
                    pending_observation_ids=pending_ids,
                    audit_events=state.audit_events + (
                        InterviewAuditEvent(
                            event_id=self._new_event_id("obs-failed", state),
                            event_type="observations_failed",
                            sequence=max(state.sequence, 1),
                            resulting_fact_ids=(confirmation_id,),
                            status="failed",
                            error_code=error_code,
                        ),
                    ),
                )
                changed = True
                continue
            try:
                raw_observations = tuple(payload)
            except TypeError:
                raw_observations = ()
            turns_by_id = {turn.turn_id: turn for turn in state.turns}
            source_texts = tuple(
                turns_by_id[turn_id].text
                for turn_id in fact.fact.source_turns
                if turn_id in turns_by_id
            )
            verified_raw_observations: list[RawElementObservation] = []
            for raw in raw_observations:
                matched_span: str | None = None
                for text in source_texts:
                    matched_span = locate_verbatim_span(raw.evidence_span, text)
                    if matched_span is not None:
                        break
                if matched_span is None:
                    observe("observations", "span_not_verbatim")
                    continue
                if matched_span != raw.evidence_span:
                    raw = replace(raw, evidence_span=matched_span)
                verified_raw_observations.append(raw)
            extraction_version = str(
                getattr(self.observation_extractor, "model_version", "observation-extraction.v1")
            )
            new_observations = tuple(
                ElementObservation.from_raw(
                    raw, confirmation_id=confirmation_id, index=index, extraction_version=extraction_version,
                )
                for index, raw in enumerate(verified_raw_observations)
            )
            state = replace(
                state,
                element_observations=state.element_observations + new_observations,
                pending_observation_ids=pending_ids,
                audit_events=state.audit_events + (
                    InterviewAuditEvent(
                        event_id=self._new_event_id("obs-recorded", state),
                        event_type="observations_recorded",
                        sequence=max(state.sequence, 1),
                        resulting_fact_ids=(confirmation_id,),
                        status="ready",
                        detail=f"count={len(new_observations)}",
                    ),
                ),
            )
            changed = True
        if not changed:
            return
        state = self._recompute_shadow(state)
        state = self._maybe_submit_judge(state)
        try:
            self._commit(state, self._verifier)
        except Exception:
            pass

    def _drain_judge_runner(self) -> bool:
        """Poll for a completed judge result and commit it before this turn runs.

        Never raises and never surfaces to the user: a validation failure is
        recorded as a ``judgement_failed`` audit event and retried whenever
        the profile next changes; a persistence failure here is silently
        skipped so a background result can never itself produce a user-facing
        error (the caller's own commit still enforces durability for the
        turn's real work). Returns whether a result was actually drained
        (used by the bounded finish-wait to know when to stop polling).

        A drained judgement is recorded even when this profile has since
        moved on (its ``source_profile_digest`` need not equal the current
        profile's) -- it is still a valid judgement of a past state, and
        ``convergence.decide`` only ever reads the judgement sequence.
        ``pending_judge_trigger`` clears only when the runner has nothing
        left in flight or wanted; if delivering this result immediately
        started a newer "wanted" submission (``JudgeRunner.poll``), the
        trigger already recorded on ``state`` is left set so a later drain
        or the finish-time wait still waits for it.

        Citations are validated against the observation ids that were live
        *at request-build time* (``request_live_ids``, carried by the
        runner alongside the trigger/request) rather than whatever is live
        now: an observation withdrawn/superseded between submit and drain
        must never invalidate an otherwise-valid judgement that cited it.
        A citation that is no longer live *now* (drain time) is instead
        pruned from the recorded judgement (``prune_stale_citations``),
        which rejects outright only if no live citation remains. Every
        ``judgement_failed`` audit event carries a safe ``detail`` (our own
        validation message, or the failing exception's class name for a
        provider error) so a live rejection can be diagnosed after the
        fact.
        """

        with measured("judge_poll"):
            result = self._judge_runner.poll()
        if result is None:
            return False
        trigger, payload, request_live_ids = result
        still_pending = self._judge_runner.in_flight
        state = self.state
        pending_judge_trigger = state.pending_judge_trigger if still_pending else None
        if isinstance(payload, Exception):
            error_code = _safe_code(payload, "judgement_invalid")
            observe("judge", f"invalid:{type(payload).__name__}")
            state = replace(
                state,
                pending_judge_trigger=pending_judge_trigger,
                audit_events=state.audit_events + (
                    InterviewAuditEvent(
                        event_id=self._new_event_id("judge-failed", state),
                        event_type="judgement_failed",
                        sequence=max(state.sequence, 1),
                        status="failed",
                        error_code=error_code,
                        detail=type(payload).__name__,
                    ),
                ),
            )
        else:
            profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
            try:
                judgement = _validate_judgement(
                    payload, live_observation_ids=request_live_ids, source_profile_digest=profile.profile_digest,
                )
                drain_live_ids = {
                    item.observation_id
                    for item in live_observations(state.element_observations, state.confirmed_facts)
                }
                judgement = prune_stale_citations(judgement, drain_live_ids)
            except Exception as exc:
                error_code = _safe_code(exc, "judgement_invalid")
                observe("judge", f"invalid:{type(exc).__name__}")
                state = replace(
                    state,
                    pending_judge_trigger=pending_judge_trigger,
                    audit_events=state.audit_events + (
                        InterviewAuditEvent(
                            event_id=self._new_event_id("judge-failed", state),
                            event_type="judgement_failed",
                            sequence=max(state.sequence, 1),
                            status="failed",
                            error_code=error_code,
                            detail=_safe_failure_detail(exc),
                        ),
                    ),
                )
            else:
                state = replace(
                    state,
                    pending_judge_trigger=pending_judge_trigger,
                    judgements=state.judgements + (judgement,),
                    audit_events=state.audit_events + (
                        InterviewAuditEvent(
                            event_id=self._new_event_id("judge-recorded", state),
                            event_type="judgement_recorded",
                            sequence=max(state.sequence, 1),
                            operation_id=judgement.judgement_id,
                            status="ready",
                        ),
                    ),
                )
        try:
            self._commit(state, self._verifier)
        except Exception:
            pass
        return True

    def _await_judge_before_finish(self) -> None:
        """Bounded wait for an in-flight/wanted judge, only when the user is ending.

        This is the *only* place the turn path may block on the judge: the
        ordinary turn path only ever does a non-blocking
        ``_drain_judge_runner`` poll, so a slow provider never delays a
        mid-interview turn. At finish/final-review-close, though, losing the
        one judgement a long interview waited for to a one-poll race is
        worse than a short, bounded wait. Polls every
        ``_JUDGE_FINISH_POLL_INTERVAL_SECONDS`` up to
        ``SOCIONICS_JUDGE_FINISH_WAIT_SECONDS`` (default 25s; ``0``
        disables) and drains through the normal ``_drain_judge_runner``
        path, so whatever arrives is recorded exactly like an ordinary
        turn-time drain (``judgement_recorded``/``judgement_failed``) before
        the caller builds its final report. A timeout leaves
        ``pending_judge_trigger`` set (still "wanted or in-flight") and the
        report is built from whatever judgements already landed.
        """

        if not self._judge_runner.in_flight:
            return
        wait_seconds = _judge_finish_wait_seconds()
        if wait_seconds <= 0:
            return
        started = time.monotonic()
        deadline = started + wait_seconds
        while self._judge_runner.in_flight and time.monotonic() < deadline:
            if not self._drain_judge_runner():
                time.sleep(_JUDGE_FINISH_POLL_INTERVAL_SECONDS)
        outcome = "timeout" if self._judge_runner.in_flight else "ok"
        observe("judge_finish_wait", outcome, elapsed_ms=(time.monotonic() - started) * 1000)

    def _plan_and_render(
        self, state: InterviewState, *, newest_fact: Any | None = None,
    ) -> tuple[NaturalResponse, ProbeItem | None]:
        """Planner priority (design §5): probe for the gate/top-2, else a forward question.

        Never touches durable state itself; the caller commits via
        ``_with_response(..., probe=probe)``.
        """

        profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
        last_judgement = state.judgements[-1] if state.judgements else None
        with measured("gate_evaluation"):
            gate_result = sufficiency_gate(
                profile, last_judgement=last_judgement, asked_probe_counts=self._asked_probe_counts(state),
                asked_contrast_keys=state.asked_contrast_keys,
            )
        excluded = state.progress.asked_probe_ids
        bank = self._get_probe_bank()
        probe: ProbeItem | None = None
        if bank is not None:
            margin_delta = None
            if len(state.judgements) >= 2:
                previous = state.judgements[-2]
                margin_delta = (
                    (last_judgement.top3[0][1] - last_judgement.top3[1][1])
                    - (previous.top3[0][1] - previous.top3[1][1])
                )
            probe_available = probe_available_for_top2(last_judgement, bank, excluded)
            outcome = convergence_decide(
                state.judgements, profile, probe_available=probe_available, margin_delta=margin_delta,
            )
            # Element probes are only offered once the base coverage floor
            # (min_events/min_domains) is already satisfied: asking a probe
            # bank question after just one or two events reads as an abrupt
            # topic jump into a classification questionnaire (defect 3). A
            # contrast probe is unaffected -- it only ever appears once a
            # judgement exists, which itself implies the gate already opened.
            base_requirements_met = not any(
                reason in ("min_events", "min_domains") for reason in gate_result.missing
            )
            effective_gate_result = (
                gate_result if base_requirements_met else replace(gate_result, next_probe_targets=())
            )
            with measured("probe_selection"):
                probe = select_probe(effective_gate_result, last_judgement, outcome, bank, excluded)
        # Trace hook (09-26-turn-trace design, ``on_plan``): a no-op unless a
        # caller (the web run registry) supplied one; never affects what is
        # asked next.
        self._on_plan(gate_result, probe)
        if probe is None:
            response = self.renderer.render_continue(self.context, fact=newest_fact, missing_fact=None, state=state)
            return response, None
        response = self.renderer.render_probe(probe, self.context, state=state)
        return response, probe

    def _check_probe_answer(
        self,
        state: InterviewState,
        *,
        route_kind: str,
        anchor_turn: ConversationTurn,
        new_confirmation_ids: frozenset[str] = frozenset(),
    ) -> InterviewState:
        """Detect whether the outstanding probe was just answered (design §5).

        No-op when there is no outstanding probe. A fresh ``event_fact``
        observation on the probed element always counts as an answer; a
        ``reflective_open`` probe additionally accepts a non-event
        conversational reply via one bounded synchronous extraction call.
        Otherwise the probe is cleared without being marked answered
        (one-shot rule): its id stays in ``asked_probe_ids`` so the planner
        offers a different item for the same element later if still needed.

        Substitution hint (shadow-posterior design §2, PRD R4): when the
        probe targeted element X and the turn that clears it yields
        observations on other elements but none on X, that is recorded as a
        :class:`~.observations.SubstitutionHint` -- weak evidence, read only
        by the shadow Bayesian layer, that X sits in a weak position the
        respondent steered away from. Never recorded when X itself was
        observed, and never recorded when nothing at all was observed (no
        evidence either way).
        """

        outstanding = state.progress.outstanding_probe
        if outstanding is None:
            return state
        turn_observed_elements = {
            observation.element
            for observation in state.element_observations
            if observation.source_kind == "event_fact" and observation.confirmation_id in new_confirmation_ids
        }
        answered = outstanding.element in turn_observed_elements
        if not answered and outstanding.prompt_style == "reflective_open" and route_kind in {
            "conversation", "clarification", "support",
        }:
            raw_observations = self._extract_reflection(state, anchor_turn, outstanding.element)
            matched_raw_observations: list[RawElementObservation] = []
            for item in raw_observations:
                matched_span = locate_verbatim_span(item.evidence_span, anchor_turn.text)
                if matched_span is None:
                    observe("observations", "span_not_verbatim")
                    continue
                if matched_span != item.evidence_span:
                    item = replace(item, evidence_span=matched_span)
                matched_raw_observations.append(item)
            raw_observations = tuple(matched_raw_observations)
            if raw_observations:
                extraction_version = str(getattr(self.extractor, "model_version", "reflection-extraction.v1"))
                new_observations = tuple(
                    ElementObservation.from_raw_reflective(
                        raw,
                        anchor_turn_id=anchor_turn.turn_id,
                        index=index,
                        probe_item_id=outstanding.item_id,
                        extraction_version=extraction_version,
                    )
                    for index, raw in enumerate(raw_observations)
                )
                state = replace(state, element_observations=state.element_observations + new_observations)
                turn_observed_elements = {item.element for item in new_observations}
                answered = outstanding.element in turn_observed_elements
        progress = replace(
            state.progress,
            outstanding_probe=None,
            answered_probe_ids=(
                tuple(dict.fromkeys(state.progress.answered_probe_ids + (outstanding.item_id,)))
                if answered
                else state.progress.answered_probe_ids
            ),
        )
        state = replace(state, progress=progress)
        if not answered:
            other_elements = tuple(sorted(turn_observed_elements - {outstanding.element}))
            if other_elements:
                hint = SubstitutionHint(
                    hint_id=f"hint_{self.run_id}_{len(state.substitution_hints) + 1:04d}",
                    probe_item_id=outstanding.item_id,
                    element=outstanding.element,
                    observed_elements=other_elements,
                    turn_id=anchor_turn.turn_id,
                )
                state = replace(state, substitution_hints=state.substitution_hints + (hint,))
                state = self._recompute_shadow(state)
        return state

    def _extract_reflection(
        self, state: InterviewState, anchor_turn: ConversationTurn, element: str,
    ) -> tuple[Any, ...]:
        """Bounded, silent-fail reflective extraction (design §5, R6).

        Matches every other non-critical extraction failure in this module:
        an exception here never surfaces to the user, it just yields no
        observations.
        """

        if not hasattr(self.extractor, "extract_reflection"):
            return ()
        dialogue = Dialogue(state.conversation_id, (anchor_turn,))
        try:
            with measured("reflection_extraction"):
                return self.extractor.extract_reflection(dialogue, element=element)
        except Exception:
            return ()

    def _run_inference(
        self, state: InterviewState, verifier: FactVerifier
    ) -> tuple[InterviewState, InferenceEngine | None, str | None]:
        """Run one theory inference pass against ``state``'s confirmed facts.

        Never raises: on success returns a state with a ready inference and
        question intent; on failure returns a state recording the failure
        (audited, no inference/question intent) plus the safe error code.
        The caller decides how to commit and respond in either case.
        """

        trial_engine = InferenceEngine()
        try:
            with measured("inference"):
                new_inference = trial_engine.update(state.confirmed_facts, self.theory_adapter)
            new_intent = self.planner.plan(new_inference)
        except Exception as exc:
            error_code = _safe_code(exc, "theory_output_invalid")
            failed_state = replace(
                state,
                inference_state=None,
                question_intent=None,
                inference_status="failed",
                inference_error_code=error_code,
                last_error_code=error_code,
                audit_events=state.audit_events
                + (
                    InterviewAuditEvent(
                        event_id=self._new_event_id("inference-failed"),
                        event_type="inference_failed",
                        sequence=state.sequence,
                        candidate_ids=tuple(
                            item.candidate_id for item in state.confirmed_facts.active_facts()
                        ),
                        status="failed",
                        error_code=error_code,
                    ),
                ),
            )
            return failed_state, None, error_code
        new_state = replace(
            state,
            inference_state=new_inference,
            question_intent=new_intent,
            inference_status="ready",
            inference_error_code=None,
            last_error_code=None,
        )
        return new_state, trial_engine, None

    def _commit(
        self,
        state: InterviewState,
        verifier: FactVerifier,
        *,
        engine: InferenceEngine | None = None,
    ) -> None:
        newly_completed = state.status == "completed" and self.state.status != "completed"
        with measured("store_commit"):
            self.store.save(state)
        self.state = state
        self._presentation_visible = state.progress.confirmation is not None
        self.context = state.conversation_context
        self._verifier = verifier
        if engine is not None:
            self.inference_engine = engine
        if newly_completed and self._calibration_export_enabled:
            self._export_calibration(state)

    def _export_calibration(self, state: InterviewState) -> None:
        """Write the calibration dataset file on completion (PRD R6, design §2).

        Only called when ``self._calibration_export_enabled`` (see
        ``__init__``'s ``calibration_export`` kwarg) -- a synthetic run
        (deterministic/offline extractor, e.g. tests or the evaluation
        harness) must never pollute the calibration dataset by default.
        Best-effort and silent: the interview has already closed
        successfully by the time this runs, so a filesystem failure here is
        only a lost training-data side effect, never a user-facing error.
        Contains no evidence spans or raw turn text -- only ids, type codes,
        counts, and the judge's short internal ``notes_zh`` rationale (never
        shown to the user).
        """

        try:
            calibration_dir = _CALIBRATION_DIR if _CALIBRATION_DIR is not None else config.calibration_dir()
            calibration_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "run_id": state.run_id,
                "conversation_id": state.conversation_id,
                "reference_type": state.reference_type,
                "adapter_identity": dict(state.adapter_identity),
                "observations": [
                    {
                        "observation_id": item.observation_id,
                        "confirmation_id": item.confirmation_id,
                        "element": item.element,
                        "attitude": item.attitude,
                        "dimension_marker": item.dimension_marker,
                        "confidence": item.confidence,
                        "source_kind": item.source_kind,
                        "probe_item_id": item.probe_item_id,
                        "anchor_turn_id": item.anchor_turn_id,
                        "extraction_version": item.extraction_version,
                    }
                    for item in state.element_observations
                ],
                "substitution_hints": [item.to_dict() for item in state.substitution_hints],
                "judgements": [item.to_dict() for item in state.judgements],
                "shadow_posterior": (
                    dict(state.shadow_posterior) if state.shadow_posterior is not None else None
                ),
                "shadow_posterior_history": [dict(item) for item in state.shadow_posterior_history],
            }
            path = calibration_dir / f"{state.run_id}.json"
            path.write_text(
                json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2),
                encoding="utf-8",
            )
            observe("calibration_export", "ok")
        except Exception:
            observe("calibration_export", "failed")

    def _persist(self, state: InterviewState) -> None:
        self.store.save(state)

    def _check_identity(self) -> None:
        expected = self._adapter_identity()
        saved = dict(self.state.adapter_identity)
        for key in ("extractor", "theory"):
            if saved.get(key) != expected.get(key):
                raise InterviewStoreError("interview adapter identity mismatch")

    def _adapter_identity(self) -> dict[str, str]:
        extractor_id = str(getattr(self.extractor, "model_version", type(self.extractor).__name__))
        theory_id = str(getattr(self.theory_adapter, "version", getattr(self.theory_adapter, "model_version", type(self.theory_adapter).__name__)))
        judge_id = str(getattr(self.judge, "model_version", type(self.judge).__name__))
        return {
            "architecture": "fact_gated_three_layer",
            "extractor": extractor_id,
            "theory": theory_id,
            "judge": judge_id,
            "renderer": type(self.renderer).__name__,
        }

    def _response_for_state(self) -> NaturalResponse:
        if self.state.status == "awaiting_final_review":
            active = self.state.confirmed_facts.active_facts()
            if not active:
                return self.renderer.render_closing(self.context, state=self.state)
            return self.renderer.render_final_review(
                tuple(item.fact for item in active), self.context, state=self.state,
            )
        if self.state.status == "awaiting_confirmation":
            return self.renderer.render_confirmation(self.state.pending_candidates, self.context)
        if self.state.status == "paused_for_support":
            if self.state.question_intent is not None:
                return self.renderer.render(self.state.question_intent, replace(self.context, crisis=True),
                                            state=self.state)
            return self.renderer.render_narrative_request(replace(self.context, crisis=True), state=self.state)
        if self.state.progress.draft is not None:
            return self._draft_question(self.state)
        if self.state.progress.outstanding_probe is not None and self.state.status in {
            "awaiting_narrative", "awaiting_next_narrative",
        }:
            # Only matters on a resumed session between a probe being asked
            # and answered; the last assistant turn already holds this text,
            # so this is idempotent, not a new question (design §7).
            bank = self._get_probe_bank()
            probe = (
                next((item for item in bank.items
                      if item.item_id == self.state.progress.outstanding_probe.item_id), None)
                if bank is not None else None
            )
            if probe is not None:
                return self.renderer.render_probe(probe, self.context, state=self.state)
        if self.state.question_intent is not None and self.state.status == "awaiting_next_narrative":
            return self.renderer.render(self.state.question_intent, self.context, state=self.state)
        if self.state.status == "awaiting_next_narrative":
            # No draft, no outstanding probe, no legacy question_intent: this
            # status is only ever entered after an acceptance (never on the
            # very first turn), so the last reply was a generic forward
            # question (render_continue), not the opening prompt. Rebuilding
            # it here matters once defect 3 stopped an element probe from
            # being offered on nearly every turn, which used to mask this gap
            # via the outstanding_probe branch above.
            active = self.state.confirmed_facts.active_facts()
            newest = active[-1].fact if active else None
            return self.renderer.render_continue(self.context, fact=newest, missing_fact=None, state=self.state)
        return self.renderer.render_narrative_request(self.context, state=self.state)

    def _error_result(self, code: str) -> InterviewResult:
        # An error is not a confirmation prompt, even when persistence rolls
        # back to a checkpoint that still records an earlier presentation.
        self._presentation_visible = False
        return InterviewResult(
            self.state.status,
            self.state,
            NaturalResponse(
                kind="error",
                text=interview_texts.text(interview_texts.ERROR_TEXT),
                style=self.context.style,
            ),
            error_code=code,
        )

    def _new_turn_id(self, prefix: str, state: InterviewState | None = None) -> str:
        base = self.state if state is None else state
        return f"{prefix}_{self.run_id}_{base.sequence + 1:04d}"

    def _new_event_id(self, prefix: str, state: InterviewState | None = None) -> str:
        base = self.state if state is None else state
        return f"audit_{prefix}_{self.run_id}_{len(base.audit_events) + 1:04d}"

    @staticmethod
    def _verifier_from_state(state: InterviewState) -> FactVerifier:
        # Rehydrate through the typed constructor.  The core verifier's
        # serialized form also requires derived candidate_statuses, which are
        # intentionally not duplicated in the interview checkpoint.
        return FactVerifier(
            candidates=state.candidates,
            confirmed_facts=state.confirmed_facts,
        )

    @staticmethod
    def _active_projection(confirmed: ConfirmedFacts) -> tuple[dict[str, Any], ...]:
        return tuple(item.inference_dict() for item in confirmed.active_facts())

    @staticmethod
    def _context_from_signals(context: ConversationContext, signals: Any) -> ConversationContext:
        intensity = getattr(signals, "emotion_intensity", None)
        if intensity is None:
            return context
        pressure = context.pressure_level
        if intensity >= 0.9:
            pressure = "elevated"
        return replace(context, emotion_intensity=float(intensity), pressure_level=pressure)

    def _correction_sources_are_valid(self, correction: Any) -> bool:
        if correction is None:
            return False
        if hasattr(correction, "source_turns"):
            sources = getattr(correction, "source_turns")
        elif isinstance(correction, Mapping):
            nested = correction.get("fact", correction.get("event_fact"))
            if isinstance(nested, Mapping):
                sources = nested.get("source_turns")
            else:
                sources = correction.get("source_turns")
        else:
            return False
        if sources is None:
            return True
        if isinstance(sources, (str, bytes, bytearray)) or not isinstance(sources, Sequence):
            return False
        user_turn_ids = {turn.turn_id for turn in self.state.turns if turn.is_source_turn}
        return bool(sources) and all(source in user_turn_ids for source in sources)


__all__ = ["InterviewCoordinator", "InterviewInputError"]
