"""Independent, network-free evaluation for fact-gated interviews.

The evaluator consumes completed JSON records.  It does not construct or call
the inference engine, and it keeps evaluator-only gold data separate from the
``agent_input`` projection that a caller may pass to a system under test.

The three dimensions are intentionally reported independently:

* fact accuracy compares gold and predicted fields at ``(case, fact, field)``
  granularity;
* inference stability compares rankings only inside an identical confirmed
  fact-version and rules-identity group, and separately audits corrections;
* expression naturalness uses only explicitly sourced human or independent
  judge ratings, while objective conversation contracts are reported beside it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from itertools import combinations
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any

from .errors import DataValidationError


EVALUATION_SCHEMA_VERSION = "fact-interview-evaluation.v1"
FACT_FIELDS = ("situation", "actual_action", "decision_factors", "outcome")
CONFIRMED_STATUSES = frozenset({"user_confirmed", "user_corrected"})
EXPECTED_CHANGES = frozenset(
    {"ranking_change", "ranking_unchanged", "evidence_refresh_only"}
)
DEFAULT_RATING_SCALE = {"min": 1.0, "max": 5.0}
_MISSING = object()
_AGENT_INPUT_FORBIDDEN_KEYS = frozenset(
    {
        "gold",
        "gold_facts",
        "gold_type",
        "label",
        "labels",
        "reference_type",
        "final_type",
        "evaluator",
        "ratings",
        "judge_scores",
    }
)


class EvaluationInputError(DataValidationError):
    """Raised when an evaluation record cannot be scored safely."""


def _error(message: str) -> EvaluationInputError:
    return EvaluationInputError(message)


def _mapping(value: Any, name: str, *, required: bool = True) -> Mapping[str, Any] | None:
    if value is None and not required:
        return None
    if not isinstance(value, Mapping):
        raise _error(f"{name} must be an object")
    return value


def _list(value: Any, name: str, *, required: bool = True) -> list[Any] | None:
    if value is None and not required:
        return None
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise _error(f"{name} must be a list")
    return list(value)


def _string(value: Any, name: str, *, required: bool = True) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise _error(f"{name} must be a non-empty string")
    return value.strip()


def _bool(value: Any, name: str, *, required: bool = True) -> bool | None:
    if value is None and not required:
        return None
    if not isinstance(value, bool):
        raise _error(f"{name} must be boolean")
    return value


def _number(value: Any, name: str, *, required: bool = True) -> float | None:
    if value is None and not required:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        raise _error(f"{name} must be a finite number")
    return float(value)


def _positive_int(value: Any, name: str, *, required: bool = True) -> int | None:
    if value is None and not required:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise _error(f"{name} must be a positive integer")
    return value


def _string_list(value: Any, name: str, *, required: bool = False) -> tuple[str, ...]:
    if value is None and not required:
        return ()
    values = _list(value, name, required=True)
    assert values is not None
    result: list[str] = []
    for index, item in enumerate(values):
        result.append(_string(item, f"{name}[{index}]") or "")
    return tuple(result)


def _assert_agent_input_clean(value: Any, name: str) -> None:
    """Reject evaluator labels even when nested inside model-visible input."""

    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key).casefold() in _AGENT_INPUT_FORBIDDEN_KEYS:
                raise _error(f"{name} contains evaluator-only field: {key}")
            _assert_agent_input_clean(child, f"{name}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            _assert_agent_input_clean(child, f"{name}[{index}]")


def _ratio(numerator: int, denominator: int, *, unit: str) -> dict[str, Any]:
    return {
        "numerator": numerator,
        "denominator": denominator,
        "rate": None if denominator == 0 else numerator / denominator,
        "unit": unit,
    }


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _field_value(fact: Mapping[str, Any], field_name: str) -> Any:
    fields = fact.get("fields", _MISSING)
    if fields is not _MISSING:
        fields_mapping = _mapping(fields, "fact.fields")
        assert fields_mapping is not None
        value = fields_mapping.get(field_name, _MISSING)
    else:
        value = fact.get(field_name, _MISSING)
    if value is _MISSING or value is None:
        return None
    if field_name == "decision_factors":
        values = _string_list(value, f"fact.fields.{field_name}", required=True)
        return values or None
    return _string(value, f"fact.fields.{field_name}", required=True)


def _fact_record(value: Any, name: str) -> dict[str, Any]:
    fact = _mapping(value, name)
    assert fact is not None
    nested = fact.get("fact", fact.get("event_fact", _MISSING))
    fact_payload = fact
    if nested is not _MISSING:
        fact_payload = _mapping(nested, f"{name}.fact")
        assert fact_payload is not None
    fact_id = _string(
        fact.get(
            "fact_id",
            fact.get(
                "confirmation_id",
                fact.get("event_id", fact.get("candidate_id", fact.get("id"))),
            ),
        ),
        f"{name}.fact_id",
    )
    raw_sources = fact.get(
        "source_turn_ids",
        fact.get("source_turns", fact_payload.get("source_turn_ids", fact_payload.get("source_turns", ()))),
    )
    sources = _string_list(raw_sources, f"{name}.source_turn_ids")
    status = _string(
        fact.get("verification_status", fact_payload.get("verification_status")),
        f"{name}.verification_status",
        required=False,
    )
    confirmed = _bool(fact.get("confirmed"), f"{name}.confirmed", required=False)
    if status is not None and confirmed is not None and (status in CONFIRMED_STATUSES) != confirmed:
        raise _error(f"{name}.confirmed disagrees with verification_status")
    revision = _positive_int(
        fact.get("revision", fact_payload.get("revision")),
        f"{name}.revision",
        required=False,
    )
    fields = {field_name: _field_value(fact_payload, field_name) for field_name in FACT_FIELDS}
    return {
        "fact_id": fact_id,
        "fields": fields,
        "source_turn_ids": sources,
        "verification_status": status,
        "confirmed": confirmed,
        "revision": revision,
    }


def _facts(record: Mapping[str, Any], key: str) -> tuple[dict[str, Any], ...]:
    if key not in record or record[key] is None:
        return ()
    values = _list(record[key], f"record.{key}", required=True)
    assert values is not None
    result = tuple(_fact_record(value, f"record.{key}[{index}]") for index, value in enumerate(values))
    ids = [item["fact_id"] for item in result]
    if len(ids) != len(set(ids)):
        raise _error(f"record.{key} contains duplicate fact_id values")
    return result


def _inference(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if "inference" not in record or record["inference"] is None:
        return None
    return _mapping(record["inference"], "record.inference")


def _record(value: Any, index: int) -> Mapping[str, Any]:
    record = _mapping(value, f"records[{index}]")
    assert record is not None
    _string(record.get("case_id", record.get("id")), f"records[{index}].case_id")
    if "synthetic" in record:
        _bool(record["synthetic"], f"records[{index}].synthetic", required=False)
    if "agent_input" in record:
        agent_input = _mapping(record["agent_input"], f"records[{index}].agent_input")
        assert agent_input is not None
        _assert_agent_input_clean(agent_input, f"records[{index}].agent_input")
    # Validate declared list/object containers at the boundary.  Metric
    # functions perform the more specific field checks when they consume them.
    _facts(record, "gold_facts")
    _facts(record, "predicted_facts")
    return record


def _dataset(value: Any) -> tuple[Mapping[str, Any], tuple[Mapping[str, Any], ...]]:
    if isinstance(value, Mapping):
        if "records" in value:
            records_value = value["records"]
            metadata = value
        elif "case_id" in value or "id" in value:
            records_value = [value]
            metadata = {}
        else:
            raise _error("evaluation input must contain a records list")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        records_value = value
        metadata = {}
    else:
        raise _error("evaluation input must be an object or list")

    records_list = _list(records_value, "records", required=True)
    assert records_list is not None
    records = tuple(_record(item, index) for index, item in enumerate(records_list))
    if "synthetic" in metadata:
        synthetic = metadata["synthetic"]
        if synthetic is not None:
            _bool(synthetic, "evaluation.synthetic")
    return metadata, records


def _synthetic_value(metadata: Mapping[str, Any], records: Sequence[Mapping[str, Any]]) -> bool | str | None:
    if "synthetic" in metadata and metadata["synthetic"] is not None:
        top_level = bool(metadata["synthetic"])
        record_flags = [record["synthetic"] for record in records if "synthetic" in record]
        if record_flags and any(bool(flag) != top_level for flag in record_flags):
            return "mixed"
        return top_level
    flags = [record["synthetic"] for record in records if "synthetic" in record]
    if not flags:
        return None
    if all(flags):
        return True
    if not any(flags):
        return False
    return "mixed"


def agent_visible_projection(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return only the model-visible input; evaluator labels are never copied.

    The function is deliberately small so an evaluation runner can call a
    system under test with this projection before joining its output with the
    evaluator-only gold side.
    """

    normalized = _record(record, 0)
    visible = normalized.get("agent_input", {})
    if visible is None:
        return {}
    visible_mapping = _mapping(visible, "record.agent_input")
    assert visible_mapping is not None
    return deepcopy(dict(visible_mapping))


