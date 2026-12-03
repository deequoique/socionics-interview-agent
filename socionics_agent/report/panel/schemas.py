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

from ... import locale
from ...constants import SOCIONICS_TYPES
from .. import language_guard

__all__ = [
    "MAX_QUOTE_CHARS",
    "MAX_QUOTE_CHARS_BY_LANGUAGE",
    "MAX_REASONS",
    "MAX_REBUTTALS",
    "MAX_QUOTES_PER_REASON",
    "PROBABILITY_SUM_TOLERANCE",
    "discussion_schema",
    "max_quote_chars",
    "round0_schema",
    "strip_cjk",
    "validate_discussion",
    "validate_round0",
]

MAX_REASONS = 6
MAX_QUOTES_PER_REASON = 3
# English needs roughly 2.5x the characters of Chinese for the same quote.
MAX_QUOTE_CHARS_BY_LANGUAGE = {"zh": 200, "en": 500}
MAX_QUOTE_CHARS = MAX_QUOTE_CHARS_BY_LANGUAGE["zh"]
MAX_REBUTTALS = 3
PROBABILITY_SUM_TOLERANCE = 0.01

# ``*_zh`` field names are historical; their content follows the report
# language (design D3). The English schema says so in the property description
# so the model does not answer in Chinese.
_ENGLISH_NOTE = {"description": "Write this in English."}


def max_quote_chars() -> int:
    """Maximum length of one quoted evidence span in the active language."""
    return locale.pick(MAX_QUOTE_CHARS_BY_LANGUAGE)


def _text_field() -> dict[str, Any]:
    return {"type": "string", **(_ENGLISH_NOTE if locale.language() == "en" else {})}


_MESSAGES = {
    "zh": {
        "top3_count": "top3 必须恰好包含 3 个类型",
        "top3_distinct": "top3 中的类型必须互不相同",
        "prob_range": "probability 必须在 0 到 1 之间",
        "prob_order": "probability 必须按从高到低排列",
        "prob_sum": "三个 probability 之和不得超过 1",
        "reasons_max": "reasons 最多 {n} 条",
        "quotes_max": "reasons[{i}].quotes 最多 {n} 条",
        "quote_len": "reasons[{i}] 的引文不得超过 {n} 字",
        "rebuttals_max": "rebuttals 最多 {n} 条",
        "rebuttal_ref": "rebuttals 引用了不存在的理由编号 {ref}",
        "must_change": "top3 的第一名与上一轮不同时，decision 必须是 change",
        "need_because": "decision 为 change 时必须在 changed_because 中给出 reason_ref 或 quote",
        "bad_ref": "changed_because.reason_ref {ref} 不是其他评审的理由编号",
        "bad_quote": "changed_because.quote 必须是受访者原话中的逐字引文（提问文字不算）",
        "cjk_text": "",
    },
    "en": {
        "top3_count": "top3 must contain exactly 3 types",
        "top3_distinct": "the types in top3 must be distinct",
        "prob_range": "probability must be between 0 and 1",
        "prob_order": "probability must be sorted from highest to lowest",
        "prob_sum": "the three probabilities must not sum to more than 1",
        "reasons_max": "reasons may have at most {n} entries",
        "quotes_max": "reasons[{i}].quotes may have at most {n} entries",
        "quote_len": "a quote in reasons[{i}] must not exceed {n} characters",
        "rebuttals_max": "rebuttals may have at most {n} entries",
        "rebuttal_ref": "rebuttals cites a reason id that does not exist: {ref}",
        "must_change": "when the first-ranked type in top3 differs from the previous round, decision must be change",
        "need_because": "when decision is change, changed_because must give a reason_ref or a quote",
        "bad_ref": "changed_because.reason_ref {ref} is not another reviewer's reason id",
        "bad_quote": "changed_because.quote must be a verbatim quote of the respondent's own words (question text does not count)",
        "cjk_text": "{where} contains Chinese characters; write it in English (quotes stay verbatim)",
    },
}


def _msg(key: str, **fields: Any) -> str:
    return locale.pick(_MESSAGES)[key].format(**fields)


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
                "claim_zh": _text_field(),
                "quotes": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["type", "claim_zh", "quotes"],
            "additionalProperties": False,
        },
    }


def round0_schema() -> dict[str, Any]:
    """Structural JSON schema for a round-0 answer (top-3, reasons, notes)."""
    return {
        "type": "object",
        "properties": {"top3": _top3_schema(), "reasons": _reasons_schema(), "notes_zh": _text_field()},
        "required": ["top3", "reasons", "notes_zh"],
        "additionalProperties": False,
    }


