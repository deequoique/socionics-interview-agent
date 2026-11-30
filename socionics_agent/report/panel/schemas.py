"""JSON schemas and semantic validators for the panel's two output kinds.

The JSON schemas stay structural (types, enums, required keys) because strict
structured-output modes differ in which keywords they accept; every bound
(counts, probability ranges, lengths) is checked by the semantic validators,
which raise ``ValueError`` with a message that is reused verbatim in the
client's repair prompt.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from ...constants import SOCIONICS_TYPES

__all__ = [
    "MAX_QUOTE_CHARS",
    "MAX_REASONS",
    "MAX_REBUTTALS",
    "MAX_QUOTES_PER_REASON",
    "PROBABILITY_SUM_TOLERANCE",
    "discussion_schema",
    "round0_schema",
    "validate_discussion",
    "validate_round0",
]

MAX_REASONS = 6
MAX_QUOTES_PER_REASON = 3
MAX_QUOTE_CHARS = 200
MAX_REBUTTALS = 3
PROBABILITY_SUM_TOLERANCE = 0.01


def _top3_schema() -> dict[str, Any]:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"type": {"type": "string", "enum": list(SOCIONICS_TYPES)}, "probability": {"type": "number"}},
            "required": ["type", "probability"],
            "additionalProperties": False,
        },
    }


def _reasons_schema() -> dict[str, Any]:
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "type": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                "claim_zh": {"type": "string"},
                "quotes": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["type", "claim_zh", "quotes"],
            "additionalProperties": False,
        },
    }


def round0_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {"top3": _top3_schema(), "reasons": _reasons_schema(), "notes_zh": {"type": "string"}},
        "required": ["top3", "reasons", "notes_zh"],
        "additionalProperties": False,
    }


def discussion_schema() -> dict[str, Any]:
    nullable_string = {"type": ["string", "null"]}
    return {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": ["keep", "change"]},
            "top3": _top3_schema(),
            "changed_because": {
                "type": "object",
                "properties": {"reason_ref": nullable_string, "quote": nullable_string},
                "required": ["reason_ref", "quote"],
                "additionalProperties": False,
            },
            "rebuttals": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"reason_ref": {"type": "string"}, "comment_zh": {"type": "string"}},
                    "required": ["reason_ref", "comment_zh"],
                    "additionalProperties": False,
                },
            },
            "reasons": _reasons_schema(),
        },
        "required": ["decision", "top3", "changed_because", "rebuttals", "reasons"],
        "additionalProperties": False,
    }


def _validate_top3(top3: Any) -> None:
    if not isinstance(top3, list) or len(top3) != 3:
        raise ValueError("top3 必须恰好包含 3 个类型")
    codes = [item["type"] for item in top3]
    if len(set(codes)) != 3:
        raise ValueError("top3 中的类型必须互不相同")
    probabilities = [item["probability"] for item in top3]
    if any(not 0.0 <= value <= 1.0 for value in probabilities):
        raise ValueError("probability 必须在 0 到 1 之间")
    if any(a < b for a, b in zip(probabilities, probabilities[1:])):
        raise ValueError("probability 必须按从高到低排列")
    if sum(probabilities) > 1.0 + PROBABILITY_SUM_TOLERANCE:
        raise ValueError("三个 probability 之和不得超过 1")


def _validate_reasons(reasons: Any) -> None:
    if not isinstance(reasons, list) or len(reasons) > MAX_REASONS:
        raise ValueError(f"reasons 最多 {MAX_REASONS} 条")
    for index, reason in enumerate(reasons):
        quotes = reason["quotes"]
        if len(quotes) > MAX_QUOTES_PER_REASON:
            raise ValueError(f"reasons[{index}].quotes 最多 {MAX_QUOTES_PER_REASON} 条")
        if any(len(quote) > MAX_QUOTE_CHARS for quote in quotes):
            raise ValueError(f"reasons[{index}] 的引文不得超过 {MAX_QUOTE_CHARS} 字")


def validate_round0(output: Mapping[str, Any]) -> None:
    _validate_top3(output["top3"])
    _validate_reasons(output["reasons"])


def validate_discussion(
    output: Mapping[str, Any],
    *,
    previous_top1: str,
    other_reason_ids: Collection[str],
    quote_is_evidence: Callable[[str], bool],
) -> None:
    """Validate one discussion-round output.

    ``other_reason_ids`` are the reason IDs of the *other* panelists shown in
    this round; ``quote_is_evidence`` is the evidence-only quote check.
    """

    _validate_top3(output["top3"])
    _validate_reasons(output["reasons"])
    rebuttals = output["rebuttals"]
    if len(rebuttals) > MAX_REBUTTALS:
        raise ValueError(f"rebuttals 最多 {MAX_REBUTTALS} 条")
    for rebuttal in rebuttals:
        if rebuttal["reason_ref"] not in other_reason_ids:
            raise ValueError(f"rebuttals 引用了不存在的理由编号 {rebuttal['reason_ref']}")
    top1 = output["top3"][0]["type"]
    decision = output["decision"]
    if top1 != previous_top1 and decision != "change":
        raise ValueError("top3 的第一名与上一轮不同时，decision 必须是 change")
    if decision != "change":
        return
    because = output["changed_because"]
    reason_ref, quote = because["reason_ref"], because["quote"]
    if reason_ref is None and quote is None:
        raise ValueError("decision 为 change 时必须在 changed_because 中给出 reason_ref 或 quote")
    if reason_ref is not None and reason_ref not in other_reason_ids:
        raise ValueError(f"changed_because.reason_ref {reason_ref} 不是其他评审的理由编号")
    if reason_ref is None and not quote_is_evidence(quote):
        raise ValueError("changed_because.quote 必须是受访者原话中的逐字引文（提问文字不算）")