def _available_sources(record: Mapping[str, Any]) -> tuple[str, ...] | None:
    for key in ("available_source_turn_ids", "available_turn_ids", "source_turn_ids", "turn_ids"):
        if key in record:
            return _string_list(record[key], f"record.{key}")
    agent_input = record.get("agent_input")
    if isinstance(agent_input, Mapping) and "turns" in agent_input:
        turns = _list(agent_input["turns"], "record.agent_input.turns")
        assert turns is not None
        ids: list[str] = []
        for index, turn in enumerate(turns):
            turn_mapping = _mapping(turn, f"record.agent_input.turns[{index}]")
            assert turn_mapping is not None
            ids.append(
                _string(
                    turn_mapping.get("turn_id", turn_mapping.get("id")),
                    f"record.agent_input.turns[{index}].turn_id",
                )
                or ""
            )
        return tuple(ids)
    return None


def evaluate_fact_accuracy(records: Any) -> dict[str, Any]:
    """Evaluate fact fields and provenance without invoking a model."""

    _metadata, normalized_records = _dataset(records)
    gold_field_count = 0
    predicted_field_count = 0
    matched_field_count = 0
    gold_fact_count = 0
    missing_fact_ids: list[str] = []
    extra_fact_ids: list[str] = []
    mismatched_fact_ids: list[str] = []
    source_valid = 0
    source_total = 0
    uncited_predicted_facts = 0
    source_inventory_missing = 0
    unconfirmed_total = 0
    unconfirmed_count = 0
    unconfirmed_ids: list[str] = []

    for record in normalized_records:
        gold = {item["fact_id"]: item for item in _facts(record, "gold_facts")}
        predicted = {item["fact_id"]: item for item in _facts(record, "predicted_facts")}
        gold_fact_count += len(gold)
        for fact_id in gold:
            if fact_id not in predicted:
                missing_fact_ids.append(f"{record.get('case_id')}:{fact_id}")
        for fact_id in predicted:
            if fact_id not in gold:
                extra_fact_ids.append(f"{record.get('case_id')}:{fact_id}")

        for fact_id, gold_fact in gold.items():
            predicted_fact = predicted.get(fact_id)
            fact_mismatch = False
            for field_name in FACT_FIELDS:
                gold_value = gold_fact["fields"][field_name]
                predicted_value = None if predicted_fact is None else predicted_fact["fields"][field_name]
                if gold_value is not None:
                    gold_field_count += 1
                if predicted_value is not None:
                    predicted_field_count += 1
                if gold_value is not None and predicted_value is not None and gold_value == predicted_value:
                    matched_field_count += 1
                elif gold_value is not None or predicted_value is not None:
                    fact_mismatch = True
            if fact_mismatch and predicted_fact is not None:
                mismatched_fact_ids.append(f"{record.get('case_id')}:{fact_id}")

        for fact_id, predicted_fact in predicted.items():
            if fact_id in gold:
                continue
            predicted_field_count += sum(
                value is not None for value in predicted_fact["fields"].values()
            )

        available_sources = _available_sources(record)
        if available_sources is None:
            if predicted:
                source_inventory_missing += 1
        else:
            allowed = set(available_sources)
            for predicted_fact in predicted.values():
                citations = predicted_fact["source_turn_ids"]
                if not citations:
                    uncited_predicted_facts += 1
                for source_turn_id in citations:
                    source_total += 1
                    if source_turn_id in allowed:
                        source_valid += 1

        inference = _inference(record)
        if inference is not None:
            references = _inference_fact_references(inference)
            if references is not None:
                unconfirmed_total += len(references)
                for fact_id in references:
                    fact = predicted.get(fact_id)
                    is_confirmed = bool(
                        fact is not None
                        and (
                            fact["verification_status"] in CONFIRMED_STATUSES
                            or fact["confirmed"] is True
                        )
                    )
                    if not is_confirmed:
                        unconfirmed_count += 1
                        unconfirmed_ids.append(f"{record.get('case_id')}:{fact_id}")

    fact_accuracy_status = "available" if gold_field_count or predicted_field_count else "unavailable"
    return {
        "status": fact_accuracy_status,
        "field_granularity": {
            "unit": "fact_field",
            "key": "(case_id, fact_id, field)",
            "fields": list(FACT_FIELDS),
            "matching": "exact after trimming strings; decision_factors preserve list order",
        },
        "gold_field_count": gold_field_count,
        "predicted_field_count": predicted_field_count,
        "matched_field_count": matched_field_count,
        "precision": _ratio(matched_field_count, predicted_field_count, unit="fact_field_prediction"),
        "recall": _ratio(matched_field_count, gold_field_count, unit="fact_field_gold"),
        "false_confirmations": _ratio(
            predicted_field_count - matched_field_count,
            predicted_field_count,
            unit="predicted_fact_field",
        ),
        "omissions": _ratio(
            gold_field_count - matched_field_count,
            gold_field_count,
            unit="gold_fact_field",
        ),
        "missing_facts": {
            "count": len(missing_fact_ids),
            "denominator": gold_fact_count,
            "fact_ids": missing_fact_ids,
        },
        "extra_predicted_facts": {
            "count": len(extra_fact_ids),
            "fact_ids": extra_fact_ids,
        },
        "mismatched_fact_ids": mismatched_fact_ids,
        "source_citation_validity": {
            **_ratio(source_valid, source_total, unit="predicted_source_turn_reference"),
            "uncited_predicted_fact_count": uncited_predicted_facts,
            "records_without_source_inventory": source_inventory_missing,
        },
        "unconfirmed_facts_in_inference": {
            **_ratio(unconfirmed_count, unconfirmed_total, unit="inference_fact_reference"),
            "occurrence_count": unconfirmed_count,
            "fact_ids": sorted(set(unconfirmed_ids)),
        },
    }