def discussion_schema() -> dict[str, Any]:
    """Structural JSON schema for a discussion answer (keep or change, top-3, rebuttals, reasons)."""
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
                    "properties": {"reason_ref": {"type": "string"}, "comment_zh": _text_field()},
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
        raise ValueError(_msg("top3_count"))
    codes = [item["type"] for item in top3]
    if len(set(codes)) != 3:
        raise ValueError(_msg("top3_distinct"))
    probabilities = [item["probability"] for item in top3]
    if any(not 0.0 <= value <= 1.0 for value in probabilities):
        raise ValueError(_msg("prob_range"))
    if any(a < b for a, b in zip(probabilities, probabilities[1:])):
        raise ValueError(_msg("prob_order"))
    if sum(probabilities) > 1.0 + PROBABILITY_SUM_TOLERANCE:
        raise ValueError(_msg("prob_sum"))


def _validate_reasons(reasons: Any) -> None:
    if not isinstance(reasons, list) or len(reasons) > MAX_REASONS:
        raise ValueError(_msg("reasons_max", n=MAX_REASONS))
    for index, reason in enumerate(reasons):
        quotes = reason["quotes"]
        if len(quotes) > MAX_QUOTES_PER_REASON:
            raise ValueError(_msg("quotes_max", i=index, n=MAX_QUOTES_PER_REASON))
        limit = max_quote_chars()
        if any(len(quote) > limit for quote in quotes):
            raise ValueError(_msg("quote_len", i=index, n=limit))


def _cjk_fields(output: Mapping[str, Any]) -> list[str]:
    """Names of model-authored free-text fields holding CJK (English locale only)."""

    if not language_guard.enforced():
        return []
    found = [f"reasons[{i}].claim_zh" for i, r in enumerate(output.get("reasons") or []) if language_guard.has_cjk(r.get("claim_zh"))]
    if language_guard.has_cjk(output.get("notes_zh")):
        found.append("notes_zh")
    found += [
        f"rebuttals[{i}].comment_zh"
        for i, r in enumerate(output.get("rebuttals") or [])
        if language_guard.has_cjk(r.get("comment_zh"))
    ]
    return found


def _validate_language(output: Mapping[str, Any]) -> None:
    fields = _cjk_fields(output)
    if fields:
        raise ValueError(_msg("cjk_text", where=", ".join(fields)))


def strip_cjk(output: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Last resort after a failed repair: drop only the offending free text.

    Reasons and rebuttals with CJK text are removed, ``notes_zh`` is emptied;
    ``top3`` and ``decision`` stay, so the seat still votes. English locale only.
    """

    result = dict(output)
    tags: list[str] = []
    if not _cjk_fields(output):
        return result, tags
    if "reasons" in result:
        result["reasons"] = [r for r in result["reasons"] if not language_guard.has_cjk(r.get("claim_zh"))]
        tags.append("cjk_reason_dropped")
    if language_guard.has_cjk(result.get("notes_zh")):
        result["notes_zh"] = ""
        tags.append("cjk_notes_dropped")
    if "rebuttals" in result:
        result["rebuttals"] = [r for r in result["rebuttals"] if not language_guard.has_cjk(r.get("comment_zh"))]
        tags.append("cjk_rebuttal_dropped")
    return result, sorted(set(tags))


def validate_round0(output: Mapping[str, Any]) -> None:
    """Check the bounds a JSON schema cannot express; raises ``ValueError`` with a message reused in the repair prompt."""
    _validate_top3(output["top3"])
    _validate_reasons(output["reasons"])
    _validate_language(output)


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
    _validate_language(output)
    rebuttals = output["rebuttals"]
    if len(rebuttals) > MAX_REBUTTALS:
        raise ValueError(_msg("rebuttals_max", n=MAX_REBUTTALS))
    for rebuttal in rebuttals:
        if rebuttal["reason_ref"] not in other_reason_ids:
            raise ValueError(_msg("rebuttal_ref", ref=rebuttal["reason_ref"]))
    top1 = output["top3"][0]["type"]
    decision = output["decision"]
    if top1 != previous_top1 and decision != "change":
        raise ValueError(_msg("must_change"))
    if decision != "change":
        return
    because = output["changed_because"]
    reason_ref, quote = because["reason_ref"], because["quote"]
    if reason_ref is None and quote is None:
        raise ValueError(_msg("need_because"))
    if reason_ref is not None and reason_ref not in other_reason_ids:
        raise ValueError(_msg("bad_ref", ref=reason_ref))
    if reason_ref is None and not quote_is_evidence(quote):
        raise ValueError(_msg("bad_quote"))
