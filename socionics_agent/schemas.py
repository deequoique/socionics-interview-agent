"""Typed, serializable contracts for the pilot.

The controller keeps the rich reasoning objects in memory for human review,
but the default ``to_dict`` methods deliberately omit free-form reasoning and
answer text.  This makes it difficult for ordinary CLI output or logs to leak
private questionnaire content.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from copy import deepcopy
import hashlib
import math
import re
from typing import Any, Iterable, Mapping, Sequence

from .constants import (
    EFFECT_VALUES,
    QUESTION_IDS,
    QUESTIONNAIRE_VERSION,
    SINGLE_TURN_TOOL_PROTOCOL_VERSION,
    RUN_PHASE_VALUES,
    SCORING_TOOL_PROTOCOL_VERSION,
    SCORE_DELTA_VALUES,
    SOCIONICS_TYPES,
    STATUS_VALUES,
    STRENGTH_VALUES,
    TIER_VALUES,
)
from .errors import LeakageError, SchemaError, ValidationError


_QUESTION_ID_RE = re.compile(r"^(?:q|question)[ _-]?0*(\d{1,2})$", re.IGNORECASE)
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_FORBIDDEN_VISIBLE_KEYS = frozenset(
    {
        "type",
        "final_type",
        "reference_label",
        "label",
        "source_file",
        "source_path",
        "filename",
        "file_name",
        "type_directory",
        "directory",
        "type_dir",
        "raw_path",
    }
)


def validate_candidate_ranking(
    values: Iterable[Any],
    *,
    field_name: str = "candidate_ranking",
    require_complete: bool = True,
) -> tuple[str, ...]:
    """Validate an explicit model ranking without introducing a tie-break.

    Adaptive runs require the complete 16-type order.  The optional partial
    mode is kept for consumers that only need a Top-k response, but it still
    requires at least four unique, known types and never fills omitted values
    from the package constant order.
    """

    if values is None or isinstance(values, (str, bytes)):
        raise SchemaError(f"{field_name} must be an ordered list of types")
    result = tuple(values)
    minimum = len(SOCIONICS_TYPES) if require_complete else 4
    if len(result) < minimum or len(result) > len(SOCIONICS_TYPES):
        raise SchemaError(
            f"{field_name} must contain {minimum}..{len(SOCIONICS_TYPES)} unique types"
        )
    if any(not isinstance(candidate, str) or candidate not in SOCIONICS_TYPES for candidate in result):
        raise SchemaError(f"{field_name} contains an unknown type")
    if len(set(result)) != len(result):
        raise SchemaError(f"{field_name} contains duplicate types")
    if require_complete and set(result) != set(SOCIONICS_TYPES):
        raise SchemaError(f"{field_name} must rank all 16 types")
    return result


def normalize_question_id(value: str) -> str:
    """Normalize common question spellings to the frozen ``q01``…``q24`` IDs."""

    if not isinstance(value, str):
        raise SchemaError("question_id must be a string")
    match = _QUESTION_ID_RE.fullmatch(value.strip())
    if not match:
        raise SchemaError(f"invalid question_id: {value!r}")
    number = int(match.group(1))
    if number < 1 or number > 24:
        raise SchemaError(f"question_id outside the frozen 24Q bank: {value!r}")
    return f"q{number:02d}"


def _text(value: Any, field_name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise SchemaError(f"{field_name} must be a string")
    result = value.strip()
    if not allow_empty and not result:
        raise SchemaError(f"{field_name} must not be empty")
    return result


def _identifier(value: Any, field_name: str) -> str:
    result = _text(value, field_name)
    if not _ID_RE.fullmatch(result):
        raise SchemaError(f"invalid {field_name}")
    return result


def _tuple_strings(values: Iterable[Any], field_name: str) -> tuple[str, ...]:
    if values is None or isinstance(values, (str, bytes)):
        raise SchemaError(f"{field_name} must be a list of strings")
    result = tuple(_text(value, field_name) for value in values)
    return result


def _check_no_hidden_keys(value: Any, path: str = "root") -> None:
    """Reject hidden dataset metadata in an Agent-visible JSON object."""

    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).strip().lower()
            if normalized in _FORBIDDEN_VISIBLE_KEYS:
                raise LeakageError(f"hidden metadata field at {path}.{key}")
            _check_no_hidden_keys(child, f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            _check_no_hidden_keys(child, f"{path}[{index}]")


_REASONING_KEYS = frozenset(
    {
        "agent_stop_rationale",
        "alternative_explanations",
        "discrimination_intent",
        "exclusion_reason",
        "key_uncertainties",
        "observation",
        "observation_target",
        "open_discriminations",
        "ranking_rationale",
        "reason",
        "recommended_followups",
        "report",
        "revisions",
        "uncertainty",
    }
)


ANALYSIS_BATCH_STATUS_VALUES = (
    "pending_answers",
    "pending_analysis",
    "analyzed",
)


ASSESSMENT_TURN_STATUS_VALUES = (
    "awaiting_answer",
    "pending_decision",
    "decided",
)


def _strip_reasoning(value: Any) -> Any:
    """Remove free-form semantic text from safe/default serialization."""

    if isinstance(value, Mapping):
        return {
            str(key): _strip_reasoning(child)
            for key, child in value.items()
            if str(key) not in _REASONING_KEYS
        }
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_strip_reasoning(child) for child in value]
    return value


@dataclass(frozen=True, slots=True)
class Question:
    question_id: str
    text: str
    version: str = QUESTIONNAIRE_VERSION

    def __post_init__(self) -> None:
        canonical_id = normalize_question_id(self.question_id)
        object.__setattr__(self, "question_id", canonical_id)
        _text(self.text, "question.text")
        _text(self.version, "question.version")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Question":
        return cls(
            question_id=value.get("question_id", value.get("id")),
            text=value.get("text", value.get("question_text")),
            version=value.get("version", QUESTIONNAIRE_VERSION),
        )

    def to_dict(self) -> dict[str, str]:
        return {
            "question_id": self.question_id,
            "text": self.text,
            "version": self.version,
        }


@dataclass(frozen=True, slots=True)
class QuestionBank:
    questions: tuple[Question, ...]
    version: str = QUESTIONNAIRE_VERSION

    def __post_init__(self) -> None:
        if len(self.questions) != len(QUESTION_IDS):
            raise ValidationError("the frozen core question bank must contain 24 questions")
        ids = tuple(question.question_id for question in self.questions)
        if set(ids) != set(QUESTION_IDS):
            raise ValidationError("the frozen core question bank must contain q01 through q24")
        if len(ids) != len(set(ids)):
            raise ValidationError("question IDs must be unique")
        _text(self.version, "question_bank.version")
        if any(question.version != self.version for question in self.questions):
            raise ValidationError("every question version must match the question bank version")

    @classmethod
    def default(cls) -> "QuestionBank":
        """Return a safe placeholder bank for demos and controller tests.

        Production runs must replace these placeholders with the approved
        project question text via :meth:`from_dict`.  No private source
        question is bundled in the package.
        """

        return cls(
            tuple(
                Question(
                    question_id=question_id,
                    text=f"Canonical core question slot {question_id}; supply approved text.",
                )
                for question_id in QUESTION_IDS
            )
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "QuestionBank":
        if not isinstance(value, Mapping):
            raise SchemaError("question bank must be an object")
        questions = value.get("questions") if isinstance(value, Mapping) else None
        if not isinstance(questions, Sequence) or isinstance(questions, (str, bytes)):
            raise SchemaError("question bank requires a questions list")
        return cls(
            tuple(Question.from_dict(item) for item in questions),
            version=value.get("version", QUESTIONNAIRE_VERSION),
        )

    def get(self, question_id: str) -> Question:
        canonical_id = normalize_question_id(question_id)
        for question in self.questions:
            if question.question_id == canonical_id:
                return question
        raise KeyError(canonical_id)

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "questions": [q.to_dict() for q in self.questions]}


@dataclass(frozen=True, slots=True)
class Answer:
    answer_id: str
    question_id: str
    text: str
    source_start: int | None = None
    source_end: int | None = None

    def __post_init__(self) -> None:
        _identifier(self.answer_id, "answer_id")
        canonical_id = normalize_question_id(self.question_id)
        object.__setattr__(self, "question_id", canonical_id)
        _text(self.text, "answer.text")
        if self.source_start is not None and (not isinstance(self.source_start, int) or self.source_start < 0):
            raise SchemaError("answer.source_start must be a non-negative integer")
        if self.source_end is not None and (not isinstance(self.source_end, int) or self.source_end < 0):
            raise SchemaError("answer.source_end must be a non-negative integer")
        if self.source_start is not None and self.source_end is not None and self.source_end < self.source_start:
            raise SchemaError("answer.source_end must not precede answer.source_start")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any], *, default_id: str | None = None) -> "Answer":
        answer_id = value.get("answer_id", value.get("id", default_id))
        if answer_id is None:
            raise SchemaError("answer requires answer_id")
        return cls(
            answer_id=answer_id,
            question_id=value.get("question_id", value.get("question")),
            text=value.get("text", value.get("answer")),
            source_start=value.get("source_start"),
            source_end=value.get("source_end"),
        )

    def to_public_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "answer_id": self.answer_id,
            "question_id": self.question_id,
        }
        if include_text:
            result["text"] = self.text
        if self.source_start is not None:
            result["source_start"] = self.source_start
        if self.source_end is not None:
            result["source_end"] = self.source_end
        return result


@dataclass(frozen=True, slots=True)
class AgentCase:
    """Only the fields that an Agent is allowed to see."""

    respondent_id: str
    questionnaire_version: str
    answers: tuple[Answer, ...]

    def __post_init__(self) -> None:
        _identifier(self.respondent_id, "respondent_id")
        _text(self.questionnaire_version, "questionnaire_version")
        if not self.answers:
            raise ValidationError("AgentCase must contain at least one answer")
        ids = [answer.question_id for answer in self.answers]
        if len(ids) != len(set(ids)):
            raise ValidationError("AgentCase contains duplicate question IDs")
        answer_ids = [answer.answer_id for answer in self.answers]
        if len(answer_ids) != len(set(answer_ids)):
            raise ValidationError("AgentCase contains duplicate answer IDs")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AgentCase":
        _check_no_hidden_keys(value)
        raw_answers = value.get("answers")
        if isinstance(raw_answers, Mapping):
            raw_answers = [
                {"question_id": question_id, "text": answer_text}
                for question_id, answer_text in raw_answers.items()
            ]
        if not isinstance(raw_answers, Sequence) or isinstance(raw_answers, (str, bytes)):
            raise SchemaError("AgentCase requires an answers list")
        respondent_id = value.get("respondent_id", value.get("id"))
        answers = []
        for item in raw_answers:
            answer_value = dict(item)
            qid = normalize_question_id(answer_value.get("question_id", answer_value.get("question")))
            answer_value["question_id"] = qid
            answer_value.setdefault("answer_id", derive_answer_id(respondent_id, qid))
            answers.append(Answer.from_dict(answer_value))
        return cls(
            respondent_id=respondent_id,
            questionnaire_version=value.get("questionnaire_version", QUESTIONNAIRE_VERSION),
            answers=tuple(answers),
        )

    def answer_for(self, question_id: str) -> Answer:
        canonical_id = normalize_question_id(question_id)
        for answer in self.answers:
            if answer.question_id == canonical_id:
                return answer
        raise KeyError(canonical_id)

    def available_question_ids(self, question_bank: QuestionBank) -> tuple[str, ...]:
        known = {answer.question_id for answer in self.answers}
        return tuple(question.question_id for question in question_bank.questions if question.question_id in known)

    def to_public_dict(self, *, include_text: bool = True) -> dict[str, Any]:
        return {
            "respondent_id": self.respondent_id,
            "questionnaire_version": self.questionnaire_version,
            "answers": [answer.to_public_dict(include_text=include_text) for answer in self.answers],
        }


@dataclass(frozen=True, slots=True)
class EvidenceItem:
    evidence_id: str
    answer_id: str
    observation: str
    effect: str
    candidate_scope: tuple[str, ...]
    alternative_explanations: tuple[str, ...] = ()
    strength: str = "moderate"
    source_start: int | None = None
    source_end: int | None = None

    def __post_init__(self) -> None:
        _identifier(self.evidence_id, "evidence_id")
        _identifier(self.answer_id, "answer_id")
        _text(self.observation, "evidence.observation")
        if self.effect not in EFFECT_VALUES:
            raise SchemaError(f"invalid evidence effect: {self.effect!r}")
        if not self.candidate_scope:
            raise SchemaError("evidence.candidate_scope must not be empty")
        if any(candidate not in SOCIONICS_TYPES for candidate in self.candidate_scope):
            raise SchemaError("evidence candidate_scope contains an unknown type")
        if self.strength not in STRENGTH_VALUES:
            raise SchemaError(f"invalid evidence strength: {self.strength!r}")
        if self.source_start is not None and (not isinstance(self.source_start, int) or self.source_start < 0):
            raise SchemaError("evidence.source_start must be a non-negative integer")
        if self.source_end is not None and (not isinstance(self.source_end, int) or self.source_end < 0):
            raise SchemaError("evidence.source_end must be a non-negative integer")
        if self.source_start is not None and self.source_end is not None and self.source_end < self.source_start:
            raise SchemaError("evidence.source_end must not precede source_start")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "EvidenceItem":
        source_span = value.get("source_span")
        source_start = value.get("source_start")
        source_end = value.get("source_end")
        if isinstance(source_span, Mapping):
            source_start = source_span.get("start", source_start)
            source_end = source_span.get("end", source_end)
        elif isinstance(source_span, Sequence) and not isinstance(source_span, (str, bytes)) and len(source_span) == 2:
            source_start, source_end = source_span
        scope = value.get("candidate_scope", value.get("candidates", ()))
        alternatives = value.get("alternative_explanations", value.get("alternatives", ()))
        return cls(
            evidence_id=value.get("evidence_id", value.get("id")),
            answer_id=value.get("answer_id"),
            observation=value.get("observation"),
            effect=value.get("effect", "ambiguous"),
            candidate_scope=tuple(scope),
            alternative_explanations=_tuple_strings(alternatives, "alternative_explanations"),
            strength=value.get("strength", "moderate"),
            source_start=source_start,
            source_end=source_end,
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "evidence_id": self.evidence_id,
            "answer_id": self.answer_id,
            "effect": self.effect,
            "candidate_scope": list(self.candidate_scope),
            "strength": self.strength,
        }
        if self.source_start is not None or self.source_end is not None:
            result["source_span"] = {"start": self.source_start, "end": self.source_end}
        if include_reasoning:
            result["observation"] = self.observation
            result["alternative_explanations"] = list(self.alternative_explanations)
        return result


INFORMATION_OBSERVATION_KINDS = (
    "element_content",
    "parameter_indicator",
    "stated_importance",
    "structural_tension",
)
INFORMATION_OBSERVATION_STATUSES = ("clear", "ambiguous", "not_observed", "not_elicited")
INFORMATION_PARAMETERS = ("EX", "NR", "ST", "TM")


@dataclass(frozen=True, slots=True)
class InformationObservation:
    """Answer-grounded information observation kept outside type evidence."""

    observation_id: str
    kind: str
    status: str
    element: str
    parameter: str | None
    source_question_id: str
    source_answer_id: str
    source_start: int | None = None
    source_end: int | None = None
    source_quote: str | None = None
    alternative_explanations: tuple[str, ...] = ()
    importance_level: str | None = None
    notes: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.observation_id, "information_observation.observation_id")
        if self.kind not in INFORMATION_OBSERVATION_KINDS:
            raise SchemaError("invalid information observation kind")
        if self.status not in INFORMATION_OBSERVATION_STATUSES:
            raise SchemaError("invalid information observation status")
        _text(self.element, "information_observation.element")
        _identifier(self.source_question_id, "information_observation.source_question_id")
        _identifier(self.source_answer_id, "information_observation.source_answer_id")
        if self.parameter is not None and self.parameter not in INFORMATION_PARAMETERS:
            raise SchemaError("invalid information observation parameter")
        if self.kind == "parameter_indicator" and self.parameter is None:
            raise SchemaError("parameter_indicator requires parameter")
        if (self.source_start is None) != (self.source_end is None):
            raise SchemaError("information observation source span must include start and end together")
        for name, value in (("source_start", self.source_start), ("source_end", self.source_end)):
            if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 0):
                raise SchemaError(f"information observation {name} must be a non-negative integer")
        if self.source_start is not None and self.source_end is not None and self.source_end < self.source_start:
            raise SchemaError("information observation source_end must not precede source_start")
        if self.source_quote is not None:
            _text(self.source_quote, "information_observation.source_quote")
        if any(not isinstance(item, str) or not item.strip() for item in self.alternative_explanations):
            raise SchemaError("information observation alternatives must be non-empty strings")
        if self.importance_level is not None:
            _text(self.importance_level, "information_observation.importance_level")
        if self.notes is not None:
            _text(self.notes, "information_observation.notes")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "InformationObservation":
        if not isinstance(value, Mapping):
            raise SchemaError("information observation must be an object")
        span = value.get("evidence_span", value.get("source_span"))
        start, end = value.get("source_start"), value.get("source_end")
        if isinstance(span, Mapping):
            start, end = span.get("start", start), span.get("end", end)
        elif isinstance(span, Sequence) and not isinstance(span, (str, bytes)) and len(span) == 2:
            start, end = span
        alternatives = value.get("alternative_explanations", ())
        if isinstance(alternatives, (str, bytes)) or not isinstance(alternatives, Sequence):
            raise SchemaError("information observation alternatives must be a list")
        return cls(
            observation_id=value.get("observation_id", value.get("id")),
            kind=value.get("kind"),
            status=value.get("status"),
            element=value.get("element"),
            parameter=value.get("parameter"),
            source_question_id=value.get("source_question_id"),
            source_answer_id=value.get("source_answer_id"),
            source_start=start,
            source_end=end,
            source_quote=value.get("source_quote", value.get("quote")),
            alternative_explanations=tuple(alternatives),
            importance_level=value.get("importance_level"),
            notes=value.get("notes"),
        )

    def to_dict(self, *, include_reasoning: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "observation_id": self.observation_id,
            "kind": self.kind,
            "status": self.status,
            "element": self.element,
            "parameter": self.parameter,
            "source_question_id": self.source_question_id,
            "source_answer_id": self.source_answer_id,
            "evidence_span": {"start": self.source_start, "end": self.source_end},
            "alternative_explanations": list(self.alternative_explanations),
        }
        if self.source_quote is not None:
            result["source_quote"] = self.source_quote
        if self.importance_level is not None:
            result["importance_level"] = self.importance_level
        if self.notes is not None and include_reasoning:
            result["notes"] = self.notes
        return result


@dataclass(frozen=True, slots=True)
class DiscriminationIntent:
    candidate_scope: tuple[str, ...]
    observation_target: str

    def __post_init__(self) -> None:
        if not self.candidate_scope:
            raise SchemaError("discrimination intent must name candidate types")
        if any(candidate not in SOCIONICS_TYPES for candidate in self.candidate_scope):
            raise SchemaError("discrimination intent contains an unknown type")
        _text(self.observation_target, "discrimination_intent.observation_target")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "DiscriminationIntent":
        scope = value.get("candidate_scope", value.get("candidates", ()))
        return cls(tuple(scope), value.get("observation_target", value.get("intent")))

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result = {"candidate_scope": list(self.candidate_scope)}
        if include_reasoning:
            result["observation_target"] = self.observation_target
        return result


@dataclass(frozen=True, slots=True)
class CandidateUpdate:
    candidate_type: str
    status: str | None = None
    tier: str | None = None
    reason: str | None = None
    support_evidence_ids: tuple[str, ...] = ()
    counter_evidence_ids: tuple[str, ...] = ()
    unresolved_questions: tuple[str, ...] = ()
    score_delta: int = 0

    def __post_init__(self) -> None:
        if self.candidate_type not in SOCIONICS_TYPES:
            raise SchemaError(f"unknown candidate type: {self.candidate_type!r}")
        if self.status is not None and self.status not in STATUS_VALUES:
            raise SchemaError(f"invalid candidate status: {self.status!r}")
        if self.tier is not None and self.tier not in TIER_VALUES:
            raise SchemaError(f"invalid candidate tier: {self.tier!r}")
        if (
            not isinstance(self.score_delta, int)
            or isinstance(self.score_delta, bool)
            or self.score_delta not in SCORE_DELTA_VALUES
        ):
            raise SchemaError(f"invalid candidate score_delta: {self.score_delta!r}")
        if self.status is not None or self.tier is not None:
            _text(self.reason, "candidate_update.reason")
        object.__setattr__(
            self,
            "unresolved_questions",
            tuple(normalize_question_id(question_id) for question_id in self.unresolved_questions),
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CandidateUpdate":
        return cls(
            candidate_type=value.get("candidate_type", value.get("type")),
            status=value.get("status"),
            tier=value.get("tier"),
            reason=value.get("reason"),
            support_evidence_ids=_tuple_strings(value.get("support_evidence_ids", value.get("support", ())), "support_evidence_ids"),
            counter_evidence_ids=_tuple_strings(value.get("counter_evidence_ids", value.get("counter", ())), "counter_evidence_ids"),
            unresolved_questions=_tuple_strings(value.get("unresolved_questions", ()), "unresolved_questions"),
            score_delta=value.get("score_delta", 0),
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {"candidate_type": self.candidate_type}
        if self.status is not None:
            result["status"] = self.status
        if self.tier is not None:
            result["tier"] = self.tier
        if self.support_evidence_ids:
            result["support_evidence_ids"] = list(self.support_evidence_ids)
        if self.counter_evidence_ids:
            result["counter_evidence_ids"] = list(self.counter_evidence_ids)
        if self.unresolved_questions:
            result["unresolved_questions"] = list(self.unresolved_questions)
        if self.score_delta:
            result["score_delta"] = self.score_delta
        if include_reasoning and self.reason is not None:
            result["reason"] = self.reason
        return result


@dataclass(frozen=True, slots=True)
class AgentResponse:
    """One structured adapter response.

    ``selected_question_id`` is mandatory while questions remain.  The
    controller validates that it is unused and belongs to the frozen bank.
    ``None`` is valid only for the post-q24 finalization call.
    """

    selected_question_id: str | None
    discrimination_intent: DiscriminationIntent | None
    # Kept defaulted solely so old callers fail with a clear SchemaError
    # instead of a Python constructor TypeError.  The controller requires a
    # complete explicit order on every response.
    candidate_ranking: tuple[str, ...] = ()
    evidence: tuple[EvidenceItem, ...] = ()
    candidate_updates: tuple[CandidateUpdate, ...] = ()
    open_discriminations: tuple[str, ...] = ()
    agent_would_stop: bool = False
    stop_rationale: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "candidate_ranking",
            validate_candidate_ranking(self.candidate_ranking, require_complete=True),
        )
        if self.selected_question_id is not None:
            object.__setattr__(self, "selected_question_id", normalize_question_id(self.selected_question_id))
        if self.selected_question_id is not None and self.discrimination_intent is None:
            raise SchemaError("a selected question requires discrimination_intent")
        if not isinstance(self.agent_would_stop, bool):
            raise SchemaError("agent_would_stop must be boolean")
        if self.agent_would_stop:
            _text(self.stop_rationale, "stop_rationale")
        evidence_ids = [item.evidence_id for item in self.evidence]
        if len(evidence_ids) != len(set(evidence_ids)):
            raise SchemaError("response contains duplicate evidence IDs")
        candidate_types = [item.candidate_type for item in self.candidate_updates]
        if len(candidate_types) != len(set(candidate_types)):
            raise SchemaError("response contains duplicate candidate updates")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AgentResponse":
        if not isinstance(value, Mapping):
            raise SchemaError("adapter response must be an object")
        raw_intent = value.get("discrimination_intent")
        intent = None if raw_intent is None else DiscriminationIntent.from_dict(raw_intent)
        raw_evidence = value.get("evidence", ())
        if raw_evidence is None or isinstance(raw_evidence, (str, bytes)):
            raise SchemaError("evidence must be a list")
        evidence = tuple(EvidenceItem.from_dict(item) for item in raw_evidence)
        raw_updates = value.get("candidate_updates", ())
        if raw_updates is None or isinstance(raw_updates, (str, bytes)):
            raise SchemaError("candidate_updates must be a list")
        updates = tuple(CandidateUpdate.from_dict(item) for item in raw_updates)
        open_discriminations: list[str] = []
        raw_open = value.get("open_discriminations", ())
        if raw_open is None or isinstance(raw_open, (str, bytes)):
            raise SchemaError("open_discriminations must be a list")
        for item in raw_open:
            if isinstance(item, Mapping):
                item = item.get("summary", item.get("question", ""))
            open_discriminations.append(_text(item, "open_discriminations"))
        return cls(
            selected_question_id=value.get("selected_question_id", value.get("next_question_id")),
            discrimination_intent=intent,
            candidate_ranking=tuple(
                value.get("candidate_ranking", value.get("ranking", ()))
            ),
            evidence=evidence,
            candidate_updates=updates,
            open_discriminations=tuple(open_discriminations),
            agent_would_stop=value.get("agent_would_stop", value.get("would_stop", False)),
            stop_rationale=value.get("stop_rationale"),
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        return {
            "selected_question_id": self.selected_question_id,
            "discrimination_intent": None
            if self.discrimination_intent is None
            else self.discrimination_intent.to_dict(include_reasoning=include_reasoning),
            "candidate_ranking": list(self.candidate_ranking),
            "evidence": [item.to_dict(include_reasoning=include_reasoning) for item in self.evidence],
            "candidate_updates": [item.to_dict(include_reasoning=include_reasoning) for item in self.candidate_updates],
            "open_discriminations": list(self.open_discriminations),
            "agent_would_stop": self.agent_would_stop,
            **(
                {"stop_rationale": self.stop_rationale}
                if include_reasoning and self.stop_rationale is not None
                else {}
            ),
        }


@dataclass
class CandidateState:
    candidate_type: str
    status: str = "active"
    tier: str = "plausible"
    support_evidence_ids: list[str] = field(default_factory=list)
    counter_evidence_ids: list[str] = field(default_factory=list)
    exclusion_reason: str | None = None
    unresolved_questions: list[str] = field(default_factory=list)
    last_updated_turn: int = 0
    score: float = 0.0
    scored_evidence_ids: list[str] = field(default_factory=list)
    scored_answer_ids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.candidate_type not in SOCIONICS_TYPES:
            raise ValidationError(f"unknown candidate type: {self.candidate_type!r}")
        if self.status not in STATUS_VALUES:
            raise ValidationError(f"invalid candidate status: {self.status!r}")
        if self.tier not in TIER_VALUES:
            raise ValidationError(f"invalid candidate tier: {self.tier!r}")
        if (
            not isinstance(self.score, (int, float))
            or isinstance(self.score, bool)
            or not math.isfinite(self.score)
        ):
            raise ValidationError("candidate score must be a finite number")
        if len(self.scored_evidence_ids) != len(set(self.scored_evidence_ids)):
            raise ValidationError("candidate scored_evidence_ids must be unique")
        if len(self.scored_answer_ids) != len(set(self.scored_answer_ids)):
            raise ValidationError("candidate scored_answer_ids must be unique")

    def clone(self) -> "CandidateState":
        return CandidateState(
            candidate_type=self.candidate_type,
            status=self.status,
            tier=self.tier,
            support_evidence_ids=list(self.support_evidence_ids),
            counter_evidence_ids=list(self.counter_evidence_ids),
            exclusion_reason=self.exclusion_reason,
            unresolved_questions=list(self.unresolved_questions),
            last_updated_turn=self.last_updated_turn,
            score=self.score,
            scored_evidence_ids=list(self.scored_evidence_ids),
            scored_answer_ids=list(self.scored_answer_ids),
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "candidate_type": self.candidate_type,
            "status": self.status,
            "tier": self.tier,
            "support_evidence_ids": list(self.support_evidence_ids),
            "counter_evidence_ids": list(self.counter_evidence_ids),
            "unresolved_questions": list(self.unresolved_questions),
            "last_updated_turn": self.last_updated_turn,
            "score": self.score,
            "scored_evidence_ids": list(self.scored_evidence_ids),
            "scored_answer_ids": list(self.scored_answer_ids),
        }
        if include_reasoning and self.exclusion_reason is not None:
            result["exclusion_reason"] = self.exclusion_reason
        return result

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "CandidateState":
        """Restore a candidate state from a checkpoint snapshot."""

        if not isinstance(value, Mapping):
            raise SchemaError("candidate state must be an object")
        return cls(
            candidate_type=value.get("candidate_type", value.get("type")),
            status=value.get("status", "active"),
            tier=value.get("tier", "plausible"),
            support_evidence_ids=list(value.get("support_evidence_ids", ())),
            counter_evidence_ids=list(value.get("counter_evidence_ids", ())),
            exclusion_reason=value.get("exclusion_reason"),
            unresolved_questions=list(value.get("unresolved_questions", ())),
            last_updated_turn=value.get("last_updated_turn", 0),
            score=value.get("score", 0.0),
            scored_evidence_ids=list(value.get("scored_evidence_ids", ())),
            scored_answer_ids=list(value.get("scored_answer_ids", ())),
        )


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    """An immutable audit record for one tool transaction.

    The record is deliberately independent of a provider SDK.  ``result`` is
    a compact, JSON-compatible snapshot used for idempotent replay; answer
    text is omitted by the tool runtime before a record is persisted.
    """

    call_id: str
    tool_name: str
    arguments: Mapping[str, Any]
    status: str = "committed"
    result: Mapping[str, Any] | None = None
    error_code: str | None = None
    error_message: str | None = None
    error_details: Mapping[str, Any] | None = None
    sequence: int = 0

    def __post_init__(self) -> None:
        _identifier(self.call_id, "tool_call.call_id")
        _identifier(self.tool_name, "tool_call.tool_name")
        if not isinstance(self.arguments, Mapping):
            raise SchemaError("tool_call.arguments must be an object")
        if self.status not in {"committed", "rejected"}:
            raise SchemaError("invalid tool_call.status")
        if self.result is not None and not isinstance(self.result, Mapping):
            raise SchemaError("tool_call.result must be an object")
        if self.error_code is not None:
            _identifier(self.error_code, "tool_call.error_code")
        if self.error_message is not None:
            _text(self.error_message, "tool_call.error_message")
        if self.error_details is not None:
            if not isinstance(self.error_details, Mapping):
                raise SchemaError("tool_call.error_details must be an object")
            # Error details are deliberately small, structured repair hints;
            # reject free-form answer/body fields at the checkpoint boundary.
            forbidden = {
                "answer",
                "answer_text",
                "body",
                "request",
                "response",
                "api_key",
                "base_url",
            }
            if any(str(key).strip().lower() in forbidden for key in self.error_details):
                raise ValidationError("tool_call.error_details contains sensitive fields")
        if not isinstance(self.sequence, int) or self.sequence < 0:
            raise SchemaError("tool_call.sequence must be a non-negative integer")

    @property
    def transaction_id(self) -> str:
        """Alias used by callers that call tool executions transactions."""

        return self.call_id

    @property
    def id(self) -> str:
        return self.call_id

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ToolCallRecord":
        if not isinstance(value, Mapping):
            raise SchemaError("tool call record must be an object")
        return cls(
            call_id=value.get("call_id", value.get("id", value.get("transaction_id"))),
            tool_name=value.get("tool_name", value.get("name")),
            arguments=dict(value.get("arguments", {})),
            status=value.get("status", "committed"),
            result=None if value.get("result") is None else dict(value.get("result")),
            error_code=value.get("error_code"),
            error_message=value.get("error_message"),
            error_details=(
                None
                if value.get("error_details") is None
                else dict(value.get("error_details"))
            ),
            sequence=value.get("sequence", 0),
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "call_id": self.call_id,
            "tool_name": self.tool_name,
            "status": self.status,
            "sequence": self.sequence,
        }
        # Tool arguments contain the Agent's free-form observations, reasons,
        # and discrimination targets.  Those values may paraphrase private
        # respondent answers, so ordinary CLI/result serialization must not
        # expose them.  Checkpoints explicitly opt into reasoning so they keep
        # the complete arguments needed for idempotent resume and audit.
        if include_reasoning:
            result["arguments"] = dict(self.arguments)
        if self.result is not None:
            result["result"] = (
                dict(self.result)
                if include_reasoning
                else _strip_reasoning(self.result)
            )
        if self.error_code is not None:
            result["error_code"] = self.error_code
        if include_reasoning and self.error_message is not None:
            result["error_message"] = self.error_message
        if self.error_details is not None:
            result["error_details"] = deepcopy(dict(self.error_details))
        return result


@dataclass(frozen=True, slots=True)
class AdapterRequest:
    """Input to a model adapter; it contains no reference label or source path."""

    run_id: str
    respondent_id: str
    protocol_version: str
    protocol_text: str
    question_bank: QuestionBank
    available_questions: tuple[Question, ...]
    known_answers: tuple[Answer, ...]
    candidate_ledger: tuple[CandidateState, ...]
    candidate_ranking: tuple[str, ...]
    evidence_ledger: tuple[EvidenceItem, ...]
    open_discriminations: tuple[str, ...]
    last_answer: Answer | None
    finalization: bool = False

    def __post_init__(self) -> None:
        _identifier(self.run_id, "run_id")
        _identifier(self.respondent_id, "respondent_id")
        _text(self.protocol_version, "protocol_version")
        _text(self.protocol_text, "protocol_text")
        known_ids = {answer.answer_id for answer in self.known_answers}
        if self.candidate_ranking:
            validate_candidate_ranking(self.candidate_ranking, require_complete=True)
        if self.last_answer is not None and self.last_answer.answer_id not in known_ids:
            raise ValidationError("last_answer must be included in known_answers")

    def to_prompt_dict(self, *, include_answer_text: bool = True) -> dict[str, Any]:
        """Serialize only the Agent-visible state.

        ``include_answer_text=False`` is useful for inspecting prompts in
        tests/logs without printing private responses.
        """

        return {
            "run_id": self.run_id,
            "respondent_id": self.respondent_id,
            "protocol_version": self.protocol_version,
            "protocol_text": self.protocol_text,
            "question_bank": [question.to_dict() for question in self.question_bank.questions],
            "available_questions": [question.to_dict() for question in self.available_questions],
            "known_answers": [answer.to_public_dict(include_text=include_answer_text) for answer in self.known_answers],
            "candidate_ledger": [candidate.to_dict() for candidate in self.candidate_ledger],
            "candidate_ranking": list(self.candidate_ranking),
            "evidence_ledger": [evidence.to_dict() for evidence in self.evidence_ledger],
            "open_discriminations": list(self.open_discriminations),
            "last_answer_id": None if self.last_answer is None else self.last_answer.answer_id,
            "finalization": self.finalization,
        }


@dataclass
class TurnRecord:
    turn_index: int
    selected_question_id: str | None
    analyzed_answer_id: str | None
    answered_question_count: int
    evidence_ids: tuple[str, ...]
    changed_candidate_types: tuple[str, ...]
    top_candidates: tuple[str, ...]
    candidate_statuses: dict[str, str]
    agent_would_stop: bool
    stop_rationale: str | None
    discrimination_intent: DiscriminationIntent | None = None
    candidate_ranking: tuple[str, ...] = ()

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "turn_index": self.turn_index,
            "selected_question_id": self.selected_question_id,
            "analyzed_answer_id": self.analyzed_answer_id,
            "answered_question_count": self.answered_question_count,
            "evidence_ids": list(self.evidence_ids),
            "changed_candidate_types": list(self.changed_candidate_types),
            "top_candidates": list(self.top_candidates),
            "candidate_statuses": dict(self.candidate_statuses),
            "agent_would_stop": self.agent_would_stop,
            "candidate_ranking": list(self.candidate_ranking),
        }
        if include_reasoning:
            result["stop_rationale"] = self.stop_rationale
            if self.discrimination_intent is not None:
                result["discrimination_intent"] = self.discrimination_intent.to_dict(include_reasoning=True)
        return result


@dataclass
class AnalysisBatchState:
    """Durable state for one question batch and its analysis checkpoint.

    A batch is deliberately keyed by the questions and the tool transaction
    that created it.  ``observed_answer_ids`` and
    ``analysis_action_call_ids`` are sets represented as ordered lists so the
    exact state can be serialized and replayed deterministically.
    """

    batch_id: str
    question_ids: tuple[str, ...]
    answer_ids: tuple[str, ...] = ()
    status: str = "pending_answers"
    observed_answer_ids: list[str] = field(default_factory=list)
    analysis_action_call_ids: list[str] = field(default_factory=list)
    created_sequence: int = 0
    analyzed_sequence: int | None = None

    def __post_init__(self) -> None:
        _identifier(self.batch_id, "analysis_batch.batch_id")
        if not isinstance(self.question_ids, (tuple, list)) or not self.question_ids:
            raise ValidationError("analysis batch must contain question IDs")
        normalized_questions = tuple(normalize_question_id(value) for value in self.question_ids)
        if len(normalized_questions) != len(set(normalized_questions)):
            raise ValidationError("analysis batch question IDs must be unique")
        self.question_ids = normalized_questions
        if not isinstance(self.answer_ids, (tuple, list)):
            raise ValidationError("analysis batch answer IDs must be a list")
        normalized_answers = tuple(_identifier(value, "analysis_batch.answer_id") for value in self.answer_ids)
        if len(normalized_answers) != len(set(normalized_answers)):
            raise ValidationError("analysis batch answer IDs must be unique")
        self.answer_ids = normalized_answers
        if self.status not in ANALYSIS_BATCH_STATUS_VALUES:
            raise ValidationError(f"invalid analysis batch status: {self.status!r}")
        if self.status != "pending_answers" and not self.answer_ids:
            raise ValidationError("answered analysis batches must contain answer IDs")
        if not isinstance(self.observed_answer_ids, list):
            raise ValidationError("analysis batch observed answer IDs must be a list")
        self.observed_answer_ids = [
            _identifier(value, "analysis_batch.observed_answer_id")
            for value in self.observed_answer_ids
        ]
        if len(self.observed_answer_ids) != len(set(self.observed_answer_ids)):
            raise ValidationError("analysis batch observed answer IDs must be unique")
        if not set(self.observed_answer_ids) <= set(self.answer_ids):
            raise ValidationError("analysis batch observations must cite current answers")
        if not isinstance(self.analysis_action_call_ids, list):
            raise ValidationError("analysis batch action IDs must be a list")
        self.analysis_action_call_ids = [
            _identifier(value, "analysis_batch.analysis_action_call_id")
            for value in self.analysis_action_call_ids
        ]
        if len(self.analysis_action_call_ids) != len(set(self.analysis_action_call_ids)):
            raise ValidationError("analysis batch analysis action IDs must be unique")
        if not isinstance(self.created_sequence, int) or self.created_sequence < 0:
            raise ValidationError("analysis batch created sequence must be non-negative")
        if self.analyzed_sequence is not None and (
            not isinstance(self.analyzed_sequence, int) or self.analyzed_sequence < self.created_sequence
        ):
            raise ValidationError("analysis batch analyzed sequence is invalid")
        if self.status == "analyzed":
            if set(self.observed_answer_ids) != set(self.answer_ids):
                raise ValidationError("analyzed batch must cover every answer")
            if not self.analysis_action_call_ids:
                raise ValidationError("analyzed batch requires an analysis action")
            if self.analyzed_sequence is None:
                raise ValidationError("analyzed batch requires analyzed sequence")

    @property
    def pending_answer_ids(self) -> tuple[str, ...]:
        """Answer IDs in this batch that have not yet been observed."""

        return tuple(answer_id for answer_id in self.answer_ids if answer_id not in self.observed_answer_ids)

    @property
    def is_observed(self) -> bool:
        return bool(self.answer_ids) and not self.pending_answer_ids

    @property
    def is_analyzed(self) -> bool:
        return self.status == "analyzed"

    def clone(self) -> "AnalysisBatchState":
        return AnalysisBatchState.from_dict(self.to_dict())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AnalysisBatchState":
        if not isinstance(value, Mapping):
            raise SchemaError("analysis batch must be an object")
        return cls(
            batch_id=value.get("batch_id", value.get("id")),
            question_ids=tuple(value.get("question_ids", ())),
            answer_ids=tuple(value.get("answer_ids", ())),
            status=value.get("status", "pending_answers"),
            observed_answer_ids=list(value.get("observed_answer_ids", ())),
            analysis_action_call_ids=list(value.get("analysis_action_call_ids", ())),
            created_sequence=value.get("created_sequence", 0),
            analyzed_sequence=value.get("analyzed_sequence"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "question_ids": list(self.question_ids),
            "answer_ids": list(self.answer_ids),
            "status": self.status,
            "observed_answer_ids": list(self.observed_answer_ids),
            "analysis_action_call_ids": list(self.analysis_action_call_ids),
            "created_sequence": self.created_sequence,
            "analyzed_sequence": self.analyzed_sequence,
        }


@dataclass
class AssessmentTurnState:
    """Durable state for exactly one question/answer decision turn.

    Unlike :class:`AnalysisBatchState`, a turn can never contain more than
    one question or answer.  ``answer_id`` is absent only while a live
    respondent is still answering.  ``decision_attempts`` counts rejected
    decision submissions as well as the eventual accepted submission and is
    persisted so a process restart cannot reset the repair budget.
    """

    turn_id: str
    question_id: str
    answer_id: str | None = None
    status: str = "awaiting_answer"
    evidence_ids: list[str] = field(default_factory=list)
    decision_call_id: str | None = None
    next_question_id: str | None = None
    created_sequence: int = 0
    decided_sequence: int | None = None
    decision_attempts: int = 0

    def __post_init__(self) -> None:
        _identifier(self.turn_id, "assessment_turn.turn_id")
        self.question_id = normalize_question_id(self.question_id)
        if self.answer_id is not None:
            _identifier(self.answer_id, "assessment_turn.answer_id")
        if self.status not in ASSESSMENT_TURN_STATUS_VALUES:
            raise ValidationError(f"invalid assessment turn status: {self.status!r}")
        if self.status in {"pending_decision", "decided"} and self.answer_id is None:
            raise ValidationError("answered assessment turn requires answer_id")
        if self.status == "awaiting_answer" and self.answer_id is not None:
            raise ValidationError("awaiting assessment turn cannot have answer_id")
        if not isinstance(self.evidence_ids, list):
            raise ValidationError("assessment turn evidence IDs must be a list")
        self.evidence_ids = [_identifier(value, "assessment_turn.evidence_id") for value in self.evidence_ids]
        if len(self.evidence_ids) != len(set(self.evidence_ids)):
            raise ValidationError("assessment turn evidence IDs must be unique")
        if self.decision_call_id is not None:
            _identifier(self.decision_call_id, "assessment_turn.decision_call_id")
        if self.next_question_id is not None:
            self.next_question_id = normalize_question_id(self.next_question_id)
        if not isinstance(self.created_sequence, int) or self.created_sequence < 0:
            raise ValidationError("assessment turn created sequence must be non-negative")
        if self.decided_sequence is not None and (
            not isinstance(self.decided_sequence, int)
            or self.decided_sequence < self.created_sequence
        ):
            raise ValidationError("assessment turn decided sequence is invalid")
        if self.status == "decided" and self.decided_sequence is None:
            raise ValidationError("decided assessment turn requires decided sequence")
        if self.status == "decided" and self.decision_call_id is None:
            raise ValidationError("decided assessment turn requires decision_call_id")
        if (
            not isinstance(self.decision_attempts, int)
            or isinstance(self.decision_attempts, bool)
            or self.decision_attempts < 0
        ):
            raise ValidationError("assessment turn decision attempts must be non-negative")

    @property
    def is_waiting_for_answer(self) -> bool:
        return self.status == "awaiting_answer"

    @property
    def is_pending_decision(self) -> bool:
        return self.status == "pending_decision"

    @property
    def is_decided(self) -> bool:
        return self.status == "decided"

    # A few callers use the shorter spelling while reading the durable state.
    @property
    def answer_ids(self) -> tuple[str, ...]:
        return () if self.answer_id is None else (self.answer_id,)

    def clone(self) -> "AssessmentTurnState":
        return AssessmentTurnState.from_dict(self.to_dict())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AssessmentTurnState":
        if not isinstance(value, Mapping):
            raise SchemaError("assessment turn must be an object")
        return cls(
            turn_id=value.get("turn_id", value.get("id")),
            question_id=value.get("question_id"),
            answer_id=value.get("answer_id"),
            status=value.get("status", "awaiting_answer"),
            evidence_ids=list(value.get("evidence_ids", ())),
            decision_call_id=value.get("decision_call_id"),
            next_question_id=value.get("next_question_id"),
            created_sequence=value.get("created_sequence", 0),
            decided_sequence=value.get("decided_sequence"),
            decision_attempts=value.get("decision_attempts", 0),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "question_id": self.question_id,
            "answer_id": self.answer_id,
            "status": self.status,
            "evidence_ids": list(self.evidence_ids),
            "decision_call_id": self.decision_call_id,
            "next_question_id": self.next_question_id,
            "created_sequence": self.created_sequence,
            "decided_sequence": self.decided_sequence,
            "decision_attempts": self.decision_attempts,
        }


@dataclass(frozen=True, slots=True, eq=False)
class ScoreApplication:
    """Validated durable record for one non-zero score application."""

    application_id: str
    candidate_type: str
    score_delta: int
    answer_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    batch_id: str
    tool_call_id: str
    committed_sequence: int
    score_before: float
    score_after: float
    reason: str

    def __post_init__(self) -> None:
        _identifier(self.application_id, "score_application.application_id")
        if self.candidate_type not in SOCIONICS_TYPES:
            raise ValidationError("score application candidate type is unknown")
        if (
            not isinstance(self.score_delta, int)
            or isinstance(self.score_delta, bool)
            or self.score_delta not in SCORE_DELTA_VALUES
            or self.score_delta == 0
        ):
            raise ValidationError("score application delta must be a non-zero allowed value")
        if not isinstance(self.answer_ids, (tuple, list)) or not self.answer_ids:
            raise ValidationError("score application requires answer IDs")
        if not isinstance(self.evidence_ids, (tuple, list)) or not self.evidence_ids:
            raise ValidationError("score application requires evidence IDs")
        answer_ids = tuple(_identifier(value, "score_application.answer_id") for value in self.answer_ids)
        evidence_ids = tuple(_identifier(value, "score_application.evidence_id") for value in self.evidence_ids)
        if len(answer_ids) != len(set(answer_ids)):
            raise ValidationError("score application answer IDs must be unique")
        if len(evidence_ids) != len(set(evidence_ids)):
            raise ValidationError("score application evidence IDs must be unique")
        object.__setattr__(self, "answer_ids", answer_ids)
        object.__setattr__(self, "evidence_ids", evidence_ids)
        _identifier(self.batch_id, "score_application.batch_id")
        _identifier(self.tool_call_id, "score_application.tool_call_id")
        if not isinstance(self.committed_sequence, int) or self.committed_sequence < 1:
            raise ValidationError("score application committed sequence is invalid")
        for name in ("score_before", "score_after"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
                raise ValidationError(f"score application {name} must be finite")
        if not math.isclose(self.score_after, self.score_before + self.score_delta, rel_tol=0.0, abs_tol=1e-9):
            raise ValidationError("score application score transition is inconsistent")
        _text(self.reason, "score_application.reason")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ScoreApplication":
        if not isinstance(value, Mapping):
            raise SchemaError("score application must be an object")
        return cls(
            application_id=value.get("application_id", value.get("id")),
            candidate_type=value.get("candidate_type", value.get("type")),
            score_delta=value.get("score_delta"),
            answer_ids=tuple(value.get("answer_ids", ())),
            evidence_ids=tuple(value.get("evidence_ids", ())),
            batch_id=value.get("batch_id"),
            tool_call_id=value.get("tool_call_id", value.get("call_id")),
            committed_sequence=value.get("committed_sequence", value.get("sequence", 0)),
            score_before=value.get("score_before"),
            score_after=value.get("score_after"),
            reason=value.get("reason"),
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result = {
            "application_id": self.application_id,
            "candidate_type": self.candidate_type,
            "score_delta": self.score_delta,
            "answer_ids": list(self.answer_ids),
            "evidence_ids": list(self.evidence_ids),
            "batch_id": self.batch_id,
            "tool_call_id": self.tool_call_id,
            "committed_sequence": self.committed_sequence,
            "score_before": self.score_before,
            "score_after": self.score_after,
        }
        if include_reasoning:
            result["reason"] = self.reason
        return result

    def __getitem__(self, key: str) -> Any:
        return self.to_dict(include_reasoning=True)[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict(include_reasoning=True).get(key, default)

    @property
    def turn_id(self) -> str:
        """Single-turn spelling for the legacy batch identity field."""

        return self.batch_id

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, ScoreApplication):
            return self.to_dict(include_reasoning=True) == other.to_dict(include_reasoning=True)
        if isinstance(other, Mapping):
            return self.to_dict(include_reasoning=True) == dict(other)
        return NotImplemented


@dataclass(frozen=True, slots=True, eq=False)
class ConvergenceSnapshot:
    """Validated workflow-derived convergence event for one analyzed batch."""

    convergence_id: str
    batch_id: str
    answered_question_count: int
    leader_type: str | None
    leader_score: float
    runner_up_score: float | None
    margin: float | None
    tied_leaders: tuple[str, ...]
    stable_leader_batches: int
    ranking_aligned: bool | None
    threshold_reached: bool
    blockers: tuple[str, ...]

    def __post_init__(self) -> None:
        _identifier(self.convergence_id, "convergence.convergence_id")
        _identifier(self.batch_id, "convergence.batch_id")
        if not isinstance(self.answered_question_count, int) or self.answered_question_count < 0:
            raise ValidationError("convergence answered question count is invalid")
        if self.leader_type is not None and self.leader_type not in SOCIONICS_TYPES:
            raise ValidationError("convergence leader type is unknown")
        if not isinstance(self.leader_score, (int, float)) or isinstance(self.leader_score, bool) or not math.isfinite(self.leader_score):
            raise ValidationError("convergence leader score must be finite")
        if self.runner_up_score is not None and (
            not isinstance(self.runner_up_score, (int, float))
            or isinstance(self.runner_up_score, bool)
            or not math.isfinite(self.runner_up_score)
        ):
            raise ValidationError("convergence runner-up score must be finite")
        if self.margin is not None and (
            not isinstance(self.margin, (int, float))
            or isinstance(self.margin, bool)
            or not math.isfinite(self.margin)
            or self.margin < 0
        ):
            raise ValidationError("convergence margin is invalid")
        tied = tuple(self.tied_leaders)
        if any(candidate not in SOCIONICS_TYPES for candidate in tied):
            raise ValidationError("convergence tied leader is unknown")
        if len(tied) != len(set(tied)):
            raise ValidationError("convergence tied leaders must be unique")
        object.__setattr__(self, "tied_leaders", tied)
        if len(tied) > 1 and self.leader_type is not None:
            raise ValidationError("convergence tie cannot have a unique leader")
        if len(tied) > 1:
            if (
                self.runner_up_score is None
                or not math.isclose(self.runner_up_score, self.leader_score, rel_tol=0.0, abs_tol=1e-9)
                or self.margin is None
                or not math.isclose(self.margin, 0.0, abs_tol=1e-9)
            ):
                raise ValidationError("convergence tie must have zero margin and an equal runner-up score")
        elif self.leader_type is not None and self.runner_up_score is not None:
            expected_margin = self.leader_score - self.runner_up_score
            if self.margin is None or not math.isclose(self.margin, expected_margin, rel_tol=0.0, abs_tol=1e-9):
                raise ValidationError("convergence margin does not match scores")
        if not isinstance(self.stable_leader_batches, int) or self.stable_leader_batches < 0:
            raise ValidationError("convergence stable leader batches is invalid")
        if self.ranking_aligned is not None and not isinstance(self.ranking_aligned, bool):
            raise ValidationError("convergence ranking_aligned must be boolean or null")
        if not isinstance(self.threshold_reached, bool):
            raise ValidationError("convergence threshold_reached must be boolean")
        if self.threshold_reached and self.leader_type is None:
            raise ValidationError("threshold convergence requires a unique leader")
        blockers = tuple(_identifier(value, "convergence.blocker") for value in self.blockers)
        if self.threshold_reached and blockers:
            raise ValidationError("threshold convergence cannot contain blockers")
        if not self.threshold_reached and not blockers:
            raise ValidationError("non-converged snapshot must explain its blockers")
        object.__setattr__(self, "blockers", blockers)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ConvergenceSnapshot":
        if not isinstance(value, Mapping):
            raise SchemaError("convergence snapshot must be an object")
        return cls(
            convergence_id=value.get("convergence_id", value.get("id")),
            batch_id=value.get("batch_id"),
            answered_question_count=value.get("answered_question_count", 0),
            leader_type=value.get("leader_type"),
            leader_score=value.get("leader_score", 0.0),
            runner_up_score=value.get("runner_up_score"),
            margin=value.get("margin"),
            tied_leaders=tuple(value.get("tied_leaders", ())),
            # ``stable_leader_turns`` is the single-turn spelling.  Keep the
            # legacy batch key as the fallback so old checkpoints remain
            # readable and round-trippable.
            stable_leader_batches=value.get(
                "stable_leader_turns",
                value.get("stable_leader_batches", 0),
            ),
            ranking_aligned=value.get("ranking_aligned"),
            threshold_reached=value.get("threshold_reached", False),
            blockers=tuple(value.get("blockers", ())),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "convergence_id": self.convergence_id,
            "batch_id": self.batch_id,
            "answered_question_count": self.answered_question_count,
            "leader_type": self.leader_type,
            "leader_score": self.leader_score,
            "runner_up_score": self.runner_up_score,
            "margin": self.margin,
            "tied_leaders": list(self.tied_leaders),
            "stable_leader_batches": self.stable_leader_batches,
            # Additive alias for the one-question protocol.  Legacy readers
            # continue to consume ``stable_leader_batches``; new projections
            # can use the turn vocabulary without changing the value object.
            "stable_leader_turns": self.stable_leader_batches,
            "ranking_aligned": self.ranking_aligned,
            "threshold_reached": self.threshold_reached,
            "blockers": list(self.blockers),
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self.to_dict().get(key, default)

    @property
    def turn_id(self) -> str:
        """Single-turn spelling for the legacy batch identity field."""

        return self.batch_id

    @property
    def stable_leader_turns(self) -> int:
        """Continuous-turn alias retained alongside the old batch field."""

        return self.stable_leader_batches

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, ConvergenceSnapshot):
            return self.to_dict() == other.to_dict()
        if isinstance(other, Mapping):
            return self.to_dict() == dict(other)
        return NotImplemented


@dataclass
class RunState:
    run_id: str
    protocol_version: str
    model_version: str
    mode: str
    question_budget: int
    synthetic: bool = False
    answered_question_ids: list[str] = field(default_factory=list)
    answered_answer_ids: list[str] = field(default_factory=list)
    candidate_ledger: dict[str, CandidateState] = field(default_factory=dict)
    # Empty before the first model response; thereafter every response must
    # provide the complete explicit order.  It is never inferred from status,
    # tier, dict insertion order, or SOCIONICS_TYPES.
    candidate_ranking: list[str] = field(default_factory=list)
    evidence_ledger: dict[str, EvidenceItem] = field(default_factory=dict)
    open_discriminations: list[str] = field(default_factory=list)
    revision_history: list[dict[str, Any]] = field(default_factory=list)
    stability_counter: int = 0
    agent_would_stop: bool = False
    agent_stop_rationale: str | None = None
    first_would_stop_question_count: int | None = None
    stop_reason: str | None = None
    # Fields below are used by the tool-calling runtime.  They are defaulted
    # so serialized states produced by the legacy controller remain readable.
    phase: str = "selecting_seed"
    pending_question_ids: list[str] = field(default_factory=list)
    asked_question_ids: list[str] = field(default_factory=list)
    ranking_rationale: str | None = None
    checkpoint_history: list[str] = field(default_factory=list)
    tool_call_log: list[ToolCallRecord] = field(default_factory=list)
    # Safe provider-attempt metadata.  Request/response bodies, keys and base
    # URLs are intentionally never retained here.
    provider_telemetry: list[dict[str, Any]] = field(default_factory=list)
    # Tool-loop checkpoints bind the workflow state to one anonymous
    # respondent and one exact frozen question bank.  These remain optional so
    # legacy whole-response RunState snapshots stay readable.
    respondent_id: str | None = None
    question_bank_version: str | None = None
    question_bank_digest: str | None = None
    runtime_policy_digest: str | None = None
    # The digest above is kept for compatibility with the first runtime
    # checkpoint shape.  These explicit semantic fields make a checkpoint
    # self-describing: a resume can tell which policy, policy version, batch
    # configuration and tool schema produced it before comparing digests.
    runtime_policy_name: str | None = None
    runtime_policy_version: str | None = None
    runtime_policy_config: dict[str, Any] = field(default_factory=dict)
    tool_schema_digest: str | None = None
    # ``current_batch`` is the durable proof that the latest exposed answers
    # have (or have not) been analyzed.  ``batch_history`` retains completed
    # batches for audit/recovery; it is intentionally small and contains IDs,
    # not answer text.
    current_batch: AnalysisBatchState | None = None
    batch_history: list[AnalysisBatchState] = field(default_factory=list)
    current_batch_answer_ids: list[str] = field(default_factory=list)
    current_batch_observed: bool = False
    current_batch_analyzed: bool = False
    # Single-turn protocol state is deliberately separate from the legacy
    # batch fields above.  A run must never advance both representations.
    current_turn: AssessmentTurnState | None = None
    turn_history: list[AssessmentTurnState] = field(default_factory=list)
    # Scoring-policy state is append-only and optional for legacy/base runs.
    # These are validated value objects rather than untrusted checkpoint maps.
    score_application_history: list[ScoreApplication] = field(default_factory=list)
    convergence_history: list[ConvergenceSnapshot] = field(default_factory=list)
    first_convergence: ConvergenceSnapshot | None = None
    # ThresholdStop's question boundary is a durable one-way latch.  It is
    # allowed to reach ``completed`` after finalization, but cannot reopen
    # questioning when ranking/finalization needs correction.
    threshold_stop_latched: bool = False
    # The score layer may converge before a later verifier passes.  Preserve
    # the turn that actually closed questioning instead of overloading
    # ``first_convergence`` with final-gate semantics.
    final_convergence_turn_id: str | None = None
    # Quadra verification is a separate, opt-in mechanism layer.  Signals are
    # answer-scoped and contain no raw answer text; the assessment is a safe
    # projection used by policy and adapters.
    quadra_signal_ledger: dict[str, dict[str, Any]] = field(default_factory=dict)
    quadra_assessment: dict[str, Any] | None = None
    quadra_conflict_history: list[dict[str, Any]] = field(default_factory=list)
    # Information-theory evidence is intentionally separate from Quadra and
    # candidate scoring so each mechanism can evolve independently.
    information_signal_ledger: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Shadow observations are deliberately not EvidenceItem values.  They
    # carry no candidate/effect/score semantics and are persisted separately.
    information_observation_ledger: dict[str, InformationObservation] = field(default_factory=dict)
    information_assessment: dict[str, Any] | None = None
    information_answer_streak: int = 0
    # Model-reported information quality is audit/routing input only.  It is
    # kept separately from element signals so it cannot become type evidence.
    information_judgment_history: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        _identifier(self.run_id, "run_id")
        _text(self.protocol_version, "protocol_version")
        _text(self.model_version, "model_version")
        _text(self.mode, "mode")
        if not isinstance(self.synthetic, bool):
            raise ValidationError("run state synthetic flag must be boolean")
        if self.respondent_id is not None:
            _identifier(self.respondent_id, "respondent_id")
        if self.question_bank_version is not None:
            _text(self.question_bank_version, "question_bank_version")
        if self.question_bank_digest is not None:
            _identifier(self.question_bank_digest, "question_bank_digest")
        if self.runtime_policy_digest is not None:
            _identifier(self.runtime_policy_digest, "runtime_policy_digest")
        if self.runtime_policy_name is not None:
            _identifier(self.runtime_policy_name, "runtime_policy_name")
        if self.runtime_policy_version is not None:
            _text(self.runtime_policy_version, "runtime_policy_version")
        if not isinstance(self.runtime_policy_config, dict):
            raise ValidationError("runtime_policy_config must be an object")
        if self.tool_schema_digest is not None:
            _identifier(self.tool_schema_digest, "tool_schema_digest")
        if self.phase not in RUN_PHASE_VALUES:
            raise ValidationError(f"invalid run phase: {self.phase!r}")
        if not isinstance(self.question_budget, int) or self.question_budget != 24:
            raise ValidationError("A1-skeleton uses a fixed 24-question budget")
        for attribute in ("answered_question_ids", "pending_question_ids", "asked_question_ids"):
            values = getattr(self, attribute)
            if not isinstance(values, list):
                raise ValidationError(f"{attribute} must be a list")
            canonical = [normalize_question_id(value) for value in values]
            if len(canonical) != len(set(canonical)):
                raise ValidationError(f"{attribute} must contain unique question IDs")
            setattr(self, attribute, canonical)
        if set(self.pending_question_ids) & set(self.answered_question_ids):
            raise ValidationError("pending and answered questions must not overlap")
        if not set(self.pending_question_ids) <= set(self.asked_question_ids):
            raise ValidationError("pending questions must have been asked")
        if not set(self.answered_question_ids) <= set(self.asked_question_ids):
            raise ValidationError("answered questions must have been asked")
        if not isinstance(self.answered_answer_ids, list):
            raise ValidationError("answered_answer_ids must be a list")
        if len(self.answered_answer_ids) != len(set(self.answered_answer_ids)):
            raise ValidationError("answered_answer_ids must be unique")
        if len(self.answered_answer_ids) != len(self.answered_question_ids):
            raise ValidationError("answered answer IDs must align with answered question IDs")
        if self.current_batch is not None and not isinstance(self.current_batch, AnalysisBatchState):
            raise ValidationError("current_batch must be an AnalysisBatchState or null")
        if not isinstance(self.batch_history, list):
            raise ValidationError("batch_history must be a list")
        if any(not isinstance(batch, AnalysisBatchState) for batch in self.batch_history):
            raise ValidationError("batch_history must contain AnalysisBatchState values")
        batch_ids = [batch.batch_id for batch in self.batch_history]
        if self.current_batch is not None:
            if self.current_batch.batch_id in batch_ids:
                raise ValidationError("current_batch must not duplicate batch_history")
            batch_ids.append(self.current_batch.batch_id)
        if len(batch_ids) != len(set(batch_ids)):
            raise ValidationError("batch IDs must be unique within a run")
        for batch in self.batch_history:
            if batch.status != "analyzed":
                raise ValidationError("batch_history may contain only analyzed batches")
            if not set(batch.question_ids) <= set(self.asked_question_ids):
                raise ValidationError("batch history questions must have been asked")
        if self.current_batch is not None:
            if not set(self.current_batch.question_ids) <= set(self.asked_question_ids):
                raise ValidationError("current batch questions must have been asked")
            if not set(self.current_batch.answer_ids) <= set(self.answered_answer_ids):
                raise ValidationError("current batch answers must be visible answered IDs")
            expected_batch_answer_ids = list(self.current_batch.answer_ids)
            # Keep the old flags/list coherent for callers that still consume
            # them while making the structured batch the source of truth.
            self.current_batch_answer_ids = expected_batch_answer_ids
            self.current_batch_observed = self.current_batch.is_observed
            self.current_batch_analyzed = self.current_batch.is_analyzed
        if not isinstance(self.current_batch_answer_ids, list):
            raise ValidationError("current_batch_answer_ids must be a list")
        if len(self.current_batch_answer_ids) != len(set(self.current_batch_answer_ids)):
            raise ValidationError("current_batch_answer_ids must be unique")
        if not set(self.current_batch_answer_ids) <= set(self.answered_answer_ids):
            raise ValidationError("current batch answers must be visible answered IDs")
        if not isinstance(self.current_batch_observed, bool) or not isinstance(self.current_batch_analyzed, bool):
            raise ValidationError("current batch analysis flags must be boolean")
        if self.current_batch_analyzed and not self.current_batch_observed:
            raise ValidationError("a current batch cannot be analyzed before it is observed")
        if self.current_turn is not None and not isinstance(self.current_turn, AssessmentTurnState):
            raise ValidationError("current_turn must be an AssessmentTurnState or null")
        if not isinstance(self.turn_history, list):
            raise ValidationError("turn_history must be a list")
        if any(not isinstance(turn, AssessmentTurnState) for turn in self.turn_history):
            raise ValidationError("turn_history must contain AssessmentTurnState values")
        turn_ids = [turn.turn_id for turn in self.turn_history]
        if self.current_turn is not None:
            if self.current_turn.turn_id in turn_ids:
                raise ValidationError("current_turn must not duplicate turn_history")
            turn_ids.append(self.current_turn.turn_id)
        if len(turn_ids) != len(set(turn_ids)):
            raise ValidationError("turn IDs must be unique within a run")
        if any(turn.status != "decided" for turn in self.turn_history):
            raise ValidationError("turn_history may contain only decided turns")
        for turn in self.turn_history:
            if turn.question_id not in self.asked_question_ids:
                raise ValidationError("turn history question must have been asked")
            if turn.answer_id is None or turn.answer_id not in self.answered_answer_ids:
                raise ValidationError("decided turn answer must be visible")
        if self.current_turn is not None:
            if self.current_turn.question_id not in self.asked_question_ids:
                raise ValidationError("current turn question must have been asked")
            if self.current_turn.answer_id is not None and self.current_turn.answer_id not in self.answered_answer_ids:
                raise ValidationError("current turn answer must be visible")
            if self.current_turn.status == "awaiting_answer":
                if self.current_turn.question_id not in self.pending_question_ids:
                    raise ValidationError("awaiting turn must be the pending question")
            elif self.current_turn.status == "pending_decision":
                if self.current_turn.question_id not in self.answered_question_ids:
                    raise ValidationError("pending decision turn must have an answered question")
                if self.pending_question_ids:
                    raise ValidationError("pending decision turn cannot have pending questions")
            elif self.current_turn.status == "decided":
                raise ValidationError("current_turn cannot remain decided")
        if self.protocol_version == SINGLE_TURN_TOOL_PROTOCOL_VERSION:
            if self.current_batch is not None or self.batch_history or self.current_batch_answer_ids:
                raise ValidationError("single-turn checkpoints cannot contain batch state")
            if self.current_batch_observed or self.current_batch_analyzed:
                raise ValidationError("single-turn checkpoints cannot contain batch analysis flags")
            # The phase and current-turn status form one durable state
            # machine.  ``failed`` is intentionally exempt so a recoverable
            # provider/checkpoint/repair failure can retain the same turn and
            # answer for an explicit resume.
            if self.phase != "failed":
                if self.current_turn is None and self.phase in {"awaiting_answers", "analyzing"}:
                    raise ValidationError("single-turn awaiting/analyzing phases require current_turn")
                if self.current_turn is not None:
                    if self.current_turn.status == "awaiting_answer" and self.phase != "awaiting_answers":
                        raise ValidationError("awaiting single turn requires awaiting_answers phase")
                    if self.current_turn.status == "pending_decision" and self.phase != "analyzing":
                        raise ValidationError("pending single turn requires analyzing phase")
        if not isinstance(self.threshold_stop_latched, bool):
            raise ValidationError("threshold_stop_latched must be boolean")
        if self.final_convergence_turn_id is not None:
            _identifier(self.final_convergence_turn_id, "final_convergence_turn_id")
            if not self.threshold_stop_latched:
                raise ValidationError("final_convergence_turn_id requires threshold_stop_latched")
        if not isinstance(self.quadra_signal_ledger, dict):
            raise ValidationError("quadra_signal_ledger must be an object")
        for signal_id, signal in self.quadra_signal_ledger.items():
            if not isinstance(signal_id, str) or not signal_id.strip() or not isinstance(signal, Mapping):
                raise ValidationError("quadra signal ledger entries must be objects")
        if self.quadra_assessment is not None and not isinstance(self.quadra_assessment, Mapping):
            raise ValidationError("quadra_assessment must be an object or null")
        if not isinstance(self.quadra_conflict_history, list):
            raise ValidationError("quadra_conflict_history must be a list")
        if any(not isinstance(item, Mapping) for item in self.quadra_conflict_history):
            raise ValidationError("quadra_conflict_history entries must be objects")
        if not isinstance(self.information_signal_ledger, dict):
            raise ValidationError("information_signal_ledger must be an object")
        if any(not isinstance(item, Mapping) for item in self.information_signal_ledger.values()):
            raise ValidationError("information signal ledger entries must be objects")
        if not isinstance(self.information_observation_ledger, dict):
            raise ValidationError("information_observation_ledger must be an object")
        observations: dict[str, InformationObservation] = {}
        for key, item in self.information_observation_ledger.items():
            observation = item if isinstance(item, InformationObservation) else InformationObservation.from_dict(item)
            if str(key) != observation.observation_id:
                raise ValidationError("information observation ledger key does not match observation_id")
            observations[observation.observation_id] = observation
        self.information_observation_ledger = observations
        if self.information_assessment is not None and not isinstance(self.information_assessment, Mapping):
            raise ValidationError("information_assessment must be an object or null")
        if not isinstance(self.information_answer_streak, int) or self.information_answer_streak < 0:
            raise ValidationError("information_answer_streak must be a non-negative integer")
        if not isinstance(self.information_judgment_history, list):
            raise ValidationError("information_judgment_history must be a list")
        if any(not isinstance(item, Mapping) for item in self.information_judgment_history):
            raise ValidationError("information_judgment_history items must be objects")

        if not isinstance(self.score_application_history, list):
            raise ValidationError("score_application_history must be a list")
        applications: list[ScoreApplication] = []
        for item in self.score_application_history:
            if isinstance(item, ScoreApplication):
                applications.append(item)
            elif isinstance(item, Mapping):
                applications.append(ScoreApplication.from_dict(item))
            else:
                raise SchemaError("score application must be an object")
        self.score_application_history = applications
        application_ids = [item.application_id for item in applications]
        if len(application_ids) != len(set(application_ids)):
            raise ValidationError("score application IDs must be unique")

        if not isinstance(self.convergence_history, list):
            raise ValidationError("convergence_history must be a list")
        snapshots: list[ConvergenceSnapshot] = []
        for item in self.convergence_history:
            if isinstance(item, ConvergenceSnapshot):
                snapshots.append(item)
            elif isinstance(item, Mapping):
                snapshots.append(ConvergenceSnapshot.from_dict(item))
            else:
                raise SchemaError("convergence snapshot must be an object")
        self.convergence_history = snapshots
        convergence_ids = [item.convergence_id for item in snapshots]
        if len(convergence_ids) != len(set(convergence_ids)):
            raise ValidationError("convergence IDs must be unique")
        convergence_batch_ids = [item.batch_id for item in snapshots]
        if len(convergence_batch_ids) != len(set(convergence_batch_ids)):
            raise ValidationError("convergence batch IDs must be unique")
        if self.first_convergence is not None:
            if isinstance(self.first_convergence, Mapping):
                self.first_convergence = ConvergenceSnapshot.from_dict(self.first_convergence)
            elif not isinstance(self.first_convergence, ConvergenceSnapshot):
                raise SchemaError("first_convergence must be a convergence snapshot or null")

        known_batch_ids = set(batch_ids)
        known_turn_ids = set(turn_ids)
        if (
            self.final_convergence_turn_id is not None
            and self.final_convergence_turn_id not in known_turn_ids
        ):
            raise ValidationError("final_convergence_turn_id references an unknown turn")
        for snapshot in snapshots:
            if snapshot.batch_id not in known_batch_ids and snapshot.batch_id not in known_turn_ids:
                raise ValidationError("convergence snapshot references an unknown batch or turn")
        threshold_snapshots = [snapshot for snapshot in snapshots if snapshot.threshold_reached]
        if threshold_snapshots:
            if self.first_convergence is None:
                raise ValidationError("first_convergence is required when convergence was reached")
            if self.first_convergence != threshold_snapshots[0]:
                raise ValidationError("first_convergence must reference the first threshold snapshot")
        elif self.first_convergence is not None:
            raise ValidationError("first_convergence must be null when no threshold snapshot exists")

        applications_by_candidate: dict[str, list[ScoreApplication]] = {}
        for application in applications:
            if application.batch_id not in known_batch_ids and application.batch_id not in known_turn_ids:
                raise ValidationError("score application references an unknown batch or turn")
            if application.candidate_type not in self.candidate_ledger:
                raise ValidationError("score application references an unknown candidate")
            if any(answer_id not in self.answered_answer_ids for answer_id in application.answer_ids):
                raise ValidationError("score application references an unavailable answer")
            if any(evidence_id not in self.evidence_ledger for evidence_id in application.evidence_ids):
                raise ValidationError("score application references unknown evidence")
            expected_answer_ids = {
                self.evidence_ledger[evidence_id].answer_id
                for evidence_id in application.evidence_ids
            }
            if set(application.answer_ids) != expected_answer_ids:
                raise ValidationError("score application answer/evidence IDs are inconsistent")
            applications_by_candidate.setdefault(application.candidate_type, []).append(application)

        # Every scored candidate answer is represented by exactly one durable
        # application.  This catches truncated/duplicated checkpoint writes
        # as well as candidate totals that no longer match the append-only log.
        scoring_state = (
            self.protocol_version in {SCORING_TOOL_PROTOCOL_VERSION, SINGLE_TURN_TOOL_PROTOCOL_VERSION}
            or self.runtime_policy_config.get("scoring_enabled") is True
            or self.runtime_policy_name in {
                "scored_full_replay",
                "threshold_stop",
                "single_turn_scored_full_replay",
                "single_turn_threshold_stop",
            }
        )
        for candidate_type, candidate in self.candidate_ledger.items():
            candidate_apps = sorted(
                applications_by_candidate.get(candidate_type, ()),
                key=lambda item: (item.committed_sequence, item.application_id),
            )
            expected_answer_ids: set[str] = set()
            expected_evidence_ids: set[str] = set()
            seen_answers: set[str] = set()
            running_score = 0.0
            for application in candidate_apps:
                if seen_answers.intersection(application.answer_ids):
                    raise ValidationError("candidate has multiple score applications for one answer")
                seen_answers.update(application.answer_ids)
                expected_answer_ids.update(application.answer_ids)
                expected_evidence_ids.update(application.evidence_ids)
                if not math.isclose(application.score_before, running_score, rel_tol=0.0, abs_tol=1e-9):
                    raise ValidationError("candidate score history has an inconsistent score_before")
                running_score = application.score_after
            if set(candidate.scored_answer_ids) != expected_answer_ids:
                raise ValidationError("candidate scored_answer_ids do not match score history")
            if set(candidate.scored_evidence_ids) != expected_evidence_ids:
                raise ValidationError("candidate scored_evidence_ids do not match score history")
            if scoring_state and not math.isclose(candidate.score, running_score, rel_tol=0.0, abs_tol=1e-9):
                raise ValidationError("candidate score does not match score history")
            if len(candidate.scored_answer_ids) != len(set(candidate.scored_answer_ids)):
                raise ValidationError("candidate scored_answer_ids must be unique")
            if len(candidate.scored_evidence_ids) != len(set(candidate.scored_evidence_ids)):
                raise ValidationError("candidate scored_evidence_ids must be unique")
        if set(self.candidate_ledger) != set(SOCIONICS_TYPES):
            raise ValidationError("candidate ledger must retain all 16 types")
        if self.candidate_ranking:
            validate_candidate_ranking(self.candidate_ranking, require_complete=False)
        if self.first_would_stop_question_count is not None and (
            not isinstance(self.first_would_stop_question_count, int)
            or self.first_would_stop_question_count < 0
        ):
            raise ValidationError("first_would_stop_question_count must be non-negative")
        if self.ranking_rationale is not None:
            _text(self.ranking_rationale, "ranking_rationale")
        if not isinstance(self.checkpoint_history, list):
            raise ValidationError("checkpoint_history must be a list")
        if len(self.checkpoint_history) != len(set(self.checkpoint_history)):
            raise ValidationError("checkpoint_history must contain unique IDs")
        if not isinstance(self.tool_call_log, list):
            raise ValidationError("tool_call_log must be a list")
        call_ids = [record.call_id for record in self.tool_call_log]
        if len(call_ids) != len(set(call_ids)):
            raise ValidationError("tool_call_log must contain unique call IDs")
        if not isinstance(self.provider_telemetry, list):
            raise ValidationError("provider_telemetry must be a list")
        for item in self.provider_telemetry:
            if not isinstance(item, Mapping):
                raise ValidationError("provider telemetry entries must be objects")
            for key in item:
                if str(key) in {"api_key", "base_url", "request", "response", "body", "answer", "answer_text"}:
                    raise ValidationError("provider telemetry contains sensitive fields")

    @classmethod
    def new(
        cls,
        *,
        run_id: str,
        protocol_version: str,
        model_version: str,
        mode: str = "adaptive_24q",
        question_budget: int = 24,
        synthetic: bool = False,
        respondent_id: str | None = None,
        question_bank_version: str | None = None,
        question_bank_digest: str | None = None,
        runtime_policy_digest: str | None = None,
        runtime_policy_name: str | None = None,
        runtime_policy_version: str | None = None,
        runtime_policy_config: Mapping[str, Any] | None = None,
        tool_schema_digest: str | None = None,
        current_batch: AnalysisBatchState | None = None,
        batch_history: Sequence[AnalysisBatchState] | None = None,
        current_turn: AssessmentTurnState | None = None,
        turn_history: Sequence[AssessmentTurnState] | None = None,
    ) -> "RunState":
        if question_budget != 24:
            raise ValidationError("A1-skeleton uses a fixed 24-question budget")
        candidates = {
            candidate_type: CandidateState(candidate_type=candidate_type)
            for candidate_type in SOCIONICS_TYPES
        }
        return cls(
            run_id=run_id,
            protocol_version=protocol_version,
            model_version=model_version,
            mode=mode,
            question_budget=question_budget,
            synthetic=synthetic,
            candidate_ledger=candidates,
            respondent_id=respondent_id,
            question_bank_version=question_bank_version,
            question_bank_digest=question_bank_digest,
            runtime_policy_digest=runtime_policy_digest,
            runtime_policy_name=runtime_policy_name,
            runtime_policy_version=runtime_policy_version,
            runtime_policy_config=dict(runtime_policy_config or {}),
            tool_schema_digest=tool_schema_digest,
            current_batch=current_batch,
            batch_history=list(batch_history or ()),
            current_turn=current_turn,
            turn_history=list(turn_history or ()),
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "RunState":
        """Restore a complete runtime state from an atomic checkpoint."""

        if not isinstance(value, Mapping):
            raise SchemaError("run state must be an object")
        raw_candidates = value.get("candidate_ledger", {})
        if isinstance(raw_candidates, Mapping):
            candidate_ledger = {
                str(candidate_type): CandidateState.from_dict(
                    dict(candidate_value, candidate_type=candidate_value.get("candidate_type", candidate_type))
                    if isinstance(candidate_value, Mapping)
                    else candidate_value
                )
                for candidate_type, candidate_value in raw_candidates.items()
            }
        elif isinstance(raw_candidates, Sequence) and not isinstance(raw_candidates, (str, bytes)):
            candidate_ledger = {
                item.candidate_type: item
                for item in (CandidateState.from_dict(candidate) for candidate in raw_candidates)
            }
        else:
            raise SchemaError("candidate_ledger must be an object or list")

        raw_evidence = value.get("evidence_ledger", {})
        if isinstance(raw_evidence, Mapping):
            evidence_ledger = {
                str(evidence_id): EvidenceItem.from_dict(
                    dict(evidence_value, evidence_id=evidence_value.get("evidence_id", evidence_id))
                    if isinstance(evidence_value, Mapping)
                    else evidence_value
                )
                for evidence_id, evidence_value in raw_evidence.items()
            }
        elif isinstance(raw_evidence, Sequence) and not isinstance(raw_evidence, (str, bytes)):
            evidence_ledger = {
                item.evidence_id: item
                for item in (EvidenceItem.from_dict(evidence) for evidence in raw_evidence)
            }
        else:
            raise SchemaError("evidence_ledger must be an object or list")

        raw_calls = value.get("tool_call_log", ())
        if not isinstance(raw_calls, Sequence) or isinstance(raw_calls, (str, bytes)):
            raise SchemaError("tool_call_log must be a list")
        tool_call_log = [ToolCallRecord.from_dict(item) for item in raw_calls]
        return cls(
            run_id=value.get("run_id"),
            protocol_version=value.get("protocol_version"),
            model_version=value.get("model_version"),
            mode=value.get("mode", "adaptive_24q_tools"),
            question_budget=value.get("question_budget", 24),
            synthetic=value.get("synthetic", False),
            answered_question_ids=list(value.get("answered_question_ids", ())),
            answered_answer_ids=list(value.get("answered_answer_ids", ())),
            candidate_ledger=candidate_ledger,
            candidate_ranking=list(value.get("candidate_ranking", ())),
            evidence_ledger=evidence_ledger,
            open_discriminations=list(value.get("open_discriminations", ())),
            revision_history=list(value.get("revision_history", ())),
            stability_counter=value.get("stability_counter", 0),
            agent_would_stop=value.get("agent_would_stop", False),
            agent_stop_rationale=value.get("agent_stop_rationale"),
            first_would_stop_question_count=value.get("first_would_stop_question_count"),
            stop_reason=value.get("stop_reason"),
            phase=value.get("phase", "selecting_seed"),
            pending_question_ids=list(value.get("pending_question_ids", ())),
            asked_question_ids=list(value.get("asked_question_ids", value.get("answered_question_ids", ()))),
            ranking_rationale=value.get("ranking_rationale"),
            checkpoint_history=list(value.get("checkpoint_history", ())),
            tool_call_log=tool_call_log,
            provider_telemetry=[dict(item) for item in value.get("provider_telemetry", ())],
            respondent_id=value.get("respondent_id"),
            question_bank_version=value.get("question_bank_version"),
            question_bank_digest=value.get("question_bank_digest"),
            runtime_policy_digest=value.get("runtime_policy_digest"),
            runtime_policy_name=value.get("runtime_policy_name", value.get("policy_name")),
            runtime_policy_version=value.get("runtime_policy_version", value.get("policy_version")),
            runtime_policy_config=dict(value.get("runtime_policy_config", value.get("policy_config", {}))),
            tool_schema_digest=value.get("tool_schema_digest"),
            current_batch=(
                None
                if value.get("current_batch") is None
                else AnalysisBatchState.from_dict(value.get("current_batch"))
            ),
            batch_history=[
                item if isinstance(item, AnalysisBatchState) else AnalysisBatchState.from_dict(item)
                for item in value.get("batch_history", ())
            ],
            current_turn=(
                None
                if value.get("current_turn") is None
                else AssessmentTurnState.from_dict(value.get("current_turn"))
            ),
            turn_history=[
                item if isinstance(item, AssessmentTurnState) else AssessmentTurnState.from_dict(item)
                for item in value.get("turn_history", ())
            ],
            current_batch_answer_ids=list(value.get("current_batch_answer_ids", ())),
            current_batch_observed=value.get("current_batch_observed", False),
            current_batch_analyzed=value.get("current_batch_analyzed", False),
            score_application_history=list(value.get("score_application_history", ())),
            convergence_history=list(value.get("convergence_history", ())),
            first_convergence=(
                None
                if value.get("first_convergence") is None
                else value.get("first_convergence")
            ),
            threshold_stop_latched=value.get(
                "threshold_stop_latched", value.get("questions_stopped", False)
            ),
            final_convergence_turn_id=value.get("final_convergence_turn_id"),
            quadra_signal_ledger={
                str(key): dict(item)
                for key, item in dict(value.get("quadra_signal_ledger", {})).items()
            },
            quadra_assessment=(
                None
                if value.get("quadra_assessment") is None
                else dict(value.get("quadra_assessment"))
            ),
            quadra_conflict_history=[dict(item) for item in value.get("quadra_conflict_history", ())],
            information_signal_ledger={
                str(key): dict(item)
                for key, item in dict(value.get("information_signal_ledger", {})).items()
            },
            information_observation_ledger={
                str(key): (item if isinstance(item, InformationObservation) else InformationObservation.from_dict(item))
                for key, item in dict(value.get("information_observation_ledger", {})).items()
            },
            information_assessment=(
                None if value.get("information_assessment") is None else dict(value.get("information_assessment"))
            ),
            information_answer_streak=int(value.get("information_answer_streak", 0)),
            information_judgment_history=[dict(item) for item in value.get("information_judgment_history", ())],
        )

    @property
    def current_ranking(self) -> tuple[str, ...]:
        """Provider-neutral alias for the model's latest explicit ranking."""

        return tuple(self.candidate_ranking)

    def ranked_candidates(self) -> tuple[CandidateState, ...]:
        if not self.candidate_ranking:
            raise ValidationError("candidate ranking is not available before the first model response")
        ranking = validate_candidate_ranking(self.candidate_ranking, require_complete=True)
        return tuple(self.candidate_ledger[candidate_type].clone() for candidate_type in ranking)

    def top(self, count: int) -> tuple[CandidateState, ...]:
        if count < 1:
            raise ValueError("count must be positive")
        return self.ranked_candidates()[:count]

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        """Safe-by-default state serialization (never includes answer text)."""

        return {
            "run_id": self.run_id,
            "protocol_version": self.protocol_version,
            "model_version": self.model_version,
            "mode": self.mode,
            "question_budget": self.question_budget,
            "synthetic": self.synthetic,
            "respondent_id": self.respondent_id,
            "question_bank_version": self.question_bank_version,
            "question_bank_digest": self.question_bank_digest,
            "runtime_policy_digest": self.runtime_policy_digest,
            "runtime_policy_name": self.runtime_policy_name,
            "runtime_policy_version": self.runtime_policy_version,
            "runtime_policy_config": deepcopy(self.runtime_policy_config),
            "tool_schema_digest": self.tool_schema_digest,
            "current_batch": None if self.current_batch is None else self.current_batch.to_dict(),
            "batch_history": [batch.to_dict() for batch in self.batch_history],
            "current_batch_answer_ids": list(self.current_batch_answer_ids),
            "current_batch_observed": self.current_batch_observed,
            "current_batch_analyzed": self.current_batch_analyzed,
            "current_turn": None if self.current_turn is None else self.current_turn.to_dict(),
            "turn_history": [turn.to_dict() for turn in self.turn_history],
            "score_application_history": [
                application.to_dict(include_reasoning=include_reasoning)
                for application in self.score_application_history
            ],
            "convergence_history": [snapshot.to_dict() for snapshot in self.convergence_history],
            "first_convergence": (
                None
                if self.first_convergence is None
                else self.first_convergence.to_dict()
            ),
            "threshold_stop_latched": self.threshold_stop_latched,
            "questions_stopped": self.threshold_stop_latched,
            "final_convergence_turn_id": self.final_convergence_turn_id,
            "quadra_signal_ledger": deepcopy(self.quadra_signal_ledger),
            "quadra_assessment": None if self.quadra_assessment is None else deepcopy(self.quadra_assessment),
            "quadra_conflict_history": deepcopy(self.quadra_conflict_history),
            "information_signal_ledger": deepcopy(self.information_signal_ledger),
            "information_observation_ledger": {
                key: observation.to_dict(include_reasoning=include_reasoning)
                for key, observation in self.information_observation_ledger.items()
            },
            "information_assessment": None if self.information_assessment is None else deepcopy(self.information_assessment),
            "information_answer_streak": self.information_answer_streak,
            "information_judgment_history": deepcopy(self.information_judgment_history),
            "phase": self.phase,
            "pending_question_ids": list(self.pending_question_ids),
            "asked_question_ids": list(self.asked_question_ids),
            "answered_question_ids": list(self.answered_question_ids),
            "answered_answer_ids": list(self.answered_answer_ids),
            "candidate_ranking": list(self.candidate_ranking),
            "ranking_rationale": self.ranking_rationale if include_reasoning else None,
            "candidate_ledger": {
                key: candidate.to_dict(include_reasoning=include_reasoning)
                for key, candidate in self.candidate_ledger.items()
            },
            "evidence_ledger": {
                key: evidence.to_dict(include_reasoning=include_reasoning)
                for key, evidence in self.evidence_ledger.items()
            },
            "open_discriminations": list(self.open_discriminations) if include_reasoning else [],
            "revision_history": list(self.revision_history)
            if include_reasoning
            else [
                {
                    key: value
                    for key, value in revision.items()
                    if key != "reason"
                }
                for revision in self.revision_history
            ],
            "stability_counter": self.stability_counter,
            "agent_would_stop": self.agent_would_stop,
            "first_would_stop_question_count": self.first_would_stop_question_count,
            "stop_reason": self.stop_reason,
            "checkpoint_history": list(self.checkpoint_history),
            "tool_call_log": [
                record.to_dict(include_reasoning=include_reasoning)
                for record in self.tool_call_log
            ],
            "provider_telemetry": [deepcopy(item) for item in self.provider_telemetry],
            **(
                {"agent_stop_rationale": self.agent_stop_rationale}
                if include_reasoning and self.agent_stop_rationale is not None
                else {}
            ),
        }


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """An immutable, resumable snapshot of a tool-loop run."""

    checkpoint_id: str
    run_id: str
    sequence: int
    phase: str
    state: RunState
    committed_tool_call_id: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.checkpoint_id, "checkpoint_id")
        _identifier(self.run_id, "run_id")
        if self.state.run_id != self.run_id:
            raise ValidationError("checkpoint state run_id does not match checkpoint")
        if not isinstance(self.sequence, int) or self.sequence < 0:
            raise ValidationError("checkpoint.sequence must be a non-negative integer")
        if self.phase not in RUN_PHASE_VALUES:
            raise ValidationError(f"invalid checkpoint phase: {self.phase!r}")
        if self.state.phase != self.phase:
            raise ValidationError("checkpoint phase does not match state phase")
        if self.committed_tool_call_id is not None:
            _identifier(self.committed_tool_call_id, "committed_tool_call_id")
        if self.reason is not None:
            _text(self.reason, "checkpoint.reason")

    @classmethod
    def from_state(
        cls,
        state: RunState,
        *,
        sequence: int,
        committed_tool_call_id: str | None = None,
        reason: str | None = None,
    ) -> "Checkpoint":
        checkpoint_id = f"cp_{state.run_id}_{sequence:06d}"
        return cls(
            checkpoint_id=checkpoint_id,
            run_id=state.run_id,
            sequence=sequence,
            phase=state.phase,
            state=state,
            committed_tool_call_id=committed_tool_call_id,
            reason=reason,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Checkpoint":
        if not isinstance(value, Mapping):
            raise SchemaError("checkpoint must be an object")
        state_value = value.get("state")
        state = state_value if isinstance(state_value, RunState) else RunState.from_dict(state_value)
        return cls(
            checkpoint_id=value.get("checkpoint_id", value.get("id")),
            run_id=value.get("run_id"),
            sequence=value.get("sequence", 0),
            phase=value.get("phase", state.phase),
            state=state,
            committed_tool_call_id=value.get("committed_tool_call_id"),
            reason=value.get("reason"),
        )

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "checkpoint_id": self.checkpoint_id,
            "run_id": self.run_id,
            "sequence": self.sequence,
            "phase": self.phase,
            "state": self.state.to_dict(include_reasoning=include_reasoning),
        }
        if self.committed_tool_call_id is not None:
            result["committed_tool_call_id"] = self.committed_tool_call_id
        if include_reasoning and self.reason is not None:
            result["reason"] = self.reason
        return result