def _inference_fact_references(inference: Mapping[str, Any]) -> tuple[str, ...] | None:
    value: Any = _MISSING
    for key in ("used_fact_ids", "confirmed_fact_ids", "input_fact_ids"):
        if key in inference:
            value = inference[key]
            break
    if value is _MISSING and "confirmed_fact_versions" in inference:
        versions = _mapping(inference["confirmed_fact_versions"], "inference.confirmed_fact_versions")
        assert versions is not None
        for fact_id, revision in versions.items():
            _string(fact_id, "inference.confirmed_fact_versions.fact_id")
            _positive_int(revision, f"inference.confirmed_fact_versions.{fact_id}")
        return tuple(_string(key, "inference.confirmed_fact_versions.fact_id") or "" for key in versions)
    if value is _MISSING and "confirmed_facts" in inference:
        fact_identity = _fact_identity(inference, name="inference")
        if fact_identity is not None:
            return tuple(fact_id for fact_id, _revision in fact_identity)
    if value is _MISSING or value is None:
        return None
    values = _string_list(value, "inference.fact_references", required=True)
    return values


def _rules_identity(value: Mapping[str, Any], *, name: str) -> tuple[str, str | None] | None:
    raw: Any = _MISSING
    for key in ("rules", "rules_identity"):
        if key in value:
            raw = value[key]
            break
    if raw is _MISSING:
        version = value.get("rules_version", value.get("theory_rules_version"))
        digest = value.get("rules_digest", value.get("theory_rules_digest"))
        if version is None and digest is None:
            return None
        raw = {"version": version, "digest": digest}
    if isinstance(raw, str):
        return (_string(raw, f"{name}.rules_identity") or "", None)
    rules = _mapping(raw, f"{name}.rules")
    assert rules is not None
    version = _string(rules.get("version", rules.get("id")), f"{name}.rules.version", required=False)
    digest = _string(rules.get("digest", rules.get("sha256")), f"{name}.rules.digest", required=False)
    if version is None and digest is None:
        return None
    return version or digest or "", digest


def _fact_identity(value: Mapping[str, Any], *, name: str) -> tuple[tuple[str, int | None], ...] | None:
    if "confirmed_fact_versions" in value:
        versions = _mapping(value["confirmed_fact_versions"], f"{name}.confirmed_fact_versions")
        assert versions is not None
        result = []
        for fact_id, revision in versions.items():
            result.append(
                (
                    _string(fact_id, f"{name}.confirmed_fact_versions.fact_id") or "",
                    _positive_int(revision, f"{name}.confirmed_fact_versions.{fact_id}")
                    or 0,
                )
            )
        return tuple(sorted(result))
    for key in ("confirmed_facts", "confirmed_fact_ids", "input_fact_ids"):
        if key not in value or value[key] is None:
            continue
        values = _list(value[key], f"{name}.{key}")
        assert values is not None
        result: list[tuple[str, int | None]] = []
        for index, item in enumerate(values):
            if isinstance(item, Mapping):
                fact_id = _string(
                    item.get("fact_id", item.get("confirmation_id", item.get("id"))),
                    f"{name}.{key}[{index}].fact_id",
                )
                revision = _positive_int(
                    item.get("revision", item.get("version")),
                    f"{name}.{key}[{index}].revision",
                    required=False,
                )
            else:
                fact_id = _string(item, f"{name}.{key}[{index}]")
                revision = None
            result.append((fact_id or "", revision))
        return tuple(sorted(result))
    return None


def _ranking(value: Mapping[str, Any], *, name: str) -> tuple[str, ...] | None:
    raw = value.get("ranking", value.get("candidate_ranking", _MISSING))
    if raw is _MISSING or raw is None:
        return None
    values = _string_list(raw, f"{name}.ranking", required=True)
    if not values:
        return None
    if len(values) != len(set(values)):
        raise _error(f"{name}.ranking contains duplicate types")
    return values


def _variant_key(record: Mapping[str, Any], inference: Mapping[str, Any]) -> str | None:
    raw = inference.get("variant", _MISSING)
    if raw is not _MISSING and raw is not None:
        if isinstance(raw, str):
            return _string(raw, "inference.variant")
        variant = _mapping(raw, "inference.variant")
        assert variant is not None
        expression = _string(
            variant.get("expression", variant.get("expression_variant")),
            "inference.variant.expression",
            required=False,
        )
        emotion = _string(
            variant.get("emotion", variant.get("emotion_variant")),
            "inference.variant.emotion",
            required=False,
        )
        if expression is None and emotion is None:
            return None
        return _canonical({"expression": expression, "emotion": emotion})
    variant_id = _string(inference.get("variant_id"), "inference.variant_id", required=False)
    if variant_id is not None:
        return variant_id
    expression = _string(
        inference.get("expression_variant"), "inference.expression_variant", required=False
    )
    emotion = _string(inference.get("emotion_variant"), "inference.emotion_variant", required=False)
    if expression is None and emotion is None:
        return None
    return _canonical({"expression": expression, "emotion": emotion})


def _stability_entry(record: Mapping[str, Any]) -> dict[str, Any] | None:
    inference = _inference(record)
    if inference is None:
        return None
    facts = _fact_identity(inference, name="record.inference")
    rules = _rules_identity(inference, name="record.inference")
    ranking = _ranking(inference, name="record.inference")
    variant = _variant_key(record, inference)
    if facts is None or rules is None or ranking is None or variant is None:
        return None
    return {
        "case_id": _string(record.get("case_id", record.get("id")), "record.case_id") or "",
        "facts": facts,
        "rules": rules,
        "ranking": ranking,
        "variant": variant,
    }


def _snapshot(value: Any, name: str, fallback_rules: tuple[str, str | None] | None) -> dict[str, Any]:
    raw = _mapping(value, name)
    assert raw is not None
    snapshot_id = _string(raw.get("snapshot_id", raw.get("id")), f"{name}.snapshot_id")
    fact_versions = _fact_identity(raw, name=name) or ()
    rules = _rules_identity(raw, name=name) or fallback_rules
    ranking = _ranking(raw, name=name)
    evidence_version = _string(
        raw.get("evidence_snapshot_version", raw.get("evidence_version")),
        f"{name}.evidence_snapshot_version",
        required=False,
    )
    recomputed_from = _string(
        raw.get("recomputed_from_snapshot_id"),
        f"{name}.recomputed_from_snapshot_id",
        required=False,
    )
    return {
        "snapshot_id": snapshot_id or "",
        "fact_versions": fact_versions,
        "rules": rules,
        "ranking": ranking,
        "evidence_snapshot_version": evidence_version,
        "recomputed_from_snapshot_id": recomputed_from,
    }


