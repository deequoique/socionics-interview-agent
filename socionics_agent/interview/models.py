"""Runtime models for the fact-gated interview.

The existing questionnaire runtime has a different checkpoint contract and is
kept separate.  These models make the new interview's data flow explicit:
user turns feed fact candidates, only verified facts feed inference, and the
renderer receives a structured question intent rather than inference details.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Any

from ..constants import SOCIONICS_TYPES
from ..facts import AuxiliarySignals, ConfirmedFact, ConfirmedFacts, FactCandidate, QuestionIntent
from ..inference import InferenceState
from ..theory_vocab import ELEMENTS, LIFE_DOMAINS
from .bayes import SHADOW_POSTERIOR_HISTORY_LIMIT
from .judge import Judgement
from .observations import ElementObservation, ElementProfile, SubstitutionHint, build_profile
from .progress import ConversationProgress, EVENT_FIELDS, SourceSpan
from .sufficiency import gate as sufficiency_gate


INTERVIEW_SCHEMA_VERSION = "fact-gated-interview.v1"
INTERVIEW_STATUSES = (
    "awaiting_narrative",
    "awaiting_confirmation",
    "awaiting_next_narrative",
    "awaiting_final_review",
    "paused_for_support",
    "completed",
)
INTERVIEW_INFERENCE_STATUSES = ("not_started", "pending", "ready", "failed")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def _text(value: Any, field_name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    result = value.strip()
    if not allow_empty and not result:
        raise ValueError(f"{field_name} must not be empty")
    return result


def _identifier(value: Any, field_name: str) -> str:
    result = _text(value, field_name)
    if not _ID_RE.fullmatch(result):
        raise ValueError(f"invalid {field_name}")
    return result


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


@dataclass(frozen=True, slots=True)
class ConversationTurn:
    """One conversation turn held in memory and in the private narrative file."""

    turn_id: str
    speaker: str
    text: str
    sequence: int
    conversation_id: str
    created_at: str = field(default_factory=_now)
    turn_kind: str = "narrative"
    source_span: SourceSpan | None = None

    def __post_init__(self) -> None:
        _identifier(self.turn_id, "turn_id")
        if self.speaker not in {"user", "assistant", "system"}:
            raise ValueError("turn speaker must be user, assistant, or system")
        if self.turn_kind not in {"narrative", "verification", "conversation_control", "assistant_response", "system",
                                  "guardrail_blocked"}:
            raise ValueError("turn.turn_kind is invalid")
        _text(self.text, "turn.text")
        _identifier(self.conversation_id, "conversation_id")
        if not isinstance(self.sequence, int) or isinstance(self.sequence, bool) or self.sequence < 1:
            raise ValueError("turn.sequence must be a positive integer")
        _text(self.created_at, "turn.created_at")
        if self.source_span is not None and (
            not isinstance(self.source_span, SourceSpan) or not self.is_source_turn
        ):
            raise ValueError("only user narrative excerpts can carry source spans")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ConversationTurn":
        if not isinstance(value, Mapping):
            raise ValueError("conversation turn must be an object")
        speaker = value.get("speaker")
        default_kind = {
            "user": "verification"
            if str(value.get("text", "")).startswith("[fact_verification]")
            or value.get("text") == "[structured fact verification]"
            else "narrative",
            "assistant": "assistant_response",
            "system": "system",
        }.get(speaker, "narrative")
        return cls(
            turn_id=value.get("turn_id"),
            speaker=speaker,
            # Direct checkpoint decoding has no narrative file to hydrate;
            # the private store replaces this placeholder before use.
            text=value.get("text", "[private turn body unavailable]"),
            sequence=value.get("sequence"),
            conversation_id=value.get("conversation_id"),
            created_at=value.get("created_at", _now()),
            turn_kind=value.get("turn_kind", value.get("kind", default_kind)),
            source_span=SourceSpan(**value["source_span"]) if value.get("source_span") is not None else None,
        )

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        result = {
            "turn_id": self.turn_id,
            "speaker": self.speaker,
            "sequence": self.sequence,
            "conversation_id": self.conversation_id,
            "created_at": self.created_at,
            "turn_kind": self.turn_kind,
        }
        if include_text:
            result["text"] = self.text
        if self.source_span is not None:
            result["source_span"] = {
                "parent_turn_id": self.source_span.parent_turn_id,
                "start": self.source_span.start,
                "end": self.source_span.end,
            }
        return result

    @property
    def is_source_turn(self) -> bool:
        """Whether this is a real user narrative eligible for fact provenance."""

        return self.speaker == "user" and self.turn_kind == "narrative"


@dataclass(frozen=True, slots=True)
class Dialogue:
    """Complete dialogue passed to an extractor.

    Extractors must use ``user_turn_ids`` for provenance.  Assistant text is
    available as context but can never become a fact source turn.
    """

    conversation_id: str
    turns: tuple[ConversationTurn, ...] = ()
    requested_field: str | None = None
    active_scope_id: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.conversation_id, "dialogue.conversation_id")
        if self.requested_field is not None and self.requested_field not in EVENT_FIELDS:
            raise ValueError("invalid requested field")
        if self.active_scope_id is not None:
            _identifier(self.active_scope_id, "dialogue.active_scope_id")
        if any(not isinstance(turn, ConversationTurn) for turn in self.turns):
            raise ValueError("dialogue.turns must contain ConversationTurn values")
        ids = [turn.turn_id for turn in self.turns]
        if len(ids) != len(set(ids)):
            raise ValueError("dialogue turn IDs must be unique")
        if any(turn.conversation_id != self.conversation_id for turn in self.turns):
            raise ValueError("dialogue turn conversation IDs must match")

    @property
    def user_turns(self) -> tuple[ConversationTurn, ...]:
        return tuple(turn for turn in self.turns if turn.speaker == "user")

    @property
    def user_turn_ids(self) -> tuple[str, ...]:
        """Compatibility name for source-eligible user narrative IDs."""

        return self.source_user_turn_ids

    @property
    def source_user_turns(self) -> tuple[ConversationTurn, ...]:
        return tuple(turn for turn in self.turns if turn.is_source_turn)

    @property
    def source_user_turn_ids(self) -> tuple[str, ...]:
        return tuple(turn.turn_id for turn in self.source_user_turns)

    @property
    def all_user_turn_ids(self) -> tuple[str, ...]:
        return tuple(turn.turn_id for turn in self.user_turns)

    def append(self, turn: ConversationTurn) -> "Dialogue":
        if turn.conversation_id != self.conversation_id:
            raise ValueError("turn belongs to another conversation")
        return replace(self, turns=self.turns + (turn,))

    def to_provider_payload(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "turns": [turn.to_dict(include_text=True) for turn in self.turns],
            "user_turn_ids": list(self.user_turn_ids),
            "requested_field": self.requested_field,
            "active_scope_id": self.active_scope_id,
        }


@dataclass(frozen=True, slots=True)
class ConversationContext:
    """Relationship-layer state that can influence expression only."""

    style: str = "warm"
    emotion_intensity: float | None = None
    pressure_level: str = "normal"
    preference: str | None = None
    crisis: bool = False
    opening_notice: str | None = None

    def __post_init__(self) -> None:
        if self.style not in {"warm", "concise"}:
            raise ValueError("conversation_context.style must be warm or concise")
        if self.preference is not None:
            _text(self.preference, "conversation_context.preference")
        if self.pressure_level not in {"normal", "elevated", "crisis"}:
            raise ValueError("conversation_context.pressure_level is invalid")
        if self.emotion_intensity is not None and (
            not isinstance(self.emotion_intensity, (int, float))
            or isinstance(self.emotion_intensity, bool)
            or not 0 <= self.emotion_intensity <= 1
        ):
            raise ValueError("conversation_context.emotion_intensity must be between 0 and 1")
        if self.pressure_level == "crisis" and not self.crisis:
            object.__setattr__(self, "crisis", True)
        if self.opening_notice is not None:
            _text(self.opening_notice, "conversation_context.opening_notice")

    @classmethod
    def from_value(cls, value: Any) -> "ConversationContext":
        if value is None:
            return cls()
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise ValueError("conversation context must be an object")
        return cls(
            style=value.get("style", "warm"),
            emotion_intensity=value.get("emotion_intensity", value.get("emotional_intensity")),
            pressure_level=value.get("pressure_level", "normal"),
            preference=value.get("preference"),
            crisis=bool(value.get("crisis", False)),
            opening_notice=value.get("opening_notice"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "style": self.style,
            "emotion_intensity": self.emotion_intensity,
            "pressure_level": self.pressure_level,
            "preference": self.preference,
            "crisis": self.crisis,
            "opening_notice": self.opening_notice,
        }


@dataclass(frozen=True, slots=True)
class InterviewAuditEvent:
    """Safe audit metadata; it intentionally contains no narrative text."""

    event_id: str
    event_type: str
    sequence: int
    turn_id: str | None = None
    candidate_ids: tuple[str, ...] = ()
    operation_id: str | None = None
    resulting_fact_ids: tuple[str, ...] = ()
    inference_snapshot_id: str | None = None
    status: str | None = None
    error_code: str | None = None
    created_at: str = field(default_factory=_now)
    detail: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.event_id, "audit.event_id")
        _text(self.event_type, "audit.event_type")
        if not isinstance(self.sequence, int) or isinstance(self.sequence, bool) or self.sequence < 1:
            raise ValueError("audit.sequence must be a positive integer")
        for field_name in ("turn_id", "operation_id", "inference_snapshot_id", "status", "error_code"):
            value = getattr(self, field_name)
            if value is not None:
                _identifier(value, f"audit.{field_name}") if field_name not in {"status", "error_code"} else _text(value, f"audit.{field_name}")
        for name, values in (("candidate_ids", self.candidate_ids), ("resulting_fact_ids", self.resulting_fact_ids)):
            if any(not isinstance(value, str) or not _ID_RE.fullmatch(value) for value in values):
                raise ValueError(f"audit.{name} contains an invalid identifier")
        _text(self.created_at, "audit.created_at")
        if self.detail is not None:
            if not isinstance(self.detail, str) or not self.detail.strip():
                raise ValueError("audit.detail must be a non-empty string when set")
            if len(self.detail) > 120:
                raise ValueError("audit.detail must be at most 120 characters")

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "event_type": self.event_type,
            "sequence": self.sequence,
            "turn_id": self.turn_id,
            "candidate_ids": list(self.candidate_ids),
            "operation_id": self.operation_id,
            "resulting_fact_ids": list(self.resulting_fact_ids),
            "inference_snapshot_id": self.inference_snapshot_id,
            "status": self.status,
            "error_code": self.error_code,
            "created_at": self.created_at,
            "detail": self.detail,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "InterviewAuditEvent":
        return cls(
            event_id=value.get("event_id"),
            event_type=value.get("event_type"),
            sequence=value.get("sequence"),
            turn_id=value.get("turn_id"),
            candidate_ids=tuple(value.get("candidate_ids", ())),
            operation_id=value.get("operation_id"),
            resulting_fact_ids=tuple(value.get("resulting_fact_ids", ())),
            inference_snapshot_id=value.get("inference_snapshot_id"),
            status=value.get("status"),
            error_code=value.get("error_code"),
            created_at=value.get("created_at", _now()),
            detail=value.get("detail"),
        )


@dataclass(frozen=True, slots=True)
class InterviewState:
    """Durable fact-gated runtime state.

    ``to_checkpoint_dict`` omits turn bodies.  The private store writes those
    bodies to a separate 0600 narrative file and verifies its digest on load.
    """

    run_id: str
    conversation_id: str
    status: str = "awaiting_narrative"
    sequence: int = 0
    turns: tuple[ConversationTurn, ...] = ()
    candidates: tuple[FactCandidate, ...] = ()
    pending_candidate_ids: tuple[str, ...] = ()
    auxiliary_signals: AuxiliarySignals | None = None
    confirmed_facts: ConfirmedFacts = field(default_factory=ConfirmedFacts)
    inference_state: InferenceState | None = None
    question_intent: QuestionIntent | None = None
    conversation_context: ConversationContext = field(default_factory=ConversationContext)
    audit_events: tuple[InterviewAuditEvent, ...] = ()
    narrative_refs: Mapping[str, str] = field(default_factory=dict)
    adapter_identity: Mapping[str, str] = field(default_factory=dict)
    last_response_kind: str | None = None
    last_error_code: str | None = None
    inference_status: str = "not_started"
    inference_error_code: str | None = None
    deferred_narrative_turn_id: str | None = None
    progress: ConversationProgress = field(default_factory=ConversationProgress)
    element_observations: tuple[ElementObservation, ...] = ()
    event_life_domains: Mapping[str, str] = field(default_factory=dict)
    judgements: tuple[Judgement, ...] = ()
    pending_judge_trigger: str | None = None
    last_judge_attempt_digest: str | None = None
    pending_observation_ids: tuple[str, ...] = ()
    asked_probe_elements: Mapping[str, int] = field(default_factory=dict)
    asked_contrast_keys: tuple[str, ...] = ()
    shadow_posterior: Mapping[str, Any] | None = None
    shadow_posterior_history: tuple[Mapping[str, Any], ...] = ()
    substitution_hints: tuple[SubstitutionHint, ...] = ()
    reference_type: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.run_id, "interview_state.run_id")
        if not isinstance(self.progress, ConversationProgress):
            raise ValueError("invalid conversation progress")
        _identifier(self.conversation_id, "interview_state.conversation_id")
        if self.status not in INTERVIEW_STATUSES:
            raise ValueError("interview_state.status is invalid")
        if self.inference_status not in INTERVIEW_INFERENCE_STATUSES:
            raise ValueError("interview_state.inference_status is invalid")
        if self.inference_error_code is not None:
            _text(self.inference_error_code, "interview_state.inference_error_code")
        if not isinstance(self.sequence, int) or isinstance(self.sequence, bool) or self.sequence < 0:
            raise ValueError("interview_state.sequence must be non-negative")
        if any(not isinstance(item, FactCandidate) for item in self.candidates):
            raise ValueError("interview_state.candidates must contain FactCandidate values")
        if self.auxiliary_signals is not None and not isinstance(self.auxiliary_signals, AuxiliarySignals):
            raise ValueError("interview_state.auxiliary_signals must be AuxiliarySignals or null")
        candidate_ids = {item.candidate_id for item in self.candidates}
        pending = tuple(self.pending_candidate_ids)
        if len(pending) != len(set(pending)) or any(item not in candidate_ids for item in pending):
            raise ValueError("interview_state.pending_candidate_ids is invalid")
        if any(not isinstance(item, InterviewAuditEvent) for item in self.audit_events):
            raise ValueError("interview_state.audit_events must contain InterviewAuditEvent values")
        if not isinstance(self.confirmed_facts, ConfirmedFacts):
            raise ValueError("interview_state.confirmed_facts must be ConfirmedFacts")
        if self.inference_state is not None and not isinstance(self.inference_state, InferenceState):
            raise ValueError("interview_state.inference_state must be InferenceState or null")
        if self.question_intent is not None and not isinstance(self.question_intent, QuestionIntent):
            raise ValueError("interview_state.question_intent must be QuestionIntent or null")
        if not isinstance(self.conversation_context, ConversationContext):
            raise ValueError("interview_state.conversation_context must be ConversationContext")
        turn_ids = [turn.turn_id for turn in self.turns]
        if len(turn_ids) != len(set(turn_ids)):
            raise ValueError("interview_state turn IDs must be unique")
        if any(turn.conversation_id != self.conversation_id for turn in self.turns):
            raise ValueError("interview_state turn belongs to another conversation")
        source_turn_ids = {turn.turn_id for turn in self.turns if turn.is_source_turn}
        if set(self.narrative_refs) - source_turn_ids:
            raise ValueError("interview_state.narrative_refs contains an unknown turn")
        if self.deferred_narrative_turn_id is not None and self.deferred_narrative_turn_id not in source_turn_ids:
            raise ValueError("interview_state.deferred_narrative_turn_id is not a source turn")
        if not isinstance(self.adapter_identity, Mapping):
            raise ValueError("interview_state.adapter_identity must be an object")
        if any(not isinstance(item, ElementObservation) for item in self.element_observations):
            raise ValueError("interview_state.element_observations must contain ElementObservation values")
        observation_ids = [item.observation_id for item in self.element_observations]
        if len(observation_ids) != len(set(observation_ids)):
            raise ValueError("interview_state.element_observations IDs must be unique")
        if not isinstance(self.event_life_domains, Mapping) or any(
            value not in LIFE_DOMAINS for value in self.event_life_domains.values()
        ):
            raise ValueError("interview_state.event_life_domains must map to a known life domain")
        if any(not isinstance(item, Judgement) for item in self.judgements):
            raise ValueError("interview_state.judgements must contain Judgement values")
        judgement_ids = [item.judgement_id for item in self.judgements]
        if len(judgement_ids) != len(set(judgement_ids)):
            raise ValueError("interview_state.judgements IDs must be unique")
        if self.pending_judge_trigger is not None:
            _text(self.pending_judge_trigger, "interview_state.pending_judge_trigger")
        if self.last_judge_attempt_digest is not None:
            _text(self.last_judge_attempt_digest, "interview_state.last_judge_attempt_digest")
        if (
            not isinstance(self.pending_observation_ids, tuple)
            or any(not isinstance(item, str) or not item for item in self.pending_observation_ids)
            or len(set(self.pending_observation_ids)) != len(self.pending_observation_ids)
        ):
            raise ValueError("interview_state.pending_observation_ids is invalid")
        if not isinstance(self.asked_probe_elements, Mapping) or any(
            element not in ELEMENTS
            or type(count) is not int
            or isinstance(count, bool)
            or count < 0
            for element, count in self.asked_probe_elements.items()
        ):
            raise ValueError("interview_state.asked_probe_elements is invalid")
        if (
            not isinstance(self.asked_contrast_keys, tuple)
            or any(not isinstance(item, str) or not item for item in self.asked_contrast_keys)
            or len(set(self.asked_contrast_keys)) != len(self.asked_contrast_keys)
        ):
            raise ValueError("interview_state.asked_contrast_keys is invalid")
        if self.shadow_posterior is not None and not isinstance(self.shadow_posterior, Mapping):
            raise ValueError("interview_state.shadow_posterior must be an object or null")
        if (
            not isinstance(self.shadow_posterior_history, tuple)
            or any(not isinstance(item, Mapping) for item in self.shadow_posterior_history)
            or len(self.shadow_posterior_history) > SHADOW_POSTERIOR_HISTORY_LIMIT
        ):
            raise ValueError("interview_state.shadow_posterior_history is invalid")
        if any(not isinstance(item, SubstitutionHint) for item in self.substitution_hints):
            raise ValueError("interview_state.substitution_hints must contain SubstitutionHint values")
        hint_ids = [item.hint_id for item in self.substitution_hints]
        if len(hint_ids) != len(set(hint_ids)):
            raise ValueError("interview_state.substitution_hints IDs must be unique")
        if self.reference_type is not None and self.reference_type not in SOCIONICS_TYPES:
            raise ValueError("interview_state.reference_type must be a known socionics type or null")

    @property
    def pending_candidates(self) -> tuple[FactCandidate, ...]:
        pending = set(self.pending_candidate_ids)
        return tuple(item for item in self.candidates if item.candidate_id in pending)

    def with_turn(self, turn: ConversationTurn) -> "InterviewState":
        if turn.conversation_id != self.conversation_id:
            raise ValueError("turn belongs to another conversation")
        if any(existing.turn_id == turn.turn_id for existing in self.turns):
            raise ValueError("turn ID is already used in this interview")
        refs = dict(self.narrative_refs)
        if turn.is_source_turn:
            refs[turn.turn_id] = hashlib.sha256(turn.text.encode("utf-8")).hexdigest()
        return replace(self, sequence=max(self.sequence, turn.sequence), turns=self.turns + (turn,), narrative_refs=refs)

    def with_response_turn(self, text: str, *, kind: str) -> "InterviewState":
        turn = ConversationTurn(
            turn_id=_stable_id("assistant", self.run_id, self.sequence + 1, kind),
            speaker="assistant",
            text=text,
            sequence=self.sequence + 1,
            conversation_id=self.conversation_id,
            turn_kind="assistant_response",
        )
        return replace(self.with_turn(turn), last_response_kind=kind, last_error_code=None)

    def to_checkpoint_dict(self) -> dict[str, Any]:
        return {
            "schema_version": INTERVIEW_SCHEMA_VERSION,
            "run_id": self.run_id,
            "conversation_id": self.conversation_id,
            "status": self.status,
            "sequence": self.sequence,
            "turns": [turn.to_dict(include_text=False) for turn in self.turns],
            "candidates": [item.to_dict(include_raw_narrative=False) for item in self.candidates],
            "pending_candidate_ids": list(self.pending_candidate_ids),
            "auxiliary_signals": None if self.auxiliary_signals is None else self.auxiliary_signals.to_dict(),
            "confirmed_facts": self.confirmed_facts.to_dict(include_raw_narrative=False),
            "inference_state": None if self.inference_state is None else self.inference_state.to_dict(),
            "question_intent": None if self.question_intent is None else self.question_intent.to_dict(),
            "conversation_context": self.conversation_context.to_dict(),
            "audit_events": [item.to_dict() for item in self.audit_events],
            "narrative_refs": dict(self.narrative_refs),
            "adapter_identity": dict(self.adapter_identity),
            "last_response_kind": self.last_response_kind,
            "last_error_code": self.last_error_code,
            "inference_status": self.inference_status,
            "inference_error_code": self.inference_error_code,
            "deferred_narrative_turn_id": self.deferred_narrative_turn_id,
            "conversation_progress": self.progress.to_dict(),
            "element_observations": [item.to_dict() for item in self.element_observations],
            "event_life_domains": dict(self.event_life_domains),
            "judgements": [item.to_dict() for item in self.judgements],
            "pending_judge_trigger": self.pending_judge_trigger,
            "last_judge_attempt_digest": self.last_judge_attempt_digest,
            "pending_observation_ids": list(self.pending_observation_ids),
            "asked_probe_elements": dict(self.asked_probe_elements),
            "asked_contrast_keys": list(self.asked_contrast_keys),
            "shadow_posterior": dict(self.shadow_posterior) if self.shadow_posterior is not None else None,
            "shadow_posterior_history": [dict(item) for item in self.shadow_posterior_history],
            "substitution_hints": [item.to_dict() for item in self.substitution_hints],
            "reference_type": self.reference_type,
        }

    def to_safe_dict(self) -> dict[str, Any]:
        """Return a summary suitable for CLI JSON, logs, and debug output."""

        inference = self.inference_state
        _profile = build_profile(self.element_observations, self.confirmed_facts, self.event_life_domains)
        return {
            "schema_version": INTERVIEW_SCHEMA_VERSION,
            "architecture": "fact_gated_three_layer",
            "run_id": self.run_id,
            "conversation_id": self.conversation_id,
            "status": self.status,
            "sequence": self.sequence,
            "candidate_count": len(self.candidates),
            "pending_candidate_ids": list(self.pending_candidate_ids),
            "candidates": [
                {
                    "candidate_id": item.candidate_id,
                    "candidate_kind": item.candidate_kind,
                    "verification_status": item.fact.verification_status,
                    "source_turns": list(item.fact.source_turns),
                    "missing_fields": list(item.missing_fields),
                }
                for item in self.candidates
            ],
            "confirmed_fact_ids": [item.confirmation_id for item in self.confirmed_facts.active_facts()],
            "confirmed_fact_ledger_version": self.confirmed_facts.ledger_version,
            "inference_status": self.inference_status,
            "inference_error_code": self.inference_error_code,
            "deferred_narrative_turn_id": self.deferred_narrative_turn_id,
            "auxiliary_signals": None if self.auxiliary_signals is None else self.auxiliary_signals.to_dict(),
            "inference": (
                None
                if inference is None
                else {
                    "snapshot_id": inference.snapshot_id,
                    "confirmed_fact_ids": list(inference.confirmed_fact_ids),
                    "candidate_ranking": list(inference.candidate_ranking),
                    "coverage": inference.coverage,
                    "stability": inference.stability,
                    "stop_conditions": list(inference.stop_conditions),
                }
            ),
            "question_intent": (
                None
                if self.question_intent is None
                else {
                    "intent_id": self.question_intent.intent_id,
                    "question_mode": self.question_intent.question_mode,
                    "source_inference_snapshot_id": self.question_intent.source_inference_snapshot_id,
                }
            ),
            "conversation_context": self.conversation_context.to_dict(),
            "audit_event_count": len(self.audit_events),
            "acceptance_counts": {
                "explicit": sum(
                    1 for event in self.audit_events if event.event_type in {"fact_confirm", "fact_correct"}
                ),
                "by_default": sum(
                    1 for event in self.audit_events if event.event_type == "fact_accepted_by_default"
                ),
            },
            "element_profile": _element_profile_safe_dict(self, _profile),
            "sufficiency_gate": _sufficiency_gate_safe_dict(self, _profile),
            "reflective_observations": sum(
                1 for item in self.element_observations if item.source_kind == "reflective_probe"
            ),
            "judgement_count": len(self.judgements),
            "pending_observations": len(self.pending_observation_ids),
            "final_report": _final_report_safe_dict(self),
            "shadow_posterior": _shadow_posterior_safe_dict(self),
            "substitution_hints": {"count": len(self.substitution_hints)},
            "reference_type": self.reference_type,
            "last_response_kind": self.last_response_kind,
            "last_error_code": self.last_error_code,
            "adapter_identity": dict(self.adapter_identity),
        }

    @classmethod
    def from_checkpoint_dict(
        cls,
        value: Mapping[str, Any],
        *,
        private_turns: Sequence[ConversationTurn] = (),
    ) -> "InterviewState":
        if not isinstance(value, Mapping):
            raise ValueError("interview checkpoint must be an object")
        if value.get("schema_version") != INTERVIEW_SCHEMA_VERSION:
            raise ValueError("unsupported interview checkpoint schema")
        checkpoint_turns = tuple(
            ConversationTurn.from_dict(item)
            for item in value.get("turns", ())
        )
        turns = tuple(private_turns) if private_turns else checkpoint_turns
        return cls(
            run_id=value.get("run_id"),
            progress=ConversationProgress.from_dict(value.get("conversation_progress", {})),
            conversation_id=value.get("conversation_id"),
            status=value.get("status", "awaiting_narrative"),
            sequence=value.get("sequence", 0),
            turns=turns,
            candidates=tuple(FactCandidate.from_dict(item) for item in value.get("candidates", ())),
            pending_candidate_ids=tuple(value.get("pending_candidate_ids", ())),
            auxiliary_signals=(
                None
                if value.get("auxiliary_signals") is None
                else AuxiliarySignals.from_dict(value["auxiliary_signals"])
            ),
            confirmed_facts=ConfirmedFacts.from_dict(value.get("confirmed_facts", {})),
            inference_state=(
                None
                if value.get("inference_state") is None
                else InferenceState.from_dict(value["inference_state"])
            ),
            question_intent=(
                None
                if value.get("question_intent") is None
                else QuestionIntent.from_dict(value["question_intent"])
            ),
            conversation_context=ConversationContext.from_value(value.get("conversation_context")),
            audit_events=tuple(
                InterviewAuditEvent.from_dict(item) for item in value.get("audit_events", ())
            ),
            narrative_refs=dict(value.get("narrative_refs", {})),
            adapter_identity=dict(value.get("adapter_identity", {})),
            last_response_kind=value.get("last_response_kind"),
            last_error_code=value.get("last_error_code"),
            inference_status=value.get("inference_status", "ready" if value.get("inference_state") else "not_started"),
            inference_error_code=value.get("inference_error_code"),
            deferred_narrative_turn_id=value.get("deferred_narrative_turn_id"),
            element_observations=tuple(
                ElementObservation.from_dict(item) for item in value.get("element_observations", ())
            ),
            event_life_domains=dict(value.get("event_life_domains", {})),
            judgements=tuple(Judgement.from_dict(item) for item in value.get("judgements", ())),
            pending_judge_trigger=value.get("pending_judge_trigger"),
            last_judge_attempt_digest=value.get("last_judge_attempt_digest"),
            pending_observation_ids=tuple(value.get("pending_observation_ids", ())),
            asked_probe_elements=dict(value.get("asked_probe_elements", {})),
            asked_contrast_keys=tuple(value.get("asked_contrast_keys", ())),
            shadow_posterior=(
                dict(value["shadow_posterior"]) if value.get("shadow_posterior") is not None else None
            ),
            shadow_posterior_history=tuple(
                dict(item) for item in value.get("shadow_posterior_history", ())
            ),
            substitution_hints=tuple(
                SubstitutionHint.from_dict(item) for item in value.get("substitution_hints", ())
            ),
            reference_type=value.get("reference_type"),
        )


def _element_profile_safe_dict(state: InterviewState, profile: ElementProfile | None = None) -> dict[str, Any]:
    """Compute-at-summary-time projection; the profile itself is never persisted.

    No ``evidence_span``/``evidence_spans`` key anywhere in this block.
    """

    if profile is None:
        profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
    return {
        "total_events": profile.total_events,
        "distinct_domains": profile.distinct_domains,
        "by_element": {
            element: {
                "attitude_counts": dict(stats.attitude_counts),
                "dimension_counts": dict(stats.dimension_counts),
                "event_count": stats.event_count,
                "probe_count": stats.probe_count,
                "mean_confidence": stats.mean_confidence,
            }
            for element, stats in profile.by_element.items()
        },
        "profile_digest": profile.profile_digest,
    }


def _final_report_safe_dict(state: InterviewState) -> dict[str, Any] | None:
    """Compute-at-summary-time projection of the closing report; ``None`` while open.

    Lazily imports ``convergence``/``probe_bank`` to avoid loading the probe
    bank JSON file for every ``to_safe_dict()`` call on an open interview.
    """

    if state.status != "completed":
        return None
    from ..probe_bank import load_probe_bank
    from .convergence import build_final_report

    try:
        bank = load_probe_bank()
    except Exception:
        return None
    return build_final_report(state, bank=bank).to_dict()


def _shadow_posterior_safe_dict(state: InterviewState) -> dict[str, Any] | None:
    """Compute-at-summary-time projection of the latest shadow snapshot; ``None`` until one exists.

    Shadow-only (design SS3): this never feeds the gate, planner, or
    convergence, and carries no evidence spans or raw text -- only type
    codes, probabilities, and counts.
    """

    if state.shadow_posterior is None:
        return None
    from .. import config

    try:
        mode = config.posterior_mode()
    except Exception:
        mode = None
    snapshot = dict(state.shadow_posterior)
    return {
        "top3": snapshot.get("top3"),
        "entropy": snapshot.get("entropy"),
        "margin": snapshot.get("margin"),
        "n_observations": snapshot.get("n_observations"),
        "mode": mode,
    }


def _sufficiency_gate_safe_dict(state: InterviewState, profile: ElementProfile | None = None) -> dict[str, Any]:
    if profile is None:
        profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
    result = sufficiency_gate(
        profile,
        asked_probe_counts=dict(state.asked_probe_elements),
        asked_contrast_keys=state.asked_contrast_keys,
    )
    return {
        "open": result.open,
        "missing": list(result.missing),
        "next_probe_targets": list(result.next_probe_targets),
    }


def recent_active_facts(
    state: InterviewState, *, limit: int | None = None
) -> tuple[ConfirmedFact, ...]:
    """Active facts ordered newest first.

    Shared by route context (``recent_facts``) and natural correction/denial
    target resolution so both sides agree on what ``target_index`` means.
    """

    facts = tuple(reversed(state.confirmed_facts.active_facts()))
    return facts if limit is None else facts[:limit]


_EXPRESSION_INTENT_KINDS = frozenset({
    "opening",
    "field_question",
    "continue_after_fact",
    "non_event",
    "revision_notice",
    "withdrawal_question",
    "denial_clarification",
    "final_review",
    "closing",
    "fact_confirmation",
    "probe",
})


@dataclass(frozen=True, slots=True)
class ExpressionIntent:
    """What the assistant should convey; the composer decides only *how*."""

    kind: str
    style: str = "warm"
    requested_field: str | None = None
    anchor_quote: str | None = None
    fact: Mapping[str, Any] | None = None
    missing_fact: str | None = None
    facts_for_review: tuple[Mapping[str, Any], ...] = ()
    notice: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in _EXPRESSION_INTENT_KINDS:
            raise ValueError("expression_intent.kind is invalid")
        if self.style not in {"warm", "concise"}:
            raise ValueError("expression_intent.style must be warm or concise")
        if self.requested_field is not None:
            _text(self.requested_field, "expression_intent.requested_field")
        if self.anchor_quote is not None:
            _text(self.anchor_quote, "expression_intent.anchor_quote")
        if self.fact is not None and not isinstance(self.fact, Mapping):
            raise ValueError("expression_intent.fact must be an object or null")
        if self.missing_fact is not None:
            _text(self.missing_fact, "expression_intent.missing_fact")
        if any(not isinstance(item, Mapping) for item in self.facts_for_review):
            raise ValueError("expression_intent.facts_for_review must contain objects")
        if self.notice is not None:
            _text(self.notice, "expression_intent.notice")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "style": self.style,
            "requested_field": self.requested_field,
            "anchor_quote": self.anchor_quote,
            "fact": dict(self.fact) if self.fact is not None else None,
            "missing_fact": self.missing_fact,
            "facts_for_review": [dict(item) for item in self.facts_for_review],
            "notice": self.notice,
        }


@dataclass(frozen=True, slots=True)
class NaturalResponse:
    """Renderer output kept separate from durable fact/inference state."""

    kind: str
    text: str
    style: str
    candidate_ids: tuple[str, ...] = ()
    intent_id: str | None = None
    paused: bool = False

    def __post_init__(self) -> None:
        _text(self.kind, "natural_response.kind")
        _text(self.text, "natural_response.text")
        if self.style not in {"warm", "concise"}:
            raise ValueError("natural_response.style is invalid")
        if any(not isinstance(item, str) or not _ID_RE.fullmatch(item) for item in self.candidate_ids):
            raise ValueError("natural_response.candidate_ids contains an invalid identifier")

    def to_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        value = {
            "kind": self.kind,
            "style": self.style,
            "candidate_ids": list(self.candidate_ids),
            "intent_id": self.intent_id,
            "paused": self.paused,
        }
        if include_text:
            value["text"] = self.text
        return value


@dataclass(frozen=True, slots=True)
class InterviewResult:
    """One coordinator transition and its user-facing response."""

    status: str
    state: InterviewState
    response: NaturalResponse | None = None
    error_code: str | None = None

    def to_dict(self, *, safe: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "architecture": "fact_gated_three_layer",
            "status": self.status,
            "error_code": self.error_code,
            "state": self.state.to_safe_dict() if safe else self.state.to_checkpoint_dict(),
        }
        if self.response is not None:
            value["response"] = self.response.to_dict(include_text=not safe)
        return value


__all__ = [
    "ConversationContext",
    "ConversationTurn",
    "Dialogue",
    "ExpressionIntent",
    "INTERVIEW_SCHEMA_VERSION",
    "INTERVIEW_INFERENCE_STATUSES",
    "INTERVIEW_STATUSES",
    "InterviewAuditEvent",
    "InterviewResult",
    "InterviewState",
    "NaturalResponse",
    "recent_active_facts",
]