@dataclass
class FinalReport:
    candidate_ranking: tuple[str, ...]
    top_candidates: tuple[CandidateState, ...]
    excluded_candidates: tuple[CandidateState, ...]
    key_uncertainties: tuple[str, ...]
    recommended_followups: tuple[str, ...]
    stop_reason: str
    synthetic: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.synthetic, bool):
            raise SchemaError("final_report.synthetic must be boolean")

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        return {
            "candidate_ranking": list(self.candidate_ranking),
            "top_candidates": [candidate.to_dict(include_reasoning=include_reasoning) for candidate in self.top_candidates],
            "excluded_candidates": [candidate.to_dict(include_reasoning=include_reasoning) for candidate in self.excluded_candidates],
            "key_uncertainties": list(self.key_uncertainties) if include_reasoning else [],
            "recommended_followups": list(self.recommended_followups) if include_reasoning else [],
            "stop_reason": self.stop_reason,
            "synthetic": self.synthetic,
        }


@dataclass
class RunResult:
    run_id: str
    status: str
    state: RunState
    report: FinalReport | None
    turns: list[TurnRecord] = field(default_factory=list)
    failure_code: str | None = None
    failure_message: str | None = None

    def to_dict(self, *, include_reasoning: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "run_id": self.run_id,
            "status": self.status,
            "state": self.state.to_dict(include_reasoning=include_reasoning),
            "report": None if self.report is None else self.report.to_dict(include_reasoning=include_reasoning),
            "turns": [turn.to_dict(include_reasoning=include_reasoning) for turn in self.turns],
        }
        if self.failure_code is not None:
            result["failure_code"] = self.failure_code
        if include_reasoning and self.failure_message is not None:
            result["failure_message"] = self.failure_message
        return result


def derive_answer_id(respondent_id: Any, question_id: str) -> str:
    """Create a stable opaque answer ID from an already-anonymous ID."""

    canonical_id = normalize_question_id(question_id)
    digest = hashlib.sha256(f"{respondent_id}\0{canonical_id}".encode("utf-8")).hexdigest()[:20]
    return f"a_{digest}"


def derive_run_id(respondent_id: str, *, nonce: str = "") -> str:
    digest = hashlib.sha256(f"{respondent_id}\0{nonce}".encode("utf-8")).hexdigest()[:20]
    return f"run_{digest}"


__all__ = [
    "AdapterRequest",
    "AnalysisBatchState",
    "AssessmentTurnState",
    "AgentCase",
    "AgentResponse",
    "Answer",
    "CandidateState",
    "CandidateUpdate",
    "Checkpoint",
    "DiscriminationIntent",
    "EvidenceItem",
    "FinalReport",
    "Question",
    "QuestionBank",
    "RunResult",
    "RunState",
    "TurnRecord",
    "ToolCallRecord",
    "derive_answer_id",
    "derive_run_id",
    "normalize_question_id",
    "validate_candidate_ranking",
]