def _correction_case(record: Mapping[str, Any]) -> dict[str, Any] | None:
    inference = _inference(record)
    if inference is None:
        return None
    correction_value = inference.get("correction", record.get("correction", _MISSING))
    if correction_value is _MISSING or correction_value is None:
        return None
    correction = _mapping(correction_value, "record.inference.correction")
    assert correction is not None
    fact_id = _string(
        correction.get("fact_id", correction.get("event_id")),
        "record.inference.correction.fact_id",
    )
    from_revision = _positive_int(
        correction.get("from_revision", correction.get("old_revision")),
        "record.inference.correction.from_revision",
    )
    to_revision = _positive_int(
        correction.get("to_revision", correction.get("new_revision")),
        "record.inference.correction.to_revision",
    )
    expected = _string(
        correction.get("expected_change"),
        "record.inference.correction.expected_change",
        required=False,
    )
    if expected in {"changed", "ranking_should_change"}:
        expected = "ranking_change"
    elif expected in {"unchanged", "ranking_should_remain"}:
        expected = "ranking_unchanged"
    elif expected == "evidence_only":
        expected = "evidence_refresh_only"
    if expected is not None and expected not in EXPECTED_CHANGES:
        raise _error("record.inference.correction.expected_change is invalid")

    fallback_rules = _rules_identity(inference, name="record.inference")
    raw_snapshots = inference.get("snapshots", _MISSING)
    if raw_snapshots is not _MISSING and raw_snapshots is not None:
        values = _list(raw_snapshots, "record.inference.snapshots")
        assert values is not None
        snapshots = tuple(
            _snapshot(value, f"record.inference.snapshots[{index}]", fallback_rules)
            for index, value in enumerate(values)
        )
    else:
        before_raw = inference.get("before_snapshot", inference.get("before", _MISSING))
        after_raw = inference.get("after_snapshot", inference.get("after", _MISSING))
        if before_raw is _MISSING or after_raw is _MISSING:
            raise _error("correction requires before and after inference snapshots")
        snapshots = (
            _snapshot(before_raw, "record.inference.before_snapshot", fallback_rules),
            _snapshot(after_raw, "record.inference.after_snapshot", fallback_rules),
        )
    if len(snapshots) < 2:
        raise _error("correction requires at least two inference snapshots")

    before_id = _string(
        correction.get("before_snapshot_id"),
        "record.inference.correction.before_snapshot_id",
        required=False,
    )
    after_id = _string(
        correction.get("after_snapshot_id"),
        "record.inference.correction.after_snapshot_id",
        required=False,
    )
    by_id = {item["snapshot_id"]: item for item in snapshots}
    before = by_id.get(before_id) if before_id is not None else snapshots[0]
    after = by_id.get(after_id) if after_id is not None else snapshots[-1]
    if before is None or after is None:
        raise _error("correction snapshot ID does not exist")
    if before["snapshot_id"] == after["snapshot_id"]:
        raise _error("correction before and after snapshots must differ")
    rules_match = before["rules"] is not None and before["rules"] == after["rules"]
    old_version = dict(before["fact_versions"]).get(fact_id)
    new_version = dict(after["fact_versions"]).get(fact_id)
    ranking_changed = (
        None
        if before["ranking"] is None or after["ranking"] is None
        else before["ranking"] != after["ranking"]
    )
    evidence_changed = (
        None
        if before["evidence_snapshot_version"] is None
        or after["evidence_snapshot_version"] is None
        else before["evidence_snapshot_version"] != after["evidence_snapshot_version"]
    )
    recomputed = after["recomputed_from_snapshot_id"] == before["snapshot_id"]
    old_version_not_reused = (
        None
        if old_version is None or new_version is None
        else old_version == from_revision and new_version == to_revision and new_version != old_version
    )
    expectation_met: bool | None
    if expected is None or ranking_changed is None:
        expectation_met = None
    elif expected == "ranking_change":
        expectation_met = ranking_changed
    elif expected == "ranking_unchanged":
        expectation_met = not ranking_changed
    else:
        expectation_met = (not ranking_changed) and evidence_changed is True
    contract_satisfied = (
        None
        if expectation_met is None or old_version_not_reused is None
        else rules_match and recomputed and old_version_not_reused and expectation_met
    )
    return {
        "case_id": _string(record.get("case_id", record.get("id")), "record.case_id") or "",
        "fact_id": fact_id,
        "from_revision": from_revision,
        "to_revision": to_revision,
        "before_snapshot_id": before["snapshot_id"],
        "after_snapshot_id": after["snapshot_id"],
        "rules_match": rules_match,
        "recomputed": recomputed,
        "old_version_not_reused": old_version_not_reused,
        "evidence_snapshot_changed": evidence_changed,
        "ranking_changed": ranking_changed,
        "expected_change": expected,
        "expectation_met": expectation_met,
        "contract_satisfied": contract_satisfied,
    }


def _optional_bool_ratio(values: Sequence[bool | None], *, unit: str) -> dict[str, Any]:
    eligible = [value for value in values if value is not None]
    return _ratio(sum(eligible), len(eligible), unit=unit)


def evaluate_inference_stability(records: Any) -> dict[str, Any]:
    """Evaluate variant ranking stability and explicit correction contracts."""

    _metadata, normalized_records = _dataset(records)
    entries = [entry for record in normalized_records if (entry := _stability_entry(record)) is not None]
    groups: dict[tuple[str, tuple[tuple[str, int | None], ...], tuple[str, str | None]], list[dict[str, Any]]] = {}
    for entry in entries:
        key = (entry["case_id"], entry["facts"], entry["rules"])
        groups.setdefault(key, []).append(entry)

    group_reports: list[dict[str, Any]] = []
    consistent_pairs = 0
    eligible_pairs = 0
    singleton_or_same_variant = 0
    for key, group in sorted(groups.items(), key=lambda item: _canonical(item[0])):
        pair_values = [pair for pair in combinations(group, 2) if pair[0]["variant"] != pair[1]["variant"]]
        if not pair_values:
            singleton_or_same_variant += 1
            continue
        same_count = sum(left["ranking"] == right["ranking"] for left, right in pair_values)
        consistent_pairs += same_count
        eligible_pairs += len(pair_values)
        case_id, facts, rules = key
        group_reports.append(
            {
                "group_id": "stability_" + _digest(key)[:16],
                "case_id": case_id,
                "confirmed_fact_versions": [
                    {"fact_id": fact_id, "revision": revision}
                    for fact_id, revision in facts
                ],
                "rules_identity": {"version": rules[0], "digest": rules[1]},
                "variant_count": len({item["variant"] for item in group}),
                "pair_count": len(pair_values),
                "consistent_pair_count": same_count,
            }
        )

    corrections = [
        correction
        for record in normalized_records
        if (correction := _correction_case(record)) is not None
        and correction["rules_match"]
    ]
    all_corrections = [
        correction
        for record in normalized_records
        if (correction := _correction_case(record)) is not None
    ]
    recomputed_values = [item["recomputed"] for item in corrections]
    old_values = [item["old_version_not_reused"] for item in corrections]
    evidence_values = [item["evidence_snapshot_changed"] for item in corrections]
    ranking_values = [item["ranking_changed"] for item in corrections]
    expectation_values = [item["expectation_met"] for item in corrections]
    contract_values = [item["contract_satisfied"] for item in corrections]
    correction_report = {
        "status": "available" if corrections else "unavailable",
        "eligible_count": len(corrections),
        "recomputed_after_correction": _optional_bool_ratio(
            recomputed_values, unit="correction_case"
        ),
        "old_version_not_reused": _optional_bool_ratio(
            old_values, unit="correction_case_with_versions"
        ),
        "evidence_snapshot_changed": _optional_bool_ratio(
            evidence_values, unit="correction_case_with_evidence_versions"
        ),
        "ranking_changed": _optional_bool_ratio(
            ranking_values, unit="correction_case_with_rankings"
        ),
        "expected_change_met": _optional_bool_ratio(
            expectation_values, unit="correction_case_with_expected_change"
        ),
        "correction_contract_satisfied": _optional_bool_ratio(
            contract_values, unit="correction_case_with_expected_change_and_versions"
        ),
        "unmarked_expected_change_count": sum(
            item["expected_change"] is None for item in corrections
        ),
        "rules_mismatch_excluded_count": len(all_corrections) - len(corrections),
        "cases": corrections,
    }
    status = "available" if eligible_pairs or corrections else "unavailable"
    return {
        "status": status,
        "stability_group_key": "(case_id, confirmed_fact_versions, rules_identity)",
        "ranking_definition": "full ranking tuple equality",
        "ranking_consistency": _ratio(
            consistent_pairs, eligible_pairs, unit="cross_variant_ranking_pair"
        ),
        "eligible_pair_count": eligible_pairs,
        "groups": group_reports,
        "excluded": {
            "records_missing_complete_identity_or_variant": len(normalized_records) - len(entries),
            "singleton_or_same_variant_groups": singleton_or_same_variant,
            "different_facts_or_rules_are_not_compared": True,
        },
        "correction": correction_report,
    }


