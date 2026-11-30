"""Legacy whole-response controller for the adaptive 24-question replay.

The A1 acceptance path is now :mod:`socionics_agent.loop` plus
:mod:`socionics_agent.tools`.  This module remains available for migration,
baseline regression tests, and older artifacts; it is not the A1 tool-loop
runtime.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .adapters import AdapterError, AgentAdapter
from .constants import PROTOCOL_VERSION, QUESTION_IDS, STATUS_VALUES
from .errors import SchemaError, ValidationError
from .protocol import frozen_protocol
from .schemas import (
    AdapterRequest,
    AgentCase,
    AgentResponse,
    Answer,
    CandidateState,
    CandidateUpdate,
    FinalReport,
    QuestionBank,
    RunResult,
    RunState,
    TurnRecord,
    derive_run_id,
)


class AgentRunError(RuntimeError):
    """A public, non-sensitive description of an unsuccessful run."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.public_message = message


@dataclass
class Adaptive24QController:
    """Legacy/non-A1 whole-response controller.

    New experiments should use :class:`socionics_agent.loop.ToolLoop`, which
    keeps model actions small and lets the workflow own the full state.
    """

    question_bank: QuestionBank
    protocol_version: str = PROTOCOL_VERSION
    max_retries: int = 1
    strict_complete_case: bool = True

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if self.protocol_version != PROTOCOL_VERSION:
            raise ValueError(f"unknown protocol version: {self.protocol_version}")

    @classmethod
    def default(cls, **kwargs: Any) -> "Adaptive24QController":
        return cls(question_bank=QuestionBank.default(), **kwargs)

    def run(
        self,
        case: AgentCase,
        adapter: AgentAdapter,
        *,
        run_id: str | None = None,
        nonce: str = "",
    ) -> RunResult:
        """Replay the full frozen 24Q bank and return a safe result object.

        The first adapter call chooses a question without seeing any answer.
        Each subsequent call sees the answer to the previous selection and
        may update candidates before choosing another unused question.  Once
        q24 has been selected, a finalization call lets the adapter analyze
        that last answer.  The controller never honors ``agent_would_stop`` in
        v0; it is recorded for later analysis.
        """

        resolved_run_id = run_id or derive_run_id(case.respondent_id, nonce=nonce)
        model_version = getattr(adapter, "model_version", type(adapter).__name__)
        state = RunState.new(
            run_id=resolved_run_id,
            protocol_version=self.protocol_version,
            model_version=str(model_version),
            question_budget=24,
        )
        turns: list[TurnRecord] = []

        try:
            self._validate_case(case)
            available_ids = list(QUESTION_IDS)
            last_answer: Answer | None = None
            previous_top4: tuple[str, ...] | None = None

            # One planning/analysis call for each selection, followed by one
            # finalization call to process the answer to q24.
            for turn_index in range(1, 26):
                analyzed_answer_id = None if last_answer is None else last_answer.answer_id
                processed_count = len(state.answered_question_ids)
                available_questions = tuple(
                    self.question_bank.get(question_id)
                    for question_id in available_ids
                )
                known_answers = tuple(
                    case.answer_for(question_id)
                    for question_id in state.answered_question_ids
                )
                request = AdapterRequest(
                    run_id=state.run_id,
                    respondent_id=case.respondent_id,
                    protocol_version=state.protocol_version,
                    protocol_text=frozen_protocol(version=state.protocol_version),
                    question_bank=self.question_bank,
                    available_questions=available_questions,
                    known_answers=known_answers,
                    candidate_ledger=tuple(candidate.clone() for candidate in state.candidate_ledger.values()),
                    candidate_ranking=tuple(state.candidate_ranking),
                    evidence_ledger=tuple(state.evidence_ledger.values()),
                    open_discriminations=tuple(state.open_discriminations),
                    last_answer=last_answer,
                    finalization=not available_ids,
                )
                response = self._call_adapter(
                    adapter,
                    request,
                    validator=lambda candidate_response: self._validate_response(
                        candidate_response,
                        state=state,
                        case=case,
                        available_ids=available_ids,
                        finalization=not available_ids,
                    ),
                )

                changed_candidate_types = self._apply_response(
                    response,
                    state=state,
                    turn_index=turn_index,
                )
                state.open_discriminations = list(response.open_discriminations)
                state.agent_would_stop = response.agent_would_stop
                state.agent_stop_rationale = response.stop_rationale
                if response.agent_would_stop and state.first_would_stop_question_count is None:
                    state.first_would_stop_question_count = processed_count

                selected_question_id = response.selected_question_id
                state.candidate_ranking = list(response.candidate_ranking)
                if selected_question_id is not None:
                    selected_answer = case.answer_for(selected_question_id)
                    state.answered_question_ids.append(selected_question_id)
                    state.answered_answer_ids.append(selected_answer.answer_id)
                    available_ids.remove(selected_question_id)
                    last_answer = selected_answer
                else:
                    state.stop_reason = "all_24_completed"

                current_top4 = tuple(candidate.candidate_type for candidate in state.top(4))
                if current_top4 == previous_top4:
                    state.stability_counter += 1
                else:
                    state.stability_counter = 1
                previous_top4 = current_top4

                turns.append(
                    TurnRecord(
                        turn_index=turn_index,
                        selected_question_id=selected_question_id,
                        analyzed_answer_id=analyzed_answer_id,
                        answered_question_count=processed_count,
                        evidence_ids=tuple(item.evidence_id for item in response.evidence),
                        changed_candidate_types=tuple(changed_candidate_types),
                        top_candidates=current_top4,
                        candidate_statuses={
                            candidate_type: candidate.status
                            for candidate_type, candidate in state.candidate_ledger.items()
                        },
                        agent_would_stop=response.agent_would_stop,
                        stop_rationale=response.stop_rationale,
                        discrimination_intent=response.discrimination_intent,
                        candidate_ranking=response.candidate_ranking,
                    )
                )

                if selected_question_id is None:
                    break

            if state.stop_reason != "all_24_completed":
                raise AgentRunError("incomplete_run", "the frozen question bank was not fully replayed")
            report = self._build_report(state)
            return RunResult(run_id=state.run_id, status="completed", state=state, report=report, turns=turns)
        except AgentRunError as exc:
            state.stop_reason = "data_error"
            return RunResult(
                run_id=state.run_id,
                status="failed",
                state=state,
                report=None,
                turns=turns,
                failure_code=exc.code,
                failure_message=exc.public_message,
            )
        except (SchemaError, ValidationError, AdapterError, TypeError, KeyError, AttributeError) as exc:
            state.stop_reason = "data_error"
            return RunResult(
                run_id=state.run_id,
                status="failed",
                state=state,
                report=None,
                turns=turns,
                failure_code="adapter_or_data_error",
                failure_message=type(exc).__name__,
            )

    def _validate_case(self, case: AgentCase) -> None:
        if case.questionnaire_version != self.question_bank.version:
            raise AgentRunError(
                "questionnaire_version_mismatch",
                "case questionnaire version does not match the frozen question bank",
            )
        answer_ids = {answer.question_id for answer in case.answers}
        expected = set(QUESTION_IDS)
        if self.strict_complete_case and answer_ids != expected:
            missing = len(expected - answer_ids)
            extra = len(answer_ids - expected)
            raise AgentRunError(
                "incomplete_core_24q",
                f"core_24q case must contain all frozen questions (missing={missing}, extra={extra})",
            )

    def _call_adapter(
        self,
        adapter: AgentAdapter,
        request: AdapterRequest,
        *,
        validator: Any | None = None,
    ) -> AgentResponse:
        last_error: Exception | None = None
        last_semantic_error: AgentRunError | None = None
        for _attempt in range(self.max_retries + 1):
            try:
                raw = adapter.step(request)
                if isinstance(raw, AgentResponse):
                    response = raw
                elif isinstance(raw, Mapping):
                    response = AgentResponse.from_dict(raw)
                else:
                    raise SchemaError("adapter response must be an AgentResponse or object")
                if validator is not None:
                    validator(response)
                return response
            except (AgentRunError, SchemaError, ValidationError, AdapterError, TypeError, KeyError, AttributeError) as exc:
                last_error = exc
                if isinstance(exc, AgentRunError):
                    last_semantic_error = exc
        if last_error is None:
            raise AgentRunError("adapter_error", "adapter did not return a response")
        if last_semantic_error is not None:
            raise last_semantic_error
        if isinstance(last_error, AdapterError):
            raise AgentRunError(last_error.code, last_error.public_message)
        raise AgentRunError("invalid_adapter_response", type(last_error).__name__)

    def _validate_response(
        self,
        response: AgentResponse,
        *,
        state: RunState,
        case: AgentCase,
        available_ids: Sequence[str],
        finalization: bool,
    ) -> None:
        available = set(available_ids)
        if finalization:
            if response.selected_question_id is not None:
                raise AgentRunError("unexpected_question", "finalization response selected another question")
        else:
            if response.selected_question_id is None:
                raise AgentRunError("missing_question", "adapter must select an unused frozen question")
            if response.selected_question_id not in available:
                raise AgentRunError("invalid_question", "adapter selected a missing or already used question")
            if response.discrimination_intent is None:
                raise AgentRunError("missing_intent", "question selection requires a discrimination intent")

        known_answer_ids = set(state.answered_answer_ids)
        if response.selected_question_id is not None:
            # The selected answer is not exposed to the adapter until the next
            # call, so an evidence item cannot cite it in this response.
            selected_answer_id = case.answer_for(response.selected_question_id).answer_id
            if selected_answer_id in known_answer_ids:
                raise AgentRunError("duplicate_answer", "selected question has already been answered")
        response_answer_ids = {item.answer_id for item in response.evidence}
        unknown_answers = response_answer_ids - known_answer_ids
        if unknown_answers:
            raise AgentRunError("unverifiable_evidence", "evidence cites an answer not yet visible to the agent")

        evidence_ids = set(state.evidence_ledger)
        response_evidence_ids = {item.evidence_id for item in response.evidence}
        if evidence_ids & response_evidence_ids:
            raise AgentRunError("duplicate_evidence", "evidence IDs must be immutable and unique per run")
        valid_evidence_ids = evidence_ids | response_evidence_ids
        for update in response.candidate_updates:
            refs = set(update.support_evidence_ids) | set(update.counter_evidence_ids)
            if not refs <= valid_evidence_ids:
                raise AgentRunError("unknown_evidence", "candidate update cites unknown evidence")
            self._validate_candidate_transition(state, update)

    def _validate_candidate_transition(self, state: RunState, update: CandidateUpdate) -> None:
        previous = state.candidate_ledger[update.candidate_type]
        next_status = update.status or previous.status
        next_tier = update.tier or previous.tier
        state_change = next_status != previous.status or next_tier != previous.tier
        refs_change = bool(update.support_evidence_ids or update.counter_evidence_ids or update.unresolved_questions)
        evidence_refs = set(update.support_evidence_ids) | set(update.counter_evidence_ids)
        if state_change and not evidence_refs:
            raise AgentRunError(
                "ungrounded_update",
                "candidate status or tier changes require answer-grounded evidence",
            )
        if (state_change or refs_change) and not update.reason:
            # Evidence itself may explain a reference-only update, but a
            # status/tier transition always needs an explicit human-readable
            # reason.
            if state_change:
                raise AgentRunError("unjustified_update", "candidate status changes require a reason")
        if previous.status == "soft_excluded" and next_status not in {"soft_excluded", "reintroduced"}:
            raise AgentRunError("invalid_recovery", "a soft-excluded candidate must be explicitly reintroduced")
        if previous.status not in {"soft_excluded", "reintroduced"} and next_status == "reintroduced":
            raise AgentRunError("invalid_recovery", "reintroduced is only valid after soft exclusion")

    def _apply_response(self, response: AgentResponse, *, state: RunState, turn_index: int) -> list[str]:
        for evidence in response.evidence:
            state.evidence_ledger[evidence.evidence_id] = evidence

        changed: list[str] = []
        for update in response.candidate_updates:
            candidate = state.candidate_ledger[update.candidate_type]
            before = candidate.clone()
            next_status = update.status or candidate.status
            next_tier = update.tier or candidate.tier
            for evidence_id in update.support_evidence_ids:
                if evidence_id not in candidate.support_evidence_ids:
                    candidate.support_evidence_ids.append(evidence_id)
            for evidence_id in update.counter_evidence_ids:
                if evidence_id not in candidate.counter_evidence_ids:
                    candidate.counter_evidence_ids.append(evidence_id)
            candidate.status = next_status
            candidate.tier = next_tier
            if update.unresolved_questions:
                candidate.unresolved_questions = list(dict.fromkeys(update.unresolved_questions))
            if update.reason is not None:
                candidate.exclusion_reason = update.reason
            candidate.last_updated_turn = turn_index
            if candidate.to_dict(include_reasoning=True) != before.to_dict(include_reasoning=True):
                changed.append(candidate.candidate_type)
                state.revision_history.append(
                    {
                        "turn_index": turn_index,
                        "candidate_type": candidate.candidate_type,
                        "before_status": before.status,
                        "after_status": candidate.status,
                        "before_tier": before.tier,
                        "after_tier": candidate.tier,
                        "evidence_ids": sorted(
                            set(update.support_evidence_ids) | set(update.counter_evidence_ids)
                        ),
                        "reason": update.reason,
                    }
                )
        return changed

    @staticmethod
    def _build_report(state: RunState) -> FinalReport:
        ranked = state.ranked_candidates()
        return FinalReport(
            candidate_ranking=tuple(state.candidate_ranking),
            top_candidates=ranked[:4],
            excluded_candidates=tuple(candidate for candidate in ranked if candidate.status == "soft_excluded"),
            key_uncertainties=tuple(state.open_discriminations),
            recommended_followups=tuple(state.open_discriminations),
            stop_reason=state.stop_reason or "all_24_completed",
        )


__all__ = ["Adaptive24QController", "AgentRunError"]
