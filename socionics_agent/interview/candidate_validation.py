"""Validate extraction metadata before deciding between a draft and a fact."""

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JSONSchemaValidationError

from ..errors import SchemaError
from ..facts import (
    AuxiliarySignals, FACT_CANDIDATE_KINDS, FACT_VERIFICATION_STATUSES,
    _FACT_FIELDS, _identifier, _strings, _text,
)
from .diagnostics import observe
from .progress import EVENT_FIELDS


_LATIN_RUN_RE = re.compile(r"[A-Za-z]{4,}")
_CJK_RE = re.compile(r"[一-鿿㐀-䶿]")
_KEY_RE = re.compile(r"[a-z_]{1,40}")
_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)


def warn_non_user_language(text: Any, *, field: str) -> None:
    """Observe (never raise) when extracted text looks translated to English.

    Heuristic: at least one run of 4+ consecutive Latin letters and a CJK
    character ratio (over all letters) below 0.3. This is an
    observability-only signal -- it never rejects or mutates the candidate.
    """

    if not isinstance(text, str) or not text:
        return
    if not _LATIN_RUN_RE.search(text):
        return
    letters = _LETTER_RE.findall(text)
    if not letters:
        return
    cjk_count = len(_CJK_RE.findall(text))
    if cjk_count / len(letters) < 0.3:
        observe("extraction", f"non_user_language:{field}")


def normalize_provider_payload(payload):
    """Default optional representation only; kind, identity and sources stay strict."""
    value = dict(payload)
    changed = False
    filtered = False
    candidates = value.get("candidates")
    if not isinstance(candidates, list):
        return value
    result = []
    for raw in candidates:
        if not isinstance(raw, Mapping):
            result.append(raw)
            continue
        candidate = dict(raw)
        for key, default in {"field_confidence": [], "missing_fields": [], "conflict_hints": [],
                             "confirmation_questions": [], "extraction_confidence": None,
                             "auxiliary_signals": None, "life_domain": None,
                             "element_observations": []}.items():
            if key not in candidate:
                candidate[key] = default
                changed = True
        if candidate.get("element_observations") is None:
            candidate["element_observations"] = []
            changed = True
        # The model often lists invented field names (time_context, location...)
        # in missing_fields / field_confidence. Only the four event fields mean
        # anything here, and fact completeness is judged from the fact itself,
        # so unknown names are dropped rather than failing the whole turn
        # (observed 2026-11-30: 9 of 13 DeepSeek calls failed on this alone).
        missing = candidate.get("missing_fields")
        if isinstance(missing, list) and any(isinstance(n, str) and n not in EVENT_FIELDS for n in missing):
            candidate["missing_fields"] = [n for n in missing if not isinstance(n, str) or n in EVENT_FIELDS]
            filtered = True
        confidence = candidate.get("field_confidence")
        if isinstance(confidence, list) and any(
            isinstance(e, Mapping) and isinstance(e.get("field"), str) and e["field"] not in _FACT_FIELDS
            for e in confidence
        ):
            candidate["field_confidence"] = [
                e for e in confidence
                if not (isinstance(e, Mapping) and isinstance(e.get("field"), str) and e["field"] not in _FACT_FIELDS)
            ]
            filtered = True
        fact = candidate.get("fact")
        if isinstance(fact, Mapping):
            fact = dict(fact)
            for key, default in {"situation": None, "actual_action": None, "outcome": None,
                                 "decision_factors": [], "alternative_explanations": [],
                                 "counterevidence": [], "raw_narrative": None,
                                 "conversation_id": None, "evidence_grade": "ungraded"}.items():
                if key not in fact:
                    fact[key] = default
                    changed = True
            candidate["fact"] = fact
        result.append(candidate)
    value["candidates"] = result
    if changed:
        observe("extraction", "optional_representation_defaults")
    if filtered:
        observe("extraction", "unknown_metadata_names_dropped")
    return value