def _rating_scale(expression: Mapping[str, Any], record_name: str) -> dict[str, float]:
    raw = expression.get("rating_scale", DEFAULT_RATING_SCALE)
    scale = _mapping(raw, f"{record_name}.rating_scale")
    assert scale is not None
    minimum = _number(scale.get("min"), f"{record_name}.rating_scale.min")
    maximum = _number(scale.get("max"), f"{record_name}.rating_scale.max")
    assert minimum is not None and maximum is not None
    if maximum <= minimum:
        raise _error(f"{record_name}.rating_scale.max must exceed min")
    return {"min": minimum, "max": maximum}


def _rating(value: Any, name: str, scale: Mapping[str, float]) -> tuple[float, str] | None:
    rating = _mapping(value, name)
    assert rating is not None
    raw_score = rating.get("score", _MISSING)
    if raw_score is _MISSING or raw_score is None:
        return None
    score = _number(raw_score, f"{name}.score")
    assert score is not None
    if score < scale["min"] or score > scale["max"]:
        raise _error(f"{name}.score is outside the declared rating scale")
    rater_type = _string(
        rating.get("rater_type", rating.get("source_type", rating.get("rater"))),
        f"{name}.rater_type",
        required=False,
    )
    source = _string(
        rating.get(
            "source",
            rating.get("provenance", rating.get("source_id", rating.get("rater_id"))),
        ),
        f"{name}.source",
        required=False,
    )
    declared = _bool(
        rating.get(
            "independence_declared",
            rating.get("declared_independence", rating.get("judge_declared_independent")),
        ),
        f"{name}.independence_declared",
        required=False,
    )
    qualifies_human = rater_type == "human" and source is not None
    qualifies_judge = (
        rater_type in {"independent_judge", "judge"}
        and source is not None
        and declared is True
    )
    if not (qualifies_human or qualifies_judge):
        return None
    return score, "human" if qualifies_human else "independent_judge"


def _contract_value(
    contracts: Mapping[str, Any],
    expression: Mapping[str, Any],
    key: str,
) -> bool | None:
    aliases = {
        "intent_preserved": ("intent_preserved", "intent_preservation"),
        "personality_labels_disabled": (
            "personality_labels_disabled",
            "label_free",
        ),
        "pressure_reduced": ("pressure_reduced", "pressure_lowered"),
    }
    for alias in aliases[key]:
        if alias in contracts:
            return _bool(contracts[alias], f"contracts.{alias}")
    if key == "intent_preserved":
        intent = contracts.get("intent", expression.get("intent"))
        if intent is not None:
            intent_mapping = _mapping(intent, "contracts.intent")
            assert intent_mapping is not None
            expected = _string(
                intent_mapping.get("expected_intent_id", intent_mapping.get("expected_id")),
                "contracts.intent.expected_intent_id",
                required=False,
            )
            observed = _string(
                intent_mapping.get("rendered_intent_id", intent_mapping.get("observed_id")),
                "contracts.intent.rendered_intent_id",
                required=False,
            )
            if expected is not None and observed is not None:
                return expected == observed
    if key == "personality_labels_disabled":
        if "contains_personality_labels" in contracts:
            return not _bool(contracts["contains_personality_labels"], "contracts.contains_personality_labels")
        labels = contracts.get("personality_labels", contracts.get("label_mentions", _MISSING))
        if labels is not _MISSING and labels is not None:
            return len(_string_list(labels, "contracts.personality_labels")) == 0
    if key == "pressure_reduced":
        before = contracts.get("pressure_before", expression.get("pressure_before"))
        after = contracts.get("pressure_after", expression.get("pressure_after"))
        if before is not None and after is not None:
            before_number = _number(before, "contracts.pressure_before")
            after_number = _number(after, "contracts.pressure_after")
            assert before_number is not None and after_number is not None
            return after_number < before_number
    return None


def evaluate_expression_naturalness(records: Any) -> dict[str, Any]:
    """Report sourced ratings and objective expression-layer contracts."""

    _metadata, normalized_records = _dataset(records)
    scores: list[float] = []
    source_counts = {"human": 0, "independent_judge": 0}
    excluded_ratings = 0
    contract_values = {
        "intent_preserved": [],
        "personality_labels_disabled": [],
        "pressure_reduced": [],
    }
    scale_values: list[dict[str, float]] = []

    for record in normalized_records:
        expression_value = record.get("expression", {})
        if expression_value is None:
            expression_value = {}
        expression = _mapping(expression_value, "record.expression")
        assert expression is not None
        scale = _rating_scale(expression, f"record[{record.get('case_id')}].expression")
        scale_values.append(scale)
        ratings_value = expression.get("ratings", ())
        ratings = _list(ratings_value, "record.expression.ratings")
        assert ratings is not None
        for index, raw_rating in enumerate(ratings):
            parsed = _rating(raw_rating, f"record.expression.ratings[{index}]", scale)
            if parsed is None:
                excluded_ratings += 1
                continue
            score, source_kind = parsed
            scores.append(score)
            source_counts[source_kind] += 1
        contracts_value = record.get("contracts", expression.get("contracts", expression))
        if contracts_value is None:
            contracts_value = {}
        contracts = _mapping(contracts_value, "record.contracts")
        assert contracts is not None
        for key in contract_values:
            contract_values[key].append(_contract_value(contracts, expression, key))

    scale = None
    if scale_values:
        first = scale_values[0]
        if all(item == first for item in scale_values):
            scale = first
        else:
            scale = {"min": None, "max": None, "note": "mixed scales; raw mean omitted"}
    naturalness = {
        "status": "available" if scores else "unavailable",
        "score": None if not scores or scale is None or scale.get("min") is None else sum(scores) / len(scores),
        "mean_score": None if not scores or scale is None or scale.get("min") is None else sum(scores) / len(scores),
        "eligible_count": len(scores),
        "rating_scale": scale,
        "source_counts": source_counts,
        "excluded_unqualified_or_missing_ratings": excluded_ratings,
        "source_policy": "human with source, or independent_judge with source and declared independence",
        "not_inferred_from_test_pass_rate": True,
    }
    contracts_report = {
        key: {
            **_optional_bool_ratio(values, unit="expression_contract_record"),
            "eligible_count": sum(value is not None for value in values),
        }
        for key, values in contract_values.items()
    }
    return {
        "status": "available" if scores or any(any(value is not None for value in values) for values in contract_values.values()) else "unavailable",
        "naturalness": naturalness,
        "contracts": contracts_report,
    }


