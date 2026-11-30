"""Structured fact extraction and user-verification contracts.

The fact layer is deliberately independent from the existing questionnaire
and candidate-scoring schemas.  It keeps raw narrative and interview signals
available for audit, while exposing only explicitly confirmed fact versions to
the inference layer through :class:`ConfirmedFacts`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import re
from types import MappingProxyType
from typing import Any, Protocol

from .errors import SchemaError, ValidationError
from .theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS, LIFE_DOMAINS


FACT_SCHEMA_VERSION = "facts.v1"
FACT_VERIFICATION_STATUSES = (
    "candidate",
    "user_confirmed",
    "user_denied",
    "user_corrected",
    "conflicted",
)
FACT_VERIFICATION_ACTIONS = ("confirm", "deny", "correct")
FACT_CANDIDATE_KINDS = (
    "event_fact",
    "opinion",
    "emotion",
    "self_evaluation",
    "speculation",
)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_FACT_FIELDS = frozenset(
    {
        "event_id",
        "situation",
        "actual_action",
        "decision_factors",
        "outcome",
        "source_turns",
        "verification_status",
        "alternative_explanations",
        "counterevidence",
        "evidence_grade",
        "conversation_id",
        "raw_narrative",
        "created_at",
        "updated_at",
        "revision",
        "supersedes_event_id",
    }
)
# A correction may merge only event content. Version, verification, and
# provenance metadata are owned by the verifier and cannot be supplied by a
# user as an overwrite field.
_CORRECTABLE_FACT_FIELDS = (
    "situation",
    "actual_action",
    "decision_factors",
    "outcome",
    "alternative_explanations",
    "counterevidence",
)
_CORRECTABLE_FACT_FIELD_SET = frozenset(_CORRECTABLE_FACT_FIELDS)
_CORRECTION_FIELD_ALIASES = {"action": "actual_action"}


def _require_schema_version(value: Mapping[str, Any], object_name: str) -> None:
    if value.get("schema_version") != FACT_SCHEMA_VERSION:
        raise SchemaError(f"unsupported {object_name} schema_version")


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise SchemaError("fact value must be JSON-compatible") from exc


def _freeze_value(value: Any) -> Any:
    """Recursively freeze mappings and sequences retained by frozen models."""

    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_value(child) for key, child in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_value(child) for child in value)
    if isinstance(value, (set, frozenset)):
        return frozenset(_freeze_value(child) for child in value)
    return value


def _text(value: Any, field_name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SchemaError(f"{field_name} must be a string")
    result = value.strip()
    if not allow_empty and not result:
        raise SchemaError(f"{field_name} must not be empty")
    return result


def _identifier(value: Any, field_name: str) -> str:
    result = _text(value, field_name)
    if not _IDENTIFIER_RE.fullmatch(result):
        raise SchemaError(f"invalid {field_name}")
    return result


def _strings(value: Iterable[Any], field_name: str) -> tuple[str, ...]:
    if value is None or isinstance(value, (str, bytes, bytearray)):
        raise SchemaError(f"{field_name} must be a list of strings")
    try:
        result = tuple(_text(item, field_name) for item in value)
    except TypeError as exc:
        raise SchemaError(f"{field_name} must be a list of strings") from exc
    return result


def _optional_text(value: Any, field_name: str) -> str | None:
    if value is None:
        return None
    return _text(value, field_name)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _timestamp(value: Any, field_name: str) -> str:
    return _text(value, field_name)


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = "\0".join(_canonical_json(part) for part in parts).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(payload).hexdigest()[:24]}"


@dataclass(frozen=True, slots=True)
class EventFact:
    """One versioned event fact, including its audit/provenance fields."""

    event_id: str
    situation: str
    actual_action: str
    outcome: str
    decision_factors: tuple[str, ...] = ()
    source_turns: tuple[str, ...] = ()
    verification_status: str = "candidate"
    alternative_explanations: tuple[str, ...] = ()
    counterevidence: tuple[str, ...] = ()
    evidence_grade: str = "ungraded"
    conversation_id: str | None = None
    raw_narrative: str | None = None
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    revision: int = 1
    supersedes_event_id: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.event_id, "event_id")
        _text(self.situation, "event_fact.situation")
        _text(self.actual_action, "event_fact.actual_action")
        _text(self.outcome, "event_fact.outcome")
        object.__setattr__(self, "decision_factors", _strings(self.decision_factors, "decision_factors"))
        object.__setattr__(self, "source_turns", _strings(self.source_turns, "source_turns"))
        if self.verification_status not in FACT_VERIFICATION_STATUSES:
            raise SchemaError("invalid event_fact verification_status")
        object.__setattr__(
            self,
            "alternative_explanations",
            _strings(self.alternative_explanations, "alternative_explanations"),
        )
        object.__setattr__(self, "counterevidence", _strings(self.counterevidence, "counterevidence"))
        _text(self.evidence_grade, "event_fact.evidence_grade")
        if self.conversation_id is not None:
            _identifier(self.conversation_id, "conversation_id")
        if self.raw_narrative is not None:
            _text(self.raw_narrative, "event_fact.raw_narrative")
        _timestamp(self.created_at, "event_fact.created_at")
        _timestamp(self.updated_at, "event_fact.updated_at")
        if not isinstance(self.revision, int) or isinstance(self.revision, bool) or self.revision < 1:
            raise SchemaError("event_fact.revision must be a positive integer")
        if self.supersedes_event_id is not None:
            _identifier(self.supersedes_event_id, "supersedes_event_id")
            if self.supersedes_event_id == self.event_id:
                raise SchemaError("event_fact cannot supersede itself")

    @property
    def version(self) -> int:
        """Compatibility alias for callers that use ``version``."""

        return self.revision

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "EventFact":
        if not isinstance(value, Mapping):
            raise SchemaError("event_fact must be an object")
        return cls(
            event_id=value.get("event_id", value.get("id")),
            situation=value.get("situation"),
            actual_action=value.get("actual_action", value.get("action")),
            outcome=value.get("outcome"),
            decision_factors=value.get("decision_factors", ()),
            source_turns=value.get("source_turns", value.get("source_turn_ids", ())),
            verification_status=value.get("verification_status", "candidate"),
            alternative_explanations=value.get("alternative_explanations", ()),
            counterevidence=value.get("counterevidence", ()),
            evidence_grade=value.get("evidence_grade", "ungraded"),
            conversation_id=value.get("conversation_id"),
            raw_narrative=value.get("raw_narrative", value.get("narrative")),
            created_at=value.get("created_at", _now()),
            updated_at=value.get("updated_at", value.get("created_at", _now())),
            revision=value.get("revision", value.get("version", 1)),
            supersedes_event_id=value.get("supersedes_event_id", value.get("previous_event_id")),
        )

    def to_dict(self, *, include_raw_narrative: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "schema_version": FACT_SCHEMA_VERSION,
            "event_id": self.event_id,
            "situation": self.situation,
            "actual_action": self.actual_action,
            "decision_factors": list(self.decision_factors),
            "outcome": self.outcome,
            "source_turns": list(self.source_turns),
            "verification_status": self.verification_status,
            "alternative_explanations": list(self.alternative_explanations),
            "counterevidence": list(self.counterevidence),
            "evidence_grade": self.evidence_grade,
            "conversation_id": self.conversation_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "revision": self.revision,
            "supersedes_event_id": self.supersedes_event_id,
        }
        if include_raw_narrative and self.raw_narrative is not None:
            value["raw_narrative"] = self.raw_narrative
        return value


@dataclass(frozen=True, slots=True)
class AuxiliarySignals:
    """Interview signals that may guide communication but never inference."""

    emotion_intensity: float | None = None
    language_style: str | None = None
    narrative_completeness: float | None = None
    avoidance: tuple[str, ...] = ()
    contradictions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("emotion_intensity", "narrative_completeness"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not 0 <= value <= 1
            ):
                raise SchemaError(f"auxiliary_signals.{name} must be between 0 and 1")
        if self.language_style is not None:
            _text(self.language_style, "auxiliary_signals.language_style")
        object.__setattr__(self, "avoidance", _strings(self.avoidance, "auxiliary_signals.avoidance"))
        object.__setattr__(
            self,
            "contradictions",
            _strings(self.contradictions, "auxiliary_signals.contradictions"),
        )

    @property
    def emotional_intensity(self) -> float | None:
        """Compatibility alias for the longer field spelling."""

        return self.emotion_intensity

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AuxiliarySignals":
        if not isinstance(value, Mapping):
            raise SchemaError("auxiliary_signals must be an object")
        return cls(
            emotion_intensity=value.get("emotion_intensity", value.get("emotional_intensity")),
            language_style=value.get("language_style"),
            narrative_completeness=value.get("narrative_completeness"),
            avoidance=tuple(value.get("avoidance", ())),
            contradictions=tuple(value.get("contradictions", value.get("contradiction", ()))),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "emotion_intensity": self.emotion_intensity,
            "language_style": self.language_style,
            "narrative_completeness": self.narrative_completeness,
            "avoidance": list(self.avoidance),
            "contradictions": list(self.contradictions),
        }


@dataclass(frozen=True, slots=True)
class RawElementObservation:
    """One extractor-proposed element observation, pre-acceptance.

    Carries no ``observation_id``/``confirmation_id``/``source_kind``: those
    are synthesized only once the owning candidate is accepted into the fact
    ledger (see ``socionics_agent.interview.observations.ElementObservation``).
    """

    element: str
    attitude: str
    dimension_marker: str
    evidence_span: str
    confidence: float

    def __post_init__(self) -> None:
        if self.element not in ELEMENTS:
            raise SchemaError("invalid element_observation.element")
        if self.attitude not in ATTITUDES:
            raise SchemaError("invalid element_observation.attitude")
        if self.dimension_marker not in DIMENSION_MARKERS:
            raise SchemaError("invalid element_observation.dimension_marker")
        _text(self.evidence_span, "element_observation.evidence_span")
        if (
            not isinstance(self.confidence, (int, float))
            or isinstance(self.confidence, bool)
            or not 0 <= self.confidence <= 1
        ):
            raise SchemaError("element_observation.confidence must be between 0 and 1")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "RawElementObservation":
        if not isinstance(value, Mapping):
            raise SchemaError("element_observation must be an object")
        return cls(
            element=value.get("element"),
            attitude=value.get("attitude"),
            dimension_marker=value.get("dimension_marker"),
            evidence_span=value.get("evidence_span"),
            confidence=value.get("confidence"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "element": self.element,
            "attitude": self.attitude,
            "dimension_marker": self.dimension_marker,
            "evidence_span": self.evidence_span,
            "confidence": self.confidence,
        }


@dataclass(frozen=True, slots=True)
class FactCandidate:
    """An extracted event candidate that still requires user verification."""

    candidate_id: str
    fact: EventFact
    field_confidence: Mapping[str, float] = field(default_factory=dict)
    missing_fields: tuple[str, ...] = ()
    conflict_hints: tuple[str, ...] = ()
    confirmation_questions: tuple[str, ...] = ()
    candidate_kind: str = "event_fact"
    extraction_confidence: float | None = None
    raw_narrative: str | None = None
    auxiliary_signals: AuxiliarySignals | None = None
    life_domain: str | None = None
    raw_element_observations: tuple[RawElementObservation, ...] = ()

    def __post_init__(self) -> None:
        _identifier(self.candidate_id, "candidate_id")
        if not isinstance(self.fact, EventFact):
            raise SchemaError("fact_candidate.fact must be an EventFact")
        if self.fact.verification_status != "candidate":
            raise SchemaError("fact_candidate.fact must have candidate verification_status")
        if self.candidate_kind not in FACT_CANDIDATE_KINDS:
            raise SchemaError("invalid fact_candidate candidate_kind")
        if self.candidate_kind != "event_fact" and self.fact is not None:
            # Non-event narratives are retained for review, but cannot be
            # silently promoted by the verifier.
            pass
        if not isinstance(self.field_confidence, Mapping):
            raise SchemaError("fact_candidate.field_confidence must be an object")
        normalized_confidence: dict[str, float] = {}
        for name, value in self.field_confidence.items():
            if str(name) not in _FACT_FIELDS:
                raise SchemaError(f"unknown fact confidence field: {name}")
            if (
                not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not 0 <= value <= 1
            ):
                raise SchemaError("fact field confidence must be between 0 and 1")
            normalized_confidence[str(name)] = float(value)
        object.__setattr__(self, "field_confidence", MappingProxyType(normalized_confidence))
        object.__setattr__(self, "missing_fields", _strings(self.missing_fields, "missing_fields"))
        if any(name not in _FACT_FIELDS for name in self.missing_fields):
            raise SchemaError("fact_candidate.missing_fields contains an unknown field")
        object.__setattr__(self, "conflict_hints", _strings(self.conflict_hints, "conflict_hints"))
        object.__setattr__(
            self,
            "confirmation_questions",
            _strings(self.confirmation_questions, "confirmation_questions"),
        )
        if self.extraction_confidence is not None and (
            not isinstance(self.extraction_confidence, (int, float))
            or isinstance(self.extraction_confidence, bool)
            or not 0 <= self.extraction_confidence <= 1
        ):
            raise SchemaError("fact_candidate.extraction_confidence must be between 0 and 1")
        if self.raw_narrative is not None:
            _text(self.raw_narrative, "fact_candidate.raw_narrative")
        if self.auxiliary_signals is not None and not isinstance(self.auxiliary_signals, AuxiliarySignals):
            raise SchemaError("fact_candidate.auxiliary_signals must be AuxiliarySignals or null")
        if self.life_domain is not None and self.life_domain not in LIFE_DOMAINS:
            raise SchemaError("invalid fact_candidate.life_domain")
        observations = tuple(self.raw_element_observations)
        if any(not isinstance(item, RawElementObservation) for item in observations):
            raise SchemaError("fact_candidate.raw_element_observations must contain RawElementObservation values")
        object.__setattr__(self, "raw_element_observations", observations)
        if observations and self.candidate_kind != "event_fact":
            raise SchemaError("only event_fact candidates may carry element observations")

    @property
    def event_fact(self) -> EventFact:
        """Explicit alias used at the boundary with extraction code."""

        return self.fact

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "FactCandidate":
        if not isinstance(value, Mapping):
            raise SchemaError("fact_candidate must be an object")
        raw_fact = value.get("fact", value.get("event_fact"))
        if raw_fact is None:
            raw_fact = {key: value[key] for key in _FACT_FIELDS if key in value}
        fact = raw_fact if isinstance(raw_fact, EventFact) else EventFact.from_dict(raw_fact)
        raw_signals = value.get("auxiliary_signals")
        raw_observations = value.get("raw_element_observations")
        if raw_observations is None:
            raw_observations = value.get("element_observations") or ()
        return cls(
            candidate_id=value.get("candidate_id", value.get("id")),
            fact=fact,
            field_confidence=dict(value.get("field_confidence", value.get("confidence", {}))),
            missing_fields=tuple(value.get("missing_fields", ())),
            conflict_hints=tuple(value.get("conflict_hints", value.get("conflicts", ()))),
            confirmation_questions=tuple(
                value.get("confirmation_questions", value.get("questions", ()))
            ),
            candidate_kind=value.get("candidate_kind", value.get("kind", "event_fact")),
            extraction_confidence=value.get("extraction_confidence"),
            raw_narrative=value.get("raw_narrative", value.get("narrative")),
            auxiliary_signals=(
                None
                if raw_signals is None
                else raw_signals
                if isinstance(raw_signals, AuxiliarySignals)
                else AuxiliarySignals.from_dict(raw_signals)
            ),
            life_domain=value.get("life_domain"),
            raw_element_observations=tuple(
                item if isinstance(item, RawElementObservation) else RawElementObservation.from_dict(item)
                for item in raw_observations
            ),
        )

    def to_dict(self, *, include_raw_narrative: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "schema_version": FACT_SCHEMA_VERSION,
            "candidate_id": self.candidate_id,
            "fact": self.fact.to_dict(include_raw_narrative=include_raw_narrative),
            "field_confidence": dict(self.field_confidence),
            "missing_fields": list(self.missing_fields),
            "conflict_hints": list(self.conflict_hints),
            "confirmation_questions": list(self.confirmation_questions),
            "candidate_kind": self.candidate_kind,
            "extraction_confidence": self.extraction_confidence,
            "auxiliary_signals": (
                None if self.auxiliary_signals is None else self.auxiliary_signals.to_dict()
            ),
            "life_domain": self.life_domain,
            "raw_element_observations": [item.to_dict() for item in self.raw_element_observations],
        }
        if include_raw_narrative and self.raw_narrative is not None:
            value["raw_narrative"] = self.raw_narrative
        return value


@dataclass(frozen=True, slots=True)
class FactCandidates:
    """Extractor output, including audit-only narrative and signals."""

    candidates: tuple[FactCandidate, ...]
    conversation_id: str | None = None
    raw_dialogue: str | None = None
    auxiliary_signals: AuxiliarySignals | None = None
    extraction_version: str = FACT_SCHEMA_VERSION

    def __post_init__(self) -> None:
        candidates = tuple(self.candidates)
        object.__setattr__(self, "candidates", candidates)
        if any(not isinstance(item, FactCandidate) for item in candidates):
            raise SchemaError("fact_candidates must contain FactCandidate values")
        ids = [item.candidate_id for item in candidates]
        if len(ids) != len(set(ids)):
            raise ValidationError("fact candidate IDs must be unique")
        if self.conversation_id is not None:
            _identifier(self.conversation_id, "conversation_id")
            if any(
                candidate.fact.conversation_id != self.conversation_id
                for candidate in candidates
            ):
                raise ValidationError(
                    "fact candidate conversation IDs must match fact_candidates conversation_id"
                )
        else:
            conversation_ids = {
                candidate.fact.conversation_id
                for candidate in candidates
                if candidate.fact.conversation_id is not None
            }
            if len(conversation_ids) > 1:
                raise ValidationError("fact candidate conversation IDs must be consistent")
        if self.raw_dialogue is not None:
            _text(self.raw_dialogue, "fact_candidates.raw_dialogue")
        if self.auxiliary_signals is not None and not isinstance(self.auxiliary_signals, AuxiliarySignals):
            raise SchemaError("fact_candidates.auxiliary_signals must be AuxiliarySignals or null")
        _text(self.extraction_version, "fact_candidates.extraction_version")

    def __iter__(self):
        return iter(self.candidates)

    def __len__(self) -> int:
        return len(self.candidates)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "FactCandidates":
        if not isinstance(value, Mapping):
            raise SchemaError("fact_candidates must be an object")
        _require_schema_version(value, "fact_candidates")
        raw_signals = value.get("auxiliary_signals")
        return cls(
            candidates=tuple(
                item if isinstance(item, FactCandidate) else FactCandidate.from_dict(item)
                for item in value.get("candidates", ())
            ),
            conversation_id=value.get("conversation_id"),
            raw_dialogue=value.get("raw_dialogue", value.get("dialogue")),
            auxiliary_signals=(
                None
                if raw_signals is None
                else raw_signals
                if isinstance(raw_signals, AuxiliarySignals)
                else AuxiliarySignals.from_dict(raw_signals)
            ),
            extraction_version=value.get("extraction_version", FACT_SCHEMA_VERSION),
        )

    def to_dict(self, *, include_raw_dialogue: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "schema_version": FACT_SCHEMA_VERSION,
            "candidates": [item.to_dict(include_raw_narrative=include_raw_dialogue) for item in self.candidates],
            "conversation_id": self.conversation_id,
            "auxiliary_signals": (
                None if self.auxiliary_signals is None else self.auxiliary_signals.to_dict()
            ),
            "extraction_version": self.extraction_version,
        }
        if include_raw_dialogue and self.raw_dialogue is not None:
            value["raw_dialogue"] = self.raw_dialogue
        return value


@dataclass(frozen=True, slots=True)
class FactVerification:
    """Append-only audit record for one user verification operation."""

    operation_id: str
    candidate_id: str
    action: str
    recorded_at: str = field(default_factory=_now)
    response_turn_id: str | None = None
    previous_fact_id: str | None = None
    resulting_fact_id: str | None = None
    corrected_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _identifier(self.operation_id, "operation_id")
        _identifier(self.candidate_id, "candidate_id")
        if self.action not in FACT_VERIFICATION_ACTIONS:
            raise SchemaError("invalid fact verification action")
        _timestamp(self.recorded_at, "fact_verification.recorded_at")
        if self.response_turn_id is None:
            raise ValidationError("fact_verification.response_turn_id is required for audit")
        for name in ("response_turn_id", "previous_fact_id", "resulting_fact_id"):
            value = getattr(self, name)
            if value is not None:
                _identifier(value, f"fact_verification.{name}")
        object.__setattr__(self, "corrected_fields", _strings(self.corrected_fields, "corrected_fields"))
        if len(self.corrected_fields) != len(set(self.corrected_fields)):
            raise ValidationError("fact_verification.corrected_fields must be unique")
        if any(name not in _CORRECTABLE_FACT_FIELD_SET for name in self.corrected_fields):
            raise SchemaError("fact_verification.corrected_fields contains an unknown field")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "FactVerification":
        if not isinstance(value, Mapping):
            raise SchemaError("fact_verification must be an object")
        _require_schema_version(value, "fact_verification")
        return cls(
            operation_id=value.get("operation_id", value.get("id")),
            candidate_id=value.get("candidate_id"),
            action=value.get("action"),
            recorded_at=value.get("recorded_at", _now()),
            response_turn_id=value.get("response_turn_id"),
            previous_fact_id=value.get("previous_fact_id"),
            resulting_fact_id=value.get("resulting_fact_id"),
            corrected_fields=value.get("corrected_fields", ()),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": FACT_SCHEMA_VERSION,
            "operation_id": self.operation_id,
            "candidate_id": self.candidate_id,
            "action": self.action,
            "recorded_at": self.recorded_at,
            "response_turn_id": self.response_turn_id,
            "previous_fact_id": self.previous_fact_id,
            "resulting_fact_id": self.resulting_fact_id,
            "corrected_fields": list(self.corrected_fields),
        }


@dataclass(frozen=True, slots=True)
class ConfirmedFact:
    """A user-confirmed fact version admitted to inference."""

    confirmation_id: str
    candidate_id: str
    fact: EventFact
    action: str
    confirmed_at: str = field(default_factory=_now)
    verification_turn_id: str | None = None
    verification_operation_id: str | None = None
    supersedes_confirmation_id: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.confirmation_id, "confirmation_id")
        _identifier(self.candidate_id, "candidate_id")
        if not isinstance(self.fact, EventFact):
            raise SchemaError("confirmed_fact.fact must be an EventFact")
        if self.action not in {"confirm", "correct"}:
            raise SchemaError("invalid confirmed_fact action")
        expected_status = "user_confirmed" if self.action == "confirm" else "user_corrected"
        if self.fact.verification_status != expected_status:
            raise SchemaError(f"{self.action} confirmed fact has an invalid verification_status")
        if not self.fact.source_turns:
            raise ValidationError("confirmed_fact requires at least one source turn")
        _timestamp(self.confirmed_at, "confirmed_fact.confirmed_at")
        if self.verification_turn_id is None:
            raise ValidationError("confirmed_fact.verification_turn_id is required for audit")
        if self.verification_operation_id is None:
            raise ValidationError("confirmed_fact.verification_operation_id is required for audit")
        for name in (
            "verification_turn_id",
            "verification_operation_id",
            "supersedes_confirmation_id",
        ):
            value = getattr(self, name)
            if value is not None:
                _identifier(value, f"confirmed_fact.{name}")
        if self.supersedes_confirmation_id == self.confirmation_id:
            raise SchemaError("confirmed_fact cannot supersede itself")

    @property
    def event_fact(self) -> EventFact:
        return self.fact

    @property
    def event_id(self) -> str:
        return self.fact.event_id

    @property
    def revision(self) -> int:
        return self.fact.revision

    def inference_dict(self) -> dict[str, Any]:
        """Return only the structured, non-narrative inference projection."""

        return {
            "confirmation_id": self.confirmation_id,
            "candidate_id": self.candidate_id,
            "event_id": self.fact.event_id,
            "revision": self.fact.revision,
            "situation": self.fact.situation,
            "actual_action": self.fact.actual_action,
            "decision_factors": list(self.fact.decision_factors),
            "outcome": self.fact.outcome,
            "source_turns": list(self.fact.source_turns),
            "alternative_explanations": list(self.fact.alternative_explanations),
            "counterevidence": list(self.fact.counterevidence),
            "evidence_grade": self.fact.evidence_grade,
            "conversation_id": self.fact.conversation_id,
            "verification_status": self.fact.verification_status,
            "action": self.action,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ConfirmedFact":
        if not isinstance(value, Mapping):
            raise SchemaError("confirmed_fact must be an object")
        _require_schema_version(value, "confirmed_fact")
        raw_fact = value.get("fact", value.get("event_fact"))
        fact = raw_fact if isinstance(raw_fact, EventFact) else EventFact.from_dict(raw_fact)
        return cls(
            confirmation_id=value.get("confirmation_id", value.get("id")),
            candidate_id=value.get("candidate_id"),
            fact=fact,
            action=value.get("action", "confirm"),
            confirmed_at=value.get("confirmed_at", _now()),
            verification_turn_id=value.get("verification_turn_id"),
            verification_operation_id=value.get("verification_operation_id"),
            supersedes_confirmation_id=value.get("supersedes_confirmation_id"),
        )

    def to_dict(self, *, include_raw_narrative: bool = True) -> dict[str, Any]:
        return {
            "schema_version": FACT_SCHEMA_VERSION,
            "confirmation_id": self.confirmation_id,
            "candidate_id": self.candidate_id,
            "fact": self.fact.to_dict(include_raw_narrative=include_raw_narrative),
            "action": self.action,
            "confirmed_at": self.confirmed_at,
            "verification_turn_id": self.verification_turn_id,
            "verification_operation_id": self.verification_operation_id,
            "supersedes_confirmation_id": self.supersedes_confirmation_id,
        }


@dataclass(frozen=True, slots=True)
class ConfirmedFacts:
    """Versioned fact ledger returned by the verifier.

    ``facts`` retains every admitted version for audit.  Iteration and
    :meth:`active_facts` expose only the latest non-denied, non-superseded
    versions, which is the only projection accepted by inference.
    """

    facts: tuple[ConfirmedFact, ...] = ()
    verification_history: tuple[FactVerification, ...] = ()
    denied_candidate_ids: tuple[str, ...] = ()
    superseded_confirmation_ids: tuple[str, ...] = ()
    ledger_version: int = 0

    def __post_init__(self) -> None:
        facts = tuple(self.facts)
        history = tuple(self.verification_history)
        object.__setattr__(self, "facts", facts)
        object.__setattr__(self, "verification_history", history)
        if any(not isinstance(item, ConfirmedFact) for item in facts):
            raise SchemaError("confirmed_facts.facts must contain ConfirmedFact values")
        if any(not isinstance(item, FactVerification) for item in history):
            raise SchemaError("confirmed_facts.verification_history must contain FactVerification values")
        confirmation_ids = [item.confirmation_id for item in facts]
        if len(confirmation_ids) != len(set(confirmation_ids)):
            raise ValidationError("confirmation IDs must be unique")
        event_ids = [item.event_id for item in facts]
        if len(event_ids) != len(set(event_ids)):
            raise ValidationError("confirmed fact event IDs must be unique")
        object.__setattr__(
            self,
            "denied_candidate_ids",
            _unique_identifiers(self.denied_candidate_ids, "denied_candidate_ids"),
        )
        object.__setattr__(
            self,
            "superseded_confirmation_ids",
            _unique_identifiers(self.superseded_confirmation_ids, "superseded_confirmation_ids"),
        )
        if not isinstance(self.ledger_version, int) or isinstance(self.ledger_version, bool) or self.ledger_version < 0:
            raise SchemaError("confirmed_facts.ledger_version must be non-negative")
        if self.ledger_version != len(history):
            raise ValidationError("confirmed_facts ledger_version must equal verification history length")
        _validate_audit_consistency(
            facts,
            history,
            set(self.denied_candidate_ids),
            set(self.superseded_confirmation_ids),
        )

    def all_facts(self) -> tuple[ConfirmedFact, ...]:
        return self.facts

    def active_facts(self) -> tuple[ConfirmedFact, ...]:
        denied = set(self.denied_candidate_ids)
        superseded = set(self.superseded_confirmation_ids)
        active: list[ConfirmedFact] = []
        for item in self.facts:
            if item.candidate_id in denied or item.confirmation_id in superseded:
                continue
            active.append(item)
        return tuple(active)

    def __iter__(self):
        return iter(self.active_facts())

    def __len__(self) -> int:
        return len(self.active_facts())

    def __getitem__(self, index: int) -> ConfirmedFact:
        return self.active_facts()[index]

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ConfirmedFacts":
        if not isinstance(value, Mapping):
            raise SchemaError("confirmed_facts must be an object")
        _require_schema_version(value, "confirmed_facts")
        return cls(
            facts=tuple(
                item if isinstance(item, ConfirmedFact) else ConfirmedFact.from_dict(item)
                for item in value.get("facts", ())
            ),
            verification_history=tuple(
                item if isinstance(item, FactVerification) else FactVerification.from_dict(item)
                for item in value.get("verification_history", ())
            ),
            denied_candidate_ids=value.get("denied_candidate_ids", ()),
            superseded_confirmation_ids=value.get("superseded_confirmation_ids", ()),
            ledger_version=value.get("ledger_version", 0),
        )

    def to_dict(self, *, include_raw_narrative: bool = True) -> dict[str, Any]:
        return {
            "schema_version": FACT_SCHEMA_VERSION,
            "facts": [item.to_dict(include_raw_narrative=include_raw_narrative) for item in self.facts],
            "verification_history": [item.to_dict() for item in self.verification_history],
            "denied_candidate_ids": list(self.denied_candidate_ids),
            "superseded_confirmation_ids": list(self.superseded_confirmation_ids),
            "ledger_version": self.ledger_version,
        }


def _unique_identifiers(values: Iterable[Any], field_name: str) -> tuple[str, ...]:
    result = tuple(_identifier(value, field_name) for value in values)
    if len(result) != len(set(result)):
        raise ValidationError(f"{field_name} must contain unique IDs")
    return result


def _validate_audit_consistency(
    facts: tuple[ConfirmedFact, ...],
    history: tuple[FactVerification, ...],
    denied_candidate_ids: set[str],
    superseded_confirmation_ids: set[str],
) -> None:
    """Delegate ledger validation without coupling the model module to storage logic."""

    from .fact_verification import validate_audit_consistency

    validate_audit_consistency(
        facts,
        history,
        denied_candidate_ids,
        superseded_confirmation_ids,
    )


@dataclass(frozen=True, slots=True)
class FactVerificationRequest:
    """Normalized user response accepted by :class:`FactVerifier`."""

    action: str
    candidate_id: str | None = None
    correction: Mapping[str, Any] | EventFact | None = None
    response_turn_id: str | None = None
    operation_id: str | None = None

    def __post_init__(self) -> None:
        if self.action not in FACT_VERIFICATION_ACTIONS:
            raise SchemaError("invalid fact verification action")
        if self.candidate_id is not None:
            _identifier(self.candidate_id, "candidate_id")
        if self.response_turn_id is not None:
            _identifier(self.response_turn_id, "response_turn_id")
        if self.operation_id is not None:
            _identifier(self.operation_id, "operation_id")
        if self.correction is not None and not isinstance(self.correction, (Mapping, EventFact)):
            raise SchemaError("fact verification correction must be an object or EventFact")
        if isinstance(self.correction, Mapping):
            object.__setattr__(self, "correction", _freeze_value(self.correction))

    @classmethod
    def from_value(cls, value: Any) -> "FactVerificationRequest":
        if isinstance(value, cls):
            return value
        if isinstance(value, str):
            return cls(action=value.strip().lower())
        if not isinstance(value, Mapping):
            raise SchemaError("user fact response must be an object")
        action = value.get("action", value.get("decision", value.get("response")))
        if isinstance(action, str):
            action = action.strip().lower()
        correction = value.get("correction", value.get("corrected_fact", value.get("corrected_event")))
        if correction is None and action == "correct":
            correction = value.get("fields", value.get("fact", value.get("event_fact")))
        if correction is None and action == "correct":
            envelope_fields = {
                "action",
                "decision",
                "response",
                "candidate_id",
                "fact_candidate_id",
                "response_turn_id",
                "turn_id",
                "operation_id",
            }
            inline_fields = {
                key: child for key, child in value.items() if key not in envelope_fields
            }
            if inline_fields:
                correction = inline_fields
        return cls(
            action=action,
            candidate_id=value.get("candidate_id", value.get("fact_candidate_id")),
            correction=correction,
            response_turn_id=value.get("response_turn_id", value.get("turn_id")),
            operation_id=value.get("operation_id"),
        )


@dataclass(frozen=True, slots=True)
class QuestionIntent:
    """Structured evidence-seeking intent rendered by a separate layer."""

    goal: str
    missing_fact: str
    preferred_context: str
    question_mode: str
    avoid: tuple[str, ...] = ()
    intent_id: str | None = None
    source_inference_snapshot_id: str | None = None

    def __post_init__(self) -> None:
        _text(self.goal, "question_intent.goal")
        _text(self.missing_fact, "question_intent.missing_fact")
        _text(self.preferred_context, "question_intent.preferred_context")
        _text(self.question_mode, "question_intent.question_mode")
        object.__setattr__(self, "avoid", _strings(self.avoid, "question_intent.avoid"))
        if self.intent_id is not None:
            _identifier(self.intent_id, "question_intent.intent_id")
        if self.source_inference_snapshot_id is not None:
            _identifier(self.source_inference_snapshot_id, "source_inference_snapshot_id")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "QuestionIntent":
        if not isinstance(value, Mapping):
            raise SchemaError("question_intent must be an object")
        _require_schema_version(value, "question_intent")
        return cls(
            goal=value.get("goal"),
            missing_fact=value.get("missing_fact", value.get("fact_to_confirm")),
            preferred_context=value.get("preferred_context", value.get("context")),
            question_mode=value.get("question_mode", value.get("mode")),
            avoid=tuple(value.get("avoid", ())),
            intent_id=value.get("intent_id", value.get("id")),
            source_inference_snapshot_id=value.get("source_inference_snapshot_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "schema_version": FACT_SCHEMA_VERSION,
            "goal": self.goal,
            "missing_fact": self.missing_fact,
            "preferred_context": self.preferred_context,
            "question_mode": self.question_mode,
            "avoid": list(self.avoid),
        }
        if self.intent_id is not None:
            value["intent_id"] = self.intent_id
        if self.source_inference_snapshot_id is not None:
            value["source_inference_snapshot_id"] = self.source_inference_snapshot_id
        return value


# Keep the historical ``socionics_agent.facts`` imports stable while keeping
# state-transition logic in its own module.
from .fact_verification import FactExtractor, FactVerifier  # noqa: E402


__all__ = [
    "AuxiliarySignals",
    "FACT_CANDIDATE_KINDS",
    "FACT_SCHEMA_VERSION",
    "FACT_VERIFICATION_ACTIONS",
    "FACT_VERIFICATION_STATUSES",
    "ConfirmedFact",
    "ConfirmedFacts",
    "EventFact",
    "FactCandidate",
    "FactCandidates",
    "FactExtractor",
    "FactVerification",
    "FactVerificationRequest",
    "FactVerifier",
    "QuestionIntent",
    "RawElementObservation",
]