def validate_provider_payload(payload: Mapping[str, Any], schema: Mapping[str, Any]) -> None:
    """Validate the essential JSON wire contract after optional normalization.

    Structured fact APIs are separate; they do not use the provider's JSON shape.
    Reject non-JSON values as well, notably NaN and infinity accepted by Python's
    permissive JSON decoder but not by the provider contract.
    """
    try:
        json.dumps(payload, allow_nan=False)
        Draft202012Validator(schema).validate(payload)
    except JSONSchemaValidationError as exc:
        # Path and rule are schema-defined structure, never provider text.
        where = ".".join(str(part) if isinstance(part, int) or _KEY_RE.fullmatch(part) else "*" for part in exc.absolute_path) or "root"
        raise SchemaError(
            f"schema {where}:{exc.validator}"
        ) from exc
    except (ValueError, TypeError) as exc:
        raise SchemaError("fact provider output does not match its JSON schema") from exc


def _probability(value: Any) -> None:
    if type(value) not in (float, int) or not 0 <= value <= 1:
        raise SchemaError("candidate confidence must be between zero and one")


def validate_candidate_payload(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Partial facts may omit content, never candidate/provenance validation."""
    candidate = dict(raw)
    _identifier(candidate.get("candidate_id"), "candidate_id")
    if candidate.get("candidate_kind", "event_fact") not in FACT_CANDIDATE_KINDS:
        raise SchemaError("invalid candidate kind")
    confidence = candidate.get("field_confidence", {})
    if isinstance(confidence, Sequence) and not isinstance(confidence, (str, bytes)):
        mapped = {}
        for entry in confidence:
            if not isinstance(entry, Mapping) or set(entry) != {"field", "confidence"}:
                raise SchemaError("invalid field confidence entry")
            name = entry["field"]
            if not isinstance(name, str) or name in mapped:
                raise SchemaError("invalid or duplicate field confidence name")
            mapped[name] = entry["confidence"]
        confidence = mapped
    if not isinstance(confidence, Mapping):
        raise SchemaError("field confidence must be a mapping or entry list")
    for name, value in confidence.items():
        if name not in _FACT_FIELDS:
            raise SchemaError("unknown confidence field")
        _probability(value)
    candidate["field_confidence"] = dict(confidence)
    for name in ("missing_fields", "conflict_hints", "confirmation_questions"):
        values = candidate.get(name, ())
        if not isinstance(values, (list, tuple)):
            raise SchemaError("candidate metadata lists must be arrays")
        _strings(values, name)
    if candidate.get("extraction_confidence") is not None:
        _probability(candidate["extraction_confidence"])
    if candidate.get("auxiliary_signals") is not None:
        AuxiliarySignals.from_dict(candidate["auxiliary_signals"])
    if candidate.get("raw_narrative") is not None:
        _text(candidate["raw_narrative"], "raw_narrative")
    fact = candidate.get("fact")
    if not isinstance(fact, Mapping):
        raise SchemaError("candidate fact must be an object")
    _identifier(fact.get("event_id"), "event_id")
    for name in ("situation", "actual_action", "outcome", "raw_narrative", "created_at", "updated_at"):
        if fact.get(name) is not None:
            _text(fact[name], name)
    for name in ("decision_factors", "source_turns", "alternative_explanations", "counterevidence"):
        values = fact.get(name, ())
        if not isinstance(values, (list, tuple)):
            raise SchemaError("fact lists must be arrays")
        _strings(values, name)
    if fact.get("verification_status", "candidate") not in FACT_VERIFICATION_STATUSES:
        raise SchemaError("invalid verification status")
    if fact.get("conversation_id") is not None:
        _identifier(fact["conversation_id"], "conversation_id")
    _text(fact.get("evidence_grade", "ungraded"), "evidence_grade")
    revision = fact.get("revision", 1)
    if type(revision) is not int or revision < 1:
        raise SchemaError("invalid fact revision")
    if fact.get("supersedes_event_id") is not None:
        _identifier(fact["supersedes_event_id"], "supersedes_event_id")
        if fact["supersedes_event_id"] == fact["event_id"]:
            raise SchemaError("fact cannot supersede itself")
    return candidate