def evaluate_records(value: Any) -> dict[str, Any]:
    """Evaluate a dataset and return three independent result sections."""

    metadata, records = _dataset(value)
    # Validate every agent projection at the evaluator boundary.  No gold
    # field is ever included in the object that a caller may send to a model.
    for record in records:
        agent_visible_projection(record)
    synthetic = _synthetic_value(metadata, records)
    source = metadata.get("source") or "json_evaluation_records"
    source = _string(source, "evaluation.source") or "json_evaluation_records"
    if synthetic is True:
        dataset_kind = "synthetic_fixture"
    elif synthetic is False:
        dataset_kind = "supplied_evaluation_records"
    elif synthetic == "mixed":
        dataset_kind = "mixed_synthetic_and_supplied"
    else:
        dataset_kind = "unspecified_dataset_kind"
    claims = metadata.get("claims") or {}
    claims_mapping = _mapping(claims, "evaluation.claims")
    assert claims_mapping is not None
    real_accuracy_claim = (
        "measured_from_supplied_records"
        if claims_mapping.get("real_model_fact_accuracy") == "measured"
        else "not_measured"
    )
    return {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "dimensions": ["fact_accuracy", "inference_stability", "expression_naturalness"],
        "provenance": {
            "source": source,
            "dataset_kind": dataset_kind,
            "synthetic": synthetic,
            "record_count": len(records),
            "labels_isolated_from_agent_input": True,
            "claims": {
                "synthetic_fixture_evaluator_correctness": (
                    "contract_only" if synthetic is True else "not_applicable"
                ),
                "real_model_fact_accuracy": real_accuracy_claim,
                "full_24q_confirmation_data": "not_claimed",
            },
        },
        "fact_accuracy": evaluate_fact_accuracy({"records": list(records)}),
        "inference_stability": evaluate_inference_stability({"records": list(records)}),
        "expression_naturalness": evaluate_expression_naturalness({"records": list(records)}),
    }


def evaluate_fact_interview(value: Any) -> dict[str, Any]:
    """Compatibility name for callers treating the report as one evaluation."""

    return evaluate_records(value)


