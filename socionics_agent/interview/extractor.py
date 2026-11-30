"""Concrete fact extractors for the fact-gated interview.

Provider output is treated as untrusted data.  It is parsed into the existing
fact contracts, candidate verification status is forced to ``candidate``, and
every source turn is checked against the actual user turns in the dialogue.
The deterministic provider is intentionally a test fixture; it does not infer
personality types or pretend that a heuristic is a theory result.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
import hashlib
import json
import os
import re
from typing import Any, Protocol

from ..prompt_roles import data_only, system_text
from .. import config as _config
from ..openai_structured import build_openai_client
from ..adapters import AdapterError
from ..errors import SchemaError, ValidationError
from ..facts import (
    AuxiliarySignals,
    FactCandidate,
    FactCandidates,
    FACT_CANDIDATE_KINDS,
    RawElementObservation,
)
from ..openai_adapter import DEFAULT_OPENAI_MODEL, _base_url_from_env, _load_local_env
from ..theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS, LIFE_DOMAINS
from .models import ConversationTurn, Dialogue
from .progress import DraftExtraction, EventDraft, EVENT_FIELDS
from .candidate_validation import (
    normalize_provider_payload,
    validate_candidate_payload,
    validate_provider_payload,
    warn_non_user_language,
)
from .diagnostics import observe


FACT_EXTRACTION_PROVIDER_VERSION = "fact-extraction-provider.v1"
FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION = "fact-extraction-output.v1"
REFLECTION_EXTRACTION_OUTPUT_SCHEMA_VERSION = "reflection-extraction-output.v1"
_TOP_LEVEL_KEYS = frozenset(
    {
        "schema_version",
        "candidates",
        "conversation_id",
        "auxiliary_signals",
        "extraction_version",
    }
)
_FIELD_LABELS = {
    "situation": ("situation", "context", "情境", "场景"),
    "actual_action": ("actual_action", "action", "行为", "行动", "实际行动"),
    "decision_factors": ("decision_factors", "factors", "因素", "考虑", "决策因素"),
    "outcome": ("outcome", "result", "结果"),
}
_SELF_EVALUATION_RE = re.compile(
    r"(?:我觉得|我认为|我是|我比较|我通常|i think|i am|i tend to)", re.IGNORECASE
)
_SPECULATION_RE = re.compile(
    r"(?:可能|也许|大概|猜测|推测|probably|maybe|might|perhaps)", re.IGNORECASE
)
_EMOTION_RE = re.compile(
    r"(?:崩溃|绝望|痛苦|害怕|焦虑|难受|生气|愤怒|难过|panic|hopeless|afraid|anxious|distress)",
    re.IGNORECASE,
)


class FactExtractionProvider(Protocol):
    """Provider seam used by :class:`ProviderFactExtractor`."""

    model_version: str

    def extract(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        """Return a strict JSON object or its JSON text representation."""


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


def _as_mapping(value: Any, *, error: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise SchemaError(error) from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise SchemaError(error)


def _extract_response_text(response: Any) -> Mapping[str, Any] | str:
    """Read common SDK response shapes without accepting arbitrary payloads."""

    if isinstance(response, (Mapping, str)):
        return response
    output_text = getattr(response, "output_text", None)
    if isinstance(output_text, str) and output_text.strip():
        return output_text
    choices = getattr(response, "choices", None)
    if isinstance(choices, Sequence) and choices:
        first = choices[0]
        message = getattr(first, "message", None)
        content = getattr(message, "content", None)
        if isinstance(content, str):
            return content
        if isinstance(first, Mapping):
            message_value = first.get("message", {})
            if isinstance(message_value, Mapping) and isinstance(message_value.get("content"), str):
                return message_value["content"]
    raise SchemaError("fact provider returned an unsupported response")


def _validate_dialogue(dialogue: Any) -> Dialogue:
    if isinstance(dialogue, Dialogue):
        return dialogue
    if isinstance(dialogue, Sequence) and not isinstance(dialogue, (str, bytes, bytearray)):
        turns: list[ConversationTurn] = []
        conversation_id = "conversation_local"
        for index, item in enumerate(dialogue, start=1):
            if isinstance(item, ConversationTurn):
                turns.append(item)
                conversation_id = item.conversation_id
                continue
            if isinstance(item, Mapping):
                conversation_id = str(item.get("conversation_id", conversation_id))
                turns.append(
                    ConversationTurn(
                        turn_id=item.get("turn_id", f"turn_{index:04d}"),
                        speaker=item.get("speaker", item.get("role", "user")),
                        text=item.get("text", item.get("content")),
                        sequence=item.get("sequence", index),
                        conversation_id=conversation_id,
                        turn_kind=item.get("turn_kind", item.get("kind", "narrative")),
                    )
                )
                continue
            if isinstance(item, str):
                turns.append(
                    ConversationTurn(
                        turn_id=f"turn_{index:04d}",
                        speaker="user",
                        text=item,
                        sequence=index,
                        conversation_id=conversation_id,
                    )
                )
                continue
            raise SchemaError("dialogue contains an unsupported turn")
        return Dialogue(conversation_id=conversation_id, turns=tuple(turns))
    raise SchemaError("fact extractor requires a Dialogue or turn sequence")


def _warn_event_fields_and_observations(
    fields: Mapping[str, Any],
    raw_element_observations: Sequence[RawElementObservation],
) -> None:
    """Flag likely-untranslated field text (observe-only; never rejects)."""

    for name in EVENT_FIELDS:
        value = fields.get(name)
        if isinstance(value, str):
            warn_non_user_language(value, field=name)
        elif isinstance(value, (list, tuple)):
            for item in value:
                warn_non_user_language(item, field=name)
    for observation in raw_element_observations:
        warn_non_user_language(observation.evidence_span, field="evidence_span")


def _force_candidate_boundary(result: Any, dialogue: Dialogue) -> FactCandidates | DraftExtraction:
    """Parse and constrain provider output before it reaches the verifier."""

    payload = _as_mapping(result, error="fact provider output must be a JSON object")
    payload = normalize_provider_payload(payload)
    validate_provider_payload(payload, FACT_EXTRACTION_JSON_SCHEMA)
    unknown = set(payload) - _TOP_LEVEL_KEYS
    if unknown:
        raise SchemaError("fact provider output contains unsupported fields")
    if payload.get("schema_version") != FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION:
        raise SchemaError("fact provider output schema_version is invalid")
    if payload.get("conversation_id") not in {None, dialogue.conversation_id}:
        raise ValidationError("fact provider conversation ID does not match dialogue")
    raw_candidates = payload.get("candidates", ())
    if isinstance(raw_candidates, (str, bytes, bytearray)) or not isinstance(raw_candidates, Sequence):
        raise SchemaError("fact provider candidates must be a list")
    user_turn_ids = set(dialogue.source_user_turn_ids)
    normalized: list[FactCandidate] = []
    drafts: list[EventDraft] = []
    for raw in raw_candidates:
        if isinstance(raw, FactCandidate):
            candidate = raw
        elif isinstance(raw, Mapping):
            candidate_payload = validate_candidate_payload(raw)
            fact_payload = candidate_payload.get("fact", {})
            if not isinstance(fact_payload, Mapping):
                raise SchemaError("candidate fact must be an object")
            missing = candidate_payload.get("missing_fields", ())
            if any(name not in EVENT_FIELDS for name in missing):
                raise SchemaError("unknown missing event field")
            if missing or any(not fact_payload.get(name) for name in EVENT_FIELDS):
                source_values = fact_payload.get("source_turns", ())
                if isinstance(source_values, (str, bytes)) or not isinstance(source_values, Sequence):
                    raise SchemaError("draft source turns must be a list")
                sources = tuple(source_values)
                if not sources or any(source not in user_turn_ids for source in sources):
                    raise ValidationError("draft cites a non-user or unknown source turn")
                if fact_payload.get("conversation_id") not in {None, dialogue.conversation_id}:
                    raise ValidationError("draft conversation ID does not match dialogue")
                kind = candidate_payload.get("candidate_kind", "event_fact")
                if kind not in FACT_CANDIDATE_KINDS:
                    raise SchemaError("invalid candidate kind")
                if kind == "event_fact":
                    fields = {name: None if name in missing else fact_payload.get(name) for name in EVENT_FIELDS}
                    factors = fields["decision_factors"]
                    if factors is not None and (isinstance(factors, (str, bytes)) or not isinstance(factors, Sequence)):
                        raise SchemaError("draft factors must be a list")
                    fields["decision_factors"] = tuple(fields["decision_factors"] or ())
                    life_domain = candidate_payload.get("life_domain")
                    raw_observations = tuple(
                        item if isinstance(item, RawElementObservation) else RawElementObservation.from_dict(item)
                        for item in (candidate_payload.get("element_observations") or ())
                    )
                    _warn_event_fields_and_observations(fields, raw_observations)
                    drafts.append(EventDraft(scope_id=candidate_payload["candidate_id"], source_turns=sources,
                                             life_domain=life_domain, raw_element_observations=raw_observations,
                                             **fields))
                continue
            candidate = FactCandidate.from_dict(candidate_payload)
        else:
            raise SchemaError("fact provider candidate must be an object")
        if candidate.candidate_kind not in FACT_CANDIDATE_KINDS:
            raise SchemaError("fact provider candidate kind is invalid")
        source_turns = tuple(candidate.fact.source_turns)
        if not source_turns:
            raise ValidationError("fact candidate must cite at least one source user turn")
        if any(turn_id not in user_turn_ids for turn_id in source_turns):
            raise ValidationError("fact candidate cites a non-user or unknown source turn")
        if candidate.fact.conversation_id not in {None, dialogue.conversation_id}:
            raise ValidationError("fact candidate conversation ID does not match dialogue")
        fact = replace(
            candidate.fact,
            source_turns=source_turns,
            conversation_id=dialogue.conversation_id,
            verification_status="candidate",
            raw_narrative=None,
        )
        if candidate.candidate_kind == "event_fact":
            _warn_event_fields_and_observations(
                {name: getattr(fact, name) for name in EVENT_FIELDS},
                candidate.raw_element_observations,
            )
        if candidate.missing_fields:
            if candidate.candidate_kind == "event_fact":
                drafts.append(EventDraft.from_candidate(replace(candidate, fact=fact)))
            continue
        normalized.append(replace(candidate, fact=fact, raw_narrative=None))
    auxiliary = payload.get("auxiliary_signals")
    if auxiliary is not None and not isinstance(auxiliary, AuxiliarySignals):
        auxiliary = AuxiliarySignals.from_dict(auxiliary)
    if drafts:
        return DraftExtraction(tuple(normalized), tuple(drafts), auxiliary)
    return FactCandidates(
        candidates=tuple(normalized),
        conversation_id=dialogue.conversation_id,
        raw_dialogue=None,
        auxiliary_signals=auxiliary,
        extraction_version=str(payload.get("extraction_version", FACT_EXTRACTION_PROVIDER_VERSION)),
    )


def _failure_code(error: Exception) -> str:
    """Our own validator message (fixed text, never provider or user text), capped."""

    if isinstance(error, (SchemaError, ValidationError)):
        return str(error).strip().replace(" ", "_")[:60]
    return "other"


def _call_provider(
    client: Any,
    request: Mapping[str, Any],
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
    system_note: str | None = None,
) -> Any:
    extract = getattr(client, "extract_facts", None)
    if callable(extract):
        return extract(request)
    extract = getattr(client, "extract", None)
    if callable(extract):
        return extract(request)
    if callable(client):
        return client(request)
    responses = getattr(client, "responses", None)
    create = getattr(responses, "create", None)
    if callable(create):
        input_messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_text(request.get("instruction"), system_note)}
        ]
        input_messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": json.dumps(data_only(request), ensure_ascii=False, sort_keys=True),
                    }
                ],
            }
        )
        kwargs: dict[str, Any] = {
            "input": input_messages,
            "store": False,
        }
        if model:
            kwargs["model"] = model
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        kwargs["text"] = {
            "format": {
                "type": "json_schema",
                "name": "socionics_fact_extraction",
                "strict": True,
                "schema": FACT_EXTRACTION_JSON_SCHEMA,
            }
        }
        return create(**kwargs)
    raise AdapterError("fact provider client is not callable", code="fact_provider_unavailable")


class DeterministicFactProvider:
    """Offline provider fixture with a small transparent event parser.

    Tests may pass explicit response objects to exercise provider contracts.
    Without them, the parser accepts ``Situation:/Action:/Factors:/Outcome:``
    lines and otherwise returns a candidate with missing fields.  It never
    emits a personality type, score, or automatic confirmation.
    """

    model_version = "fake-fact-provider.v1"

    def __init__(self, responses: Sequence[Mapping[str, Any] | str] | None = None) -> None:
        self.responses = list(responses or ())
        self.requests: list[Mapping[str, Any]] = []

    def extract(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        self.requests.append(request)
        if self.responses:
            return self.responses.pop(0)
        turns = request.get("turns", ())
        user_turns = [
            turn
            for turn in turns
            if isinstance(turn, Mapping)
            and turn.get("speaker") == "user"
            and turn.get("turn_kind", "narrative") == "narrative"
        ]
        if not user_turns:
            return {
                "schema_version": FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION,
                "conversation_id": request.get("conversation_id"),
                "extraction_version": self.model_version,
                "candidates": [],
                "auxiliary_signals": None,
            }
        latest = user_turns[-1]
        text = latest.get("text", "")
        turn_id = latest.get("turn_id")
        return _deterministic_payload(
            text,
            turn_id,
            request.get("conversation_id"),
            request.get("requested_field"),
            request.get("active_scope_id"),
        )


def _deterministic_payload(
    text: str,
    turn_id: str,
    conversation_id: str | None,
    requested_field: str | None = None,
    active_scope_id: str | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    for line in re.split(r"\n|(?<=[。；;])", text.replace("：", ":")):
        stripped = line.strip()
        if not stripped or ":" not in stripped:
            continue
        label, value = stripped.split(":", 1)
        normalized_label = label.strip().lower()
        for field_name, aliases in _FIELD_LABELS.items():
            if normalized_label in aliases:
                if field_name == "decision_factors":
                    fields[field_name] = [part.strip() for part in re.split(r"[,，;；]", value) if part.strip()]
                else:
                    fields[field_name] = value.strip()
                break
    if not fields:
        sentences = [part.strip() for part in re.split(r"[。！？!?\n]+", text) if part.strip()]
        if re.match(r"(?:后来|结果|eventually\b|it turned out\b)", text.strip(), re.I):
            fields = {"outcome": text.strip()}
        elif requested_field is None and re.match(r"项目.*提前", text.strip()):
            fields = {"situation": text.strip()}
        elif requested_field in EVENT_FIELDS:
            fields = {requested_field: [text.strip()] if requested_field == "decision_factors" else text.strip()}
        elif len(sentences) >= 4:
            fields = {
                "situation": sentences[0],
                "actual_action": sentences[1],
                "decision_factors": sentences[2:-1],
                "outcome": sentences[-1],
            }
        else:
            fields = {
                "actual_action": text.strip(),
            }
    missing = [name for name in ("situation", "actual_action", "decision_factors", "outcome") if not fields.get(name)]
    if fields.get("decision_factors") is None:
        fields["decision_factors"] = []
    kind = "event_fact"
    if _SPECULATION_RE.search(text):
        kind = "speculation"
    elif _SELF_EVALUATION_RE.search(text):
        kind = "self_evaluation"
    candidate_id = active_scope_id or _stable_id("cand", conversation_id, turn_id, text)
    fact_id = _stable_id("event", conversation_id, turn_id, text)
    signals = {
        "emotion_intensity": 0.8 if _EMOTION_RE.search(text) else 0.0,
        "language_style": "distressed" if _EMOTION_RE.search(text) else "narrative",
        "narrative_completeness": 1.0 - (len(missing) / 4),
        "avoidance": [],
        "contradictions": [],
    }
    return {
        "schema_version": FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION,
        "conversation_id": conversation_id,
        "extraction_version": model_version_for_fake(),
        "candidates": [
            {
                "candidate_id": candidate_id,
                "candidate_kind": kind,
                "fact": {
                    "event_id": fact_id,
                    "situation": fields.get("situation"),
                    "actual_action": fields.get("actual_action"),
                    "decision_factors": fields["decision_factors"],
                    "outcome": fields.get("outcome"),
                    "source_turns": [turn_id],
                    "conversation_id": conversation_id,
                    "verification_status": "candidate",
                    "alternative_explanations": [],
                    "counterevidence": [],
                    "evidence_grade": "ungraded",
                    "raw_narrative": None,
                },
                "missing_fields": missing,
                "conflict_hints": [],
                "field_confidence": [
                    {
                        "field": "situation",
                        "confidence": 0.9 if "situation" not in missing else 0.0,
                    },
                    {
                        "field": "actual_action",
                        "confidence": 0.9 if "actual_action" not in missing else 0.0,
                    },
                    {
                        "field": "decision_factors",
                        "confidence": 0.8 if "decision_factors" not in missing else 0.0,
                    },
                    {
                        "field": "outcome",
                        "confidence": 0.9 if "outcome" not in missing else 0.0,
                    },
                ],
                "confirmation_questions": ["这些结构化字段是否准确描述了这件事？"],
                "extraction_confidence": 0.75 if not missing else 0.45,
                "auxiliary_signals": signals,
                "life_domain": None,
                "element_observations": [],
            }
        ],
        "auxiliary_signals": signals,
    }


def model_version_for_fake() -> str:
    return DeterministicFactProvider.model_version


def _auxiliary_signals_schema() -> dict[str, Any]:
    return {
        "anyOf": [
            {"type": "null"},
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "emotion_intensity": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                    "language_style": {"type": ["string", "null"]},
                    "narrative_completeness": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
                    "avoidance": {"type": "array", "items": {"type": "string"}},
                    "contradictions": {"type": "array", "items": {"type": "string"}},
                },
                "required": [
                    "emotion_intensity",
                    "language_style",
                    "narrative_completeness",
                    "avoidance",
                    "contradictions",
                ],
            },
        ]
    }


def _candidate_fact_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "event_id": {"type": "string", "minLength": 1},
            "situation": {"type": ["string", "null"], "minLength": 1},
            "actual_action": {"type": ["string", "null"], "minLength": 1},
            "decision_factors": {"type": "array", "items": {"type": "string"}},
            "outcome": {"type": ["string", "null"], "minLength": 1},
            "source_turns": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
            },
            "verification_status": {"type": "string", "enum": ["candidate"]},
            "alternative_explanations": {"type": "array", "items": {"type": "string"}},
            "counterevidence": {"type": "array", "items": {"type": "string"}},
            "evidence_grade": {"type": "string", "minLength": 1},
            "conversation_id": {"type": ["string", "null"]},
            "raw_narrative": {"type": ["string", "null"]},
        },
        "required": [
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
        ],
    }


def _element_observation_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "element": {"type": "string", "enum": list(ELEMENTS)},
            "attitude": {"type": "string", "enum": list(ATTITUDES)},
            "dimension_marker": {"type": "string", "enum": list(DIMENSION_MARKERS)},
            "evidence_span": {"type": "string", "minLength": 1},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        },
        "required": ["element", "attitude", "dimension_marker", "evidence_span", "confidence"],
    }


def _candidate_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "candidate_id": {"type": "string", "minLength": 1},
            "candidate_kind": {"type": "string", "enum": list(FACT_CANDIDATE_KINDS)},
            "fact": _candidate_fact_schema(),
            "field_confidence": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "field": {"type": "string", "minLength": 1},
                        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    },
                    "required": ["field", "confidence"],
                },
            },
            "missing_fields": {"type": "array", "items": {"type": "string"}},
            "conflict_hints": {"type": "array", "items": {"type": "string"}},
            "confirmation_questions": {"type": "array", "items": {"type": "string"}},
            "extraction_confidence": {"type": ["number", "null"], "minimum": 0, "maximum": 1},
            "auxiliary_signals": _auxiliary_signals_schema(),
            "life_domain": {"type": ["string", "null"], "enum": [*LIFE_DOMAINS, None]},
            # Optional (design Amendment 2): element observations now come from a
            # dedicated background call (see ``observation_extractor.py``), so the
            # fact-extraction schema no longer requires the model to fill this in.
            # Strict JSON schema still requires the key to be present; ``null`` (or
            # an empty list) means "not supplied here". A fixture that still
            # supplies real entries keeps working (``normalize_provider_payload``
            # maps ``null`` to ``[]`` before validation).
            "element_observations": {
                "anyOf": [{"type": "null"}, {"type": "array", "items": _element_observation_schema()}],
            },
        },
        "required": [
            "candidate_id",
            "candidate_kind",
            "fact",
            "field_confidence",
            "missing_fields",
            "conflict_hints",
            "confirmation_questions",
            "extraction_confidence",
            "auxiliary_signals",
            "life_domain",
            "element_observations",
        ],
    }


FACT_EXTRACTION_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "schema_version": {"type": "string", "enum": [FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION]},
        "conversation_id": {"type": ["string", "null"]},
        "extraction_version": {"type": "string", "minLength": 1},
        "candidates": {"type": "array", "items": _candidate_schema()},
        "auxiliary_signals": _auxiliary_signals_schema(),
    },
    "required": [
        "schema_version",
        "conversation_id",
        "extraction_version",
        "candidates",
        "auxiliary_signals",
    ],
}


def _reflection_output_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {"element_observations": {"type": "array", "items": _element_observation_schema()}},
        "required": ["element_observations"],
    }


REFLECTION_EXTRACTION_JSON_SCHEMA: dict[str, Any] = _reflection_output_schema()


def _parse_reflection_observations(result: Any, *, element: str) -> tuple[RawElementObservation, ...]:
    payload = _as_mapping(result, error="reflection provider output must be a JSON object")
    raw_list = payload.get("element_observations", ())
    if isinstance(raw_list, (str, bytes, bytearray)) or not isinstance(raw_list, Sequence):
        raise SchemaError("reflection element_observations must be a list")
    observations: list[RawElementObservation] = []
    for item in raw_list:
        raw = item if isinstance(item, RawElementObservation) else RawElementObservation.from_dict(item)
        if raw.element != element:
            continue
        warn_non_user_language(raw.evidence_span, field="evidence_span")
        observations.append(raw)
    return tuple(observations)


def _call_reflection_provider(
    client: Any,
    request: Mapping[str, Any],
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> Any:
    extract = getattr(client, "extract_reflection", None)
    if callable(extract):
        return extract(request)
    extract = getattr(client, "extract", None)
    if callable(extract):
        return extract(request)
    if callable(client):
        return client(request)
    responses = getattr(client, "responses", None)
    create = getattr(responses, "create", None)
    if callable(create):
        kwargs: dict[str, Any] = {
            "input": [
                {"role": "system", "content": system_text(request.get("instruction"))},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": json.dumps(data_only(request), ensure_ascii=False, sort_keys=True),
                        }
                    ],
                }
            ],
            "store": False,
        }
        if model:
            kwargs["model"] = model
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        kwargs["text"] = {
            "format": {
                "type": "json_schema",
                "name": "socionics_reflection_extraction",
                "strict": True,
                "schema": REFLECTION_EXTRACTION_JSON_SCHEMA,
            }
        }
        return create(**kwargs)
    raise AdapterError("fact provider client is not callable", code="fact_provider_unavailable")


class DeterministicFactExtractor:
    """Concrete offline extractor using :class:`DeterministicFactProvider`."""

    model_version = DeterministicFactProvider.model_version

    def __init__(
        self,
        provider: DeterministicFactProvider | None = None,
        *,
        reflection_responses: Sequence[Sequence[RawElementObservation]] | None = None,
    ) -> None:
        self.provider = provider or DeterministicFactProvider()
        self.requests: list[Mapping[str, Any]] = []
        self._reflection_responses = list(reflection_responses or ())

    def extract(self, dialogue: Any) -> FactCandidates | DraftExtraction:
        normalized = _validate_dialogue(dialogue)
        request = normalized.to_provider_payload()
        self.requests.append(request)
        result = self.provider.extract(request)
        return _force_candidate_boundary(_extract_response_text(result), normalized)

    def extract_reflection(self, dialogue: Any, *, element: str) -> tuple[RawElementObservation, ...]:
        """Deterministic reflective-probe extraction fixture (R6).

        Returns ``()`` unless a fixture response was injected via
        ``reflection_responses``; it never invents an event fact.
        """

        if element not in ELEMENTS:
            raise SchemaError("extract_reflection element must be a Model A element")
        _validate_dialogue(dialogue)
        if not self._reflection_responses:
            return ()
        raw_observations = self._reflection_responses.pop(0)
        return tuple(item for item in raw_observations if item.element == element)


class ProviderFactExtractor:
    """Provider-backed extractor with injectable client and strict parsing."""

    def __init__(self, client: Any, *, model: str = "fact-extractor", model_version: str | None = None) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("fact extractor client must be an injectable provider client")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "ProviderFactExtractor":
        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - depends on optional extra
            raise AdapterError("OpenAI SDK is required for the provider fact adapter", code="provider_sdk_missing") from exc
        api_key = _config.api_key()
        if not api_key:
            raise AdapterError("OPENAI_API_KEY is required for the provider fact adapter", code="provider_credentials_missing")
        kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": _bounded_timeout_seconds(),
            "max_retries": _bounded_retry_count(),
        }
        base_url = _base_url_from_env()
        if base_url is not None:
            kwargs["base_url"] = base_url
        selected_model = model or os.getenv("SOCIONICS_OPENAI_MODEL", DEFAULT_OPENAI_MODEL)
        return cls(build_openai_client(**kwargs), model=selected_model, model_version=selected_model)

    def extract(self, dialogue: Any) -> FactCandidates | DraftExtraction:
        normalized = _validate_dialogue(dialogue)
        request = normalized.to_provider_payload()
        request = {
            **request,
            "contract": FACT_EXTRACTION_PROVIDER_VERSION,
            "output_schema": FACT_EXTRACTION_JSON_SCHEMA,
            "instruction": (
                "Extract candidate event facts from user turns only, all unconfirmed; separate "
                "self-evaluation, speculation, and auxiliary signals from event facts, and extract "
                "contributions to this event scope only. Absent fields are null (or [] for factors) and "
                "listed in missing_fields; never invent placeholders, motives, outcomes, or context. "
                "requested_field only clarifies a short answer and supplies no factual content. Reuse "
                "active_scope_id as candidate_id only for that explicit continuation, else emit a "
                "distinct candidate_id. Write every evidence_span and free-text field (situation, "
                "actual_action, decision_factors, outcome) in the user's own language, as close to "
                "their wording as possible; never translate. evidence_span must be an exact, verbatim "
                "copy of a contiguous fragment of the user's message; never paraphrase or translate it. "
                "Optionally set life_domain (work, relationships, health_body, money_things, plans_time, "
                "or other). Always set element_observations to null or an empty list; a separate call "
                "extracts those."
            ),
        }
        self.requests.append(request)
        # Resolved outside the try block so an invalid value raises
        # config.ConfigurationError directly instead of being wrapped as a
        # provider error (same contract as ProviderJudge.infer/observation
        # extraction).
        reasoning_effort = _config.reasoning_effort("extraction")
        try:
            result = _call_provider(
                self.client, request, model=self.model, reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="fact_provider_error") from exc
        try:
            return _force_candidate_boundary(_extract_response_text(result), normalized)
        except (SchemaError, ValidationError) as exc:
            # A single retry with the exact same request, plus a short system
            # note describing the failure, absorbs a transient schema slip
            # instead of dropping the whole event (defect 2). A second
            # failure still propagates exactly as before.
            observe("extraction", f"schema_retry:{_failure_code(exc)}")
            retry_request = dict(request)
            self.requests.append(retry_request)
            try:
                result = _call_provider(
                    self.client, retry_request, model=self.model, reasoning_effort=reasoning_effort,
                    system_note=f"The previous output failed schema validation: {exc}; return valid JSON",
                )
            except AdapterError:
                raise
            except Exception as retry_exc:
                raise AdapterError(type(retry_exc).__name__, code="fact_provider_error") from retry_exc
            try:
                return _force_candidate_boundary(_extract_response_text(result), normalized)
            except Exception as final_exc:
                observe("extraction", f"invalid:{type(final_exc).__name__}:{_failure_code(final_exc)}")
                raise

    def extract_reflection(self, dialogue: Any, *, element: str) -> tuple[RawElementObservation, ...]:
        """Extract element observations for a reflective probe answer (R6).

        Never returns a complete event: this reuses the ledger's
        ``element_observations`` array schema as the whole response body, no
        candidate wrapper, and no complete event is required from the model.
        """

        if element not in ELEMENTS:
            raise SchemaError("extract_reflection element must be a Model A element")
        normalized = _validate_dialogue(dialogue)
        request = {
            **normalized.to_provider_payload(),
            "contract": FACT_EXTRACTION_PROVIDER_VERSION,
            "element": element,
            "output_schema": REFLECTION_EXTRACTION_JSON_SCHEMA,
            "instruction": (
                f"The user was just asked a reflective probe touching the element {element}. Extract only "
                "element_observations for this element from the user's own turns; no complete event is "
                "required. If nothing about this element is visible in the text, return an empty list. Each "
                "observation needs {element, attitude, dimension_marker, evidence_span, confidence}; "
                "evidence_span must be an exact, verbatim copy of a contiguous fragment of the user's own "
                "turns, in the user's own language; never paraphrase or translate it."
            ),
        }
        self.requests.append(request)
        # Resolved outside the try block so an invalid value raises
        # config.ConfigurationError directly instead of being wrapped as a
        # provider error (same contract as ProviderJudge.infer/observation
        # extraction).
        reasoning_effort = _config.reasoning_effort("extraction")
        try:
            result = _call_reflection_provider(
                self.client,
                request,
                model=self.model,
                reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="fact_provider_error") from exc
        return _parse_reflection_observations(_extract_response_text(result), element=element)


__all__ = [
    "FACT_EXTRACTION_JSON_SCHEMA",
    "FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION",
    "FACT_EXTRACTION_PROVIDER_VERSION",
    "REFLECTION_EXTRACTION_JSON_SCHEMA",
    "REFLECTION_EXTRACTION_OUTPUT_SCHEMA_VERSION",
    "DeterministicFactExtractor",
    "DeterministicFactProvider",
    "FactExtractionProvider",
    "ProviderFactExtractor",
]


def _bounded_timeout_seconds() -> float:
    raw = os.getenv("SOCIONICS_OPENAI_TIMEOUT_SECONDS", "120")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise AdapterError("SOCIONICS_OPENAI_TIMEOUT_SECONDS is invalid", code="provider_configuration_error") from exc
    if not 1 <= value <= 300:
        raise AdapterError("SOCIONICS_OPENAI_TIMEOUT_SECONDS is outside the supported range", code="provider_configuration_error")
    return value


def _bounded_retry_count() -> int:
    """Read ``SOCIONICS_OPENAI_MAX_RETRIES`` (default ``1``), honouring 0-5.

    A previous version validated the full 0-5 range but then silently
    clamped every value above 1 down to 1 -- an undocumented latency
    workaround that made the documented range a lie (B2). The full range is
    now honoured; a value above 1 still logs
    ``observe("provider", "retries_gt_1")`` since a high retry count can
    noticeably slow provider calls, but it is no longer silently downgraded.
    """
    raw = os.getenv("SOCIONICS_OPENAI_MAX_RETRIES", str(_config.DEFAULT_MAX_RETRIES))
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise AdapterError("SOCIONICS_OPENAI_MAX_RETRIES is invalid", code="provider_configuration_error") from exc
    if not 0 <= value <= 5:
        raise AdapterError("SOCIONICS_OPENAI_MAX_RETRIES is outside the supported range", code="provider_configuration_error")
    if value > 1:
        observe("provider", "retries_gt_1")
    return value