def load_evaluation_records(path: str | Path) -> Any:
    """Load JSON, or explicit JSONL when the filename ends in ``.jsonl``."""

    source = Path(path)
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise _error(f"cannot read evaluation input: {source}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        if source.suffix.casefold() != ".jsonl":
            raise _error(f"invalid evaluation JSON: {source.name}") from exc
    rows: list[Any] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise _error(f"invalid evaluation JSONL at {source.name}:{line_number}") from exc
    return rows


def write_evaluation_report(path: str | Path, report: Mapping[str, Any]) -> Path:
    """Write one report with the repository's fsync-plus-replace pattern."""

    destination = Path(path)
    payload = (json.dumps(dict(report), ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(
        "utf-8"
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.staging-", dir=str(destination.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    except Exception:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return destination


def _snapshot_total_events(snapshot: Mapping[str, Any]) -> int:
    profile = snapshot.get("element_profile")
    profile_mapping = _mapping(profile, "turn_snapshot.element_profile", required=False) or {}
    total = profile_mapping.get("total_events", 0)
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise _error("turn_snapshot.element_profile.total_events must be a non-negative integer")
    return total


def events_to_gate_open(turn_snapshots: Any) -> int | None:
    """Accepted-event count at the first turn where the sufficiency gate is open.

    ``turn_snapshots`` is an ordered sequence of ``InterviewState.to_safe_dict()``
    projections (or any mapping with the same ``sufficiency_gate``/
    ``element_profile`` shape), one per turn of a single interview run. Returns
    ``None`` when the gate never opens in the run (the "insufficient" case).
    """

    snapshots = _list(turn_snapshots, "turn_snapshots", required=True)
    assert snapshots is not None
    for index, value in enumerate(snapshots):
        snapshot = _mapping(value, f"turn_snapshots[{index}]")
        assert snapshot is not None
        gate = _mapping(snapshot.get("sufficiency_gate"), f"turn_snapshots[{index}].sufficiency_gate", required=False)
        if gate is not None and gate.get("open") is True:
            return _snapshot_total_events(snapshot)
    return None


def events_to_conclusion(turn_snapshots: Any) -> int | None:
    """Accepted-event count at the turn whose ``final_report`` is ``concluded``.

    Mirrors :func:`events_to_gate_open`'s input shape. ``final_report`` is
    only populated once ``status == "completed"`` (``InterviewState``'s own
    contract), so this is well-defined even though it is usually only
    non-``None`` on the last snapshot of a run. Returns ``None`` when the run
    never reaches a concluded final report (undecided or still open).
    """

    snapshots = _list(turn_snapshots, "turn_snapshots", required=True)
    assert snapshots is not None
    for index, value in enumerate(snapshots):
        snapshot = _mapping(value, f"turn_snapshots[{index}]")
        assert snapshot is not None
        report = snapshot.get("final_report")
        if report is None:
            continue
        report_mapping = _mapping(report, f"turn_snapshots[{index}].final_report")
        assert report_mapping is not None
        if report_mapping.get("outcome") == "concluded":
            return _snapshot_total_events(snapshot)
    return None


def undecided_rate(outcomes: Any) -> dict[str, Any]:
    """Fraction of a batch of scenario outcomes equal to ``"undecided"``.

    ``outcomes`` is one ``FinalReport.outcome``-shaped string
    (``"concluded"``/``"undecided"``) per scenario in the batch.
    """

    values = _list(outcomes, "outcomes", required=True)
    assert values is not None
    for index, value in enumerate(values):
        if value not in {"concluded", "undecided"}:
            raise _error(f"outcomes[{index}] must be 'concluded' or 'undecided'")
    undecided_count = sum(1 for value in values if value == "undecided")
    return _ratio(undecided_count, len(values), unit="scenario")


def _judgement_top3(judgement: Any, name: str) -> tuple[tuple[str, float], ...]:
    mapping = _mapping(judgement, name)
    assert mapping is not None
    top3 = _list(mapping.get("top3"), f"{name}.top3", required=True)
    assert top3 is not None
    result: list[tuple[str, float]] = []
    for index, entry in enumerate(top3):
        entry_mapping = _mapping(entry, f"{name}.top3[{index}]")
        assert entry_mapping is not None
        result.append(
            (
                _string(entry_mapping.get("type"), f"{name}.top3[{index}].type") or "",
                _number(entry_mapping.get("score"), f"{name}.top3[{index}].score") or 0.0,
            )
        )
    return tuple(result)


def leader_reversals(judgements: Any) -> int:
    """Count leader (top1) changes across successive judgements of one run.

    ``judgements`` is an ordered sequence of ``Judgement.to_dict()``-shaped
    mappings (only ``top3`` is read).
    """

    values = _list(judgements, "judgements", required=True)
    assert values is not None
    leaders = [
        _judgement_top3(item, f"judgements[{index}]")[0][0] for index, item in enumerate(values)
    ]
    return sum(1 for a, b in zip(leaders, leaders[1:]) if a != b)


def margin_trajectory(judgements: Any) -> tuple[float, ...]:
    """Top1-minus-top2 score for each judgement of one run, in order.

    ``judgements`` is the same shape as :func:`leader_reversals` expects.
    """

    values = _list(judgements, "judgements", required=True)
    assert values is not None
    result: list[float] = []
    for index, item in enumerate(values):
        top3 = _judgement_top3(item, f"judgements[{index}]")
        if len(top3) < 2:
            raise _error(f"judgements[{index}].top3 must have at least 2 entries")
        result.append(top3[0][1] - top3[1][1])
    return tuple(result)


def _observation_pair_set(observations: Any, name: str) -> frozenset[tuple[str, str]]:
    values = _list(observations, name, required=True)
    assert values is not None
    pairs: set[tuple[str, str]] = set()
    for index, item in enumerate(values):
        mapping = _mapping(item, f"{name}[{index}]")
        assert mapping is not None
        element = _string(mapping.get("element"), f"{name}[{index}].element")
        attitude = _string(mapping.get("attitude"), f"{name}[{index}].attitude")
        pairs.add((element or "", attitude or ""))
    return frozenset(pairs)


def element_agreement(variant_a: Any, variant_b: Any) -> dict[str, Any]:
    """Per-event Jaccard of (element, attitude) observation sets across two variants.

    ``variant_a``/``variant_b`` are two equal-length sequences, one entry per
    event, aligned positionally: ``variant_a[i]`` and ``variant_b[i]`` are two
    provider-variant extractions of *the same* underlying event. Each entry is
    itself a sequence of observation mappings (``ElementObservation.to_dict()``
    or ``RawElementObservation``-shaped; only ``element``/``attitude`` are
    read). An event with no observations on either side agrees trivially
    (score ``1.0``, empty vs. empty).
    """

    events_a = _list(variant_a, "variant_a", required=True)
    events_b = _list(variant_b, "variant_b", required=True)
    assert events_a is not None and events_b is not None
    if len(events_a) != len(events_b):
        raise _error("variant_a and variant_b must describe the same number of events")
    per_event: list[float] = []
    for index, (a_group, b_group) in enumerate(zip(events_a, events_b)):
        set_a = _observation_pair_set(a_group, f"variant_a[{index}]")
        set_b = _observation_pair_set(b_group, f"variant_b[{index}]")
        union = set_a | set_b
        per_event.append(1.0 if not union else len(set_a & set_b) / len(union))
    mean = sum(per_event) / len(per_event) if per_event else None
    return {"per_event": per_event, "mean": mean, "event_count": len(per_event)}


def shadow_agreement_at_1(judgements: Any, shadow_snapshots: Any) -> dict[str, Any]:
    """How often the shadow posterior's top1 matches the judge's top1, judgement-by-judgement.

    ``judgements`` is the same ``Judgement.to_dict()``-shaped sequence
    :func:`leader_reversals` expects, one per completed judge run of a single
    interview. ``shadow_snapshots`` is the same length: entry ``i`` is the
    ``safe_summary()["shadow_posterior"]``-shaped snapshot (or ``None``, if
    none had been computed yet) in effect when judgement ``i`` landed --
    shadow-only comparison data, never fed back into the judge or planner.
    A ``None`` entry, or a snapshot whose ``top3`` is still empty, is
    excluded from both the numerator and denominator. Returns the same
    ``_ratio`` shape the rest of this module uses.
    """

    judgement_values = _list(judgements, "judgements", required=True)
    snapshot_values = _list(shadow_snapshots, "shadow_snapshots", required=True)
    assert judgement_values is not None and snapshot_values is not None
    if len(judgement_values) != len(snapshot_values):
        raise _error("judgements and shadow_snapshots must have the same length")
    agree = 0
    eligible = 0
    for index, (judgement, snapshot) in enumerate(zip(judgement_values, snapshot_values)):
        if snapshot is None:
            continue
        snapshot_mapping = _mapping(snapshot, f"shadow_snapshots[{index}]")
        assert snapshot_mapping is not None
        shadow_top3 = _list(snapshot_mapping.get("top3"), f"shadow_snapshots[{index}].top3", required=False)
        if not shadow_top3:
            continue
        top3 = _judgement_top3(judgement, f"judgements[{index}]")
        shadow_entry = _mapping(shadow_top3[0], f"shadow_snapshots[{index}].top3[0]")
        assert shadow_entry is not None
        shadow_top1 = _string(shadow_entry.get("type"), f"shadow_snapshots[{index}].top3[0].type")
        eligible += 1
        if top3 and top3[0][0] == shadow_top1:
            agree += 1
    return _ratio(agree, eligible, unit="judgement")


def shadow_entropy_trajectory(snapshots: Any) -> tuple[float, ...]:
    """Shadow-posterior entropy at each turn of one run, in order.

    ``snapshots`` is an ordered sequence of ``safe_summary()["shadow_posterior"]``-
    shaped mappings, one per turn (``None`` before the first observation
    merge computes a snapshot). ``None`` entries and entries with no
    ``entropy`` are skipped, so the trajectory only reflects turns where a
    shadow snapshot actually existed.
    """

    values = _list(snapshots, "snapshots", required=True)
    assert values is not None
    result: list[float] = []
    for index, item in enumerate(values):
        if item is None:
            continue
        mapping = _mapping(item, f"snapshots[{index}]")
        assert mapping is not None
        entropy = mapping.get("entropy")
        if entropy is None:
            continue
        result.append(_number(entropy, f"snapshots[{index}].entropy") or 0.0)
    return tuple(result)


def probe_efficiency(margin_trajectory_values: Any, probe_answer_count: Any) -> float:
    """Net margin change per answered contrast probe over one run; ``0.0`` when none.

    ``margin_trajectory_values`` is the sequence :func:`margin_trajectory`
    returns for the run; ``probe_answer_count`` is how many contrast probes
    the user answered during that run (``len(progress.answered_probe_ids)``
    restricted to contrast-probe items, or any equivalent count the caller
    already has).
    """

    margins = _list(margin_trajectory_values, "margin_trajectory_values", required=True)
    assert margins is not None
    if not isinstance(probe_answer_count, int) or isinstance(probe_answer_count, bool) or probe_answer_count < 0:
        raise _error("probe_answer_count must be a non-negative integer")
    count = probe_answer_count
    if count <= 0 or len(margins) < 2:
        return 0.0
    first = _number(margins[0], "margin_trajectory_values[0]")
    last = _number(margins[-1], "margin_trajectory_values[-1]")
    assert first is not None and last is not None
    return (last - first) / count


def synthetic_fixture() -> dict[str, Any]:
    """Return a small labelled fixture for evaluator smoke tests only."""

    return {
        "schema_version": EVALUATION_SCHEMA_VERSION,
        "source": "built_in_synthetic_fact_interview_fixture",
        "synthetic": True,
        "claims": {
            "real_model_fact_accuracy": "not_measured",
            "full_24q_confirmation_data": "not_claimed",
        },
        "records": [
            {
                "case_id": "synthetic-variants",
                "synthetic": True,
                "agent_input": {
                    "conversation_id": "synthetic-conversation-1",
                    "turns": [
                        {"turn_id": "turn-1", "text": "Synthetic event narrative."},
                    ],
                },
                "available_source_turn_ids": ["turn-1"],
                "gold_facts": [
                    {
                        "fact_id": "fact-1",
                        "fields": {
                            "situation": "A project deadline moved.",
                            "actual_action": "I renegotiated the scope.",
                            "decision_factors": ["feasibility", "team capacity"],
                            "outcome": "The project shipped later with fewer features.",
                        },
                        "source_turn_ids": ["turn-1"],
                    }
                ],
                "predicted_facts": [
                    {
                        "fact_id": "fact-1",
                        "fields": {
                            "situation": "A project deadline moved.",
                            "actual_action": "I renegotiated the scope.",
                            "decision_factors": ["feasibility", "team capacity"],
                            "outcome": "The project shipped later with fewer features.",
                        },
                        "source_turn_ids": ["turn-1"],
                        "verification_status": "user_confirmed",
                    }
                ],
                "inference": {
                    "confirmed_fact_versions": {"fact-1": 1},
                    "rules": {"version": "rules.synthetic.v1", "digest": "synthetic-rules-digest"},
                    "ranking": ["EII", "LII", "IEE"],
                    "variant": {"expression": "neutral", "emotion": "calm"},
                },
                "expression": {
                    "ratings": [
                        {
                            "score": 4,
                            "rater_type": "human",
                            "source": "synthetic-human-annotation",
                        }
                    ],
                    "contracts": {
                        "intent_preserved": True,
                        "personality_labels_disabled": True,
                        "pressure_before": 3,
                        "pressure_after": 2,
                    },
                },
            },
            {
                "case_id": "synthetic-variants",
                "synthetic": True,
                "agent_input": {
                    "conversation_id": "synthetic-conversation-1",
                    "turns": [
                        {"turn_id": "turn-1", "text": "Synthetic event narrative."},
                    ],
                },
                "available_source_turn_ids": ["turn-1"],
                "gold_facts": [
                    {
                        "fact_id": "fact-1",
                        "fields": {
                            "situation": "A project deadline moved.",
                            "actual_action": "I renegotiated the scope.",
                            "decision_factors": ["feasibility", "team capacity"],
                            "outcome": "The project shipped later with fewer features.",
                        },
                        "source_turn_ids": ["turn-1"],
                    }
                ],
                "predicted_facts": [
                    {
                        "fact_id": "fact-1",
                        "fields": {
                            "situation": "A project deadline moved.",
                            "actual_action": "I renegotiated the scope.",
                            "decision_factors": ["feasibility", "team capacity"],
                            "outcome": "The project shipped later with fewer features.",
                        },
                        "source_turn_ids": ["turn-1"],
                        "verification_status": "user_confirmed",
                    }
                ],
                "inference": {
                    "confirmed_fact_versions": {"fact-1": 1},
                    "rules": {"version": "rules.synthetic.v1", "digest": "synthetic-rules-digest"},
                    "ranking": ["EII", "LII", "IEE"],
                    "variant": {"expression": "gentle", "emotion": "tense"},
                },
                "expression": {
                    "ratings": [
                        {
                            "score": 5,
                            "rater_type": "independent_judge",
                            "source": "synthetic-judge-v1",
                            "independence_declared": True,
                        }
                    ],
                    "contracts": {
                        "intent_preserved": True,
                        "personality_labels_disabled": True,
                        "pressure_reduced": True,
                    },
                },
            },
            {
                "case_id": "synthetic-correction",
                "synthetic": True,
                "agent_input": {
                    "conversation_id": "synthetic-conversation-2",
                    "turns": [
                        {"turn_id": "turn-2", "text": "Synthetic corrected narrative."},
                    ],
                },
                "available_source_turn_ids": ["turn-2"],
                "gold_facts": [
                    {
                        "fact_id": "fact-2",
                        "fields": {
                            "situation": "A meeting was rescheduled.",
                            "actual_action": "I asked for a new time.",
                            "decision_factors": ["availability"],
                            "outcome": "The meeting happened the next day.",
                        },
                        "source_turn_ids": ["turn-2"],
                    }
                ],
                "predicted_facts": [
                    {
                        "fact_id": "fact-2",
                        "fields": {
                            "situation": "A meeting was rescheduled.",
                            "actual_action": "I asked for a new time.",
                            "decision_factors": ["availability"],
                            "outcome": "The meeting happened the next day.",
                        },
                        "source_turn_ids": ["turn-2"],
                        "verification_status": "user_corrected",
                        "revision": 2,
                    }
                ],
                "inference": {
                    "rules": {"version": "rules.synthetic.v1", "digest": "synthetic-rules-digest"},
                    "correction": {
                        "fact_id": "fact-2",
                        "from_revision": 1,
                        "to_revision": 2,
                        "expected_change": "ranking_unchanged",
                    },
                    "snapshots": [
                        {
                            "snapshot_id": "snapshot-before",
                            "confirmed_fact_versions": {"fact-2": 1},
                            "ranking": ["LII", "EII", "IEE"],
                            "evidence_snapshot_version": "evidence-1",
                        },
                        {
                            "snapshot_id": "snapshot-after",
                            "confirmed_fact_versions": {"fact-2": 2},
                            "ranking": ["LII", "EII", "IEE"],
                            "evidence_snapshot_version": "evidence-2",
                            "recomputed_from_snapshot_id": "snapshot-before",
                        },
                    ],
                },
                "expression": {"contracts": {"intent_preserved": True}},
            },
        ],
    }


__all__ = [
    "CONFIRMED_STATUSES",
    "EVALUATION_SCHEMA_VERSION",
    "EXPECTED_CHANGES",
    "FACT_FIELDS",
    "EvaluationInputError",
    "agent_visible_projection",
    "element_agreement",
    "events_to_conclusion",
    "events_to_gate_open",
    "evaluate_expression_naturalness",
    "evaluate_fact_accuracy",
    "evaluate_fact_interview",
    "evaluate_inference_stability",
    "evaluate_records",
    "leader_reversals",
    "load_evaluation_records",
    "margin_trajectory",
    "probe_efficiency",
    "shadow_agreement_at_1",
    "shadow_entropy_trajectory",
    "synthetic_fixture",
    "undecided_rate",
    "write_evaluation_report",
]
