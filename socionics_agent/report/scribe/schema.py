"""Output contract of the scribe's ``submit_report_sections`` tool and its validation.

The JSON schema stays structural (non-strict: the Claude relay uses
``tool_choice: "auto"``); bounds and the citation rule are checked in code and
the messages are reused verbatim in the repair turn.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

import jsonschema

from ... import locale
from .. import language_guard

__all__ = [
    "MAX_CHECKED_CLAIMS",
    "MAX_IDS_PER_ITEM",
    "MAX_SUMMARY_CHARS",
    "max_summary_chars",
    "MAX_THEORY_ITEMS",
    "SUBMIT_TOOL_NAME",
    "ScribeOutputInvalid",
    "submit_schema",
    "validate_sections",
]

SUBMIT_TOOL_NAME = "submit_report_sections"
MAX_THEORY_ITEMS = 5
MAX_IDS_PER_ITEM = 3
# The English prompt asks for at most 150 words (about 900 characters); 1200 leaves headroom.
MAX_SUMMARY_CHARS_BY_LANGUAGE = {"zh": 300, "en": 1200}
MAX_SUMMARY_CHARS = MAX_SUMMARY_CHARS_BY_LANGUAGE["zh"]
MAX_CHECKED_CLAIMS = 5
CHECK_STATUSES = ("consistent", "inconsistent", "unclear")

_MESSAGES = {
    "zh": {
        "not_object": "提交内容必须是 JSON 对象",
        "ids_count": "{where}.passage_ids 需要 1 到 {n} 个",
        "ids_dup": "{where}.passage_ids 不得重复",
        "ids_unseen": "{where} 引用了本次检索中没有返回过的段落编号 {id}",
        "claim_not_object": "条目必须是对象",
        "bad_ref": "ref {ref} 不在输入的评审理由中",
        "bad_status": "status {status} 不合法",
        "note_empty": "note_zh 不能为空",
        "ids_not_strings": "passage_ids 必须是字符串数组",
        "basis_count": "theory_basis 需要 1 到 {n} 条",
        "claim_empty": "theory_basis[{i}].claim_zh 不能为空",
        "summary_long": "discussion_summary_zh 不得超过 {n} 字",
        "summary_empty": "discussion_summary_zh 不能为空",
        "over_limit": "超过 {n} 条上限",
        "cjk_text": "",
    },
    "en": {
        "not_object": "the submission must be a JSON object",
        "ids_count": "{where}.passage_ids needs 1 to {n} entries",
        "ids_dup": "{where}.passage_ids must not repeat",
        "ids_unseen": "{where} cites a passage id that this session's searches did not return: {id}",
        "claim_not_object": "the entry must be an object",
        "bad_ref": "ref {ref} is not among the panel reasons in the input",
        "bad_status": "status {status} is not valid",
        "note_empty": "note_zh must not be empty",
        "ids_not_strings": "passage_ids must be an array of strings",
        "basis_count": "theory_basis needs 1 to {n} entries",
        "claim_empty": "theory_basis[{i}].claim_zh must not be empty",
        "summary_long": "discussion_summary_zh must not exceed {n} characters; shorten it to at most 150 words",
        "summary_empty": "discussion_summary_zh must not be empty",
        "over_limit": "more than the limit of {n} entries",
        "cjk_text": "{where} contains Chinese characters; write it in English",
    },
}


def max_summary_chars() -> int:
    """Maximum length of the discussion summary in the active language."""
    return locale.pick(MAX_SUMMARY_CHARS_BY_LANGUAGE)


def _msg(key: str, **fields: Any) -> str:
    return locale.pick(_MESSAGES)[key].format(**fields)


def _text_field() -> dict[str, Any]:
    # ``*_zh`` is a historical name; the content follows the report language (design D3).
    return {"type": "string", **({"description": "Write this in English."} if locale.language() == "en" else {})}


def _summary_field() -> dict[str, Any]:
    field = _text_field()
    if locale.language() == "en":
        field["description"] = "Brief English, at most 150 words."
        field["maxLength"] = max_summary_chars()
    return field


class ScribeOutputInvalid(ValueError):
    """The submitted sections failed schema, bounds or citation validation."""


def submit_schema(valid_refs: Collection[str] | None = None) -> dict[str, Any]:
    """The tool schema. With ``valid_refs`` (the model-facing form) ``checked_claims[].ref``
    is an enum of those refs, and the property is omitted when there are none;
    without it (the validator's form) refs are checked per item in code."""

    ids = {"type": "array", "items": {"type": "string"}}
    schema = {
        "type": "object",
        "properties": {
            "theory_basis": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"claim_zh": _text_field(), "passage_ids": ids},
                    "required": ["claim_zh", "passage_ids"],
                },
            },
            "discussion_summary_zh": _summary_field(),
            "checked_claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ref": {"type": "string"},
                        "status": {"type": "string", "enum": list(CHECK_STATUSES)},
                        "passage_ids": ids,
                        "note_zh": _text_field(),
                    },
                    "required": ["ref", "status", "passage_ids", "note_zh"],
                },
            },
        },
        "required": ["theory_basis", "discussion_summary_zh"],
    }
    if valid_refs is not None:
        if valid_refs:
            schema["properties"]["checked_claims"]["items"]["properties"]["ref"] = {
                "type": "string",
                "enum": sorted(valid_refs),
            }
        else:
            del schema["properties"]["checked_claims"]
    return schema


def _usable_ids(ids: list[str], seen_ids: Collection[str]) -> list[str]:
    """Ids this session's tools returned, deduplicated, at most ``MAX_IDS_PER_ITEM``."""

    kept = list(dict.fromkeys(i for i in ids if i in seen_ids))
    return kept[:MAX_IDS_PER_ITEM]


def _check_ids(where: str, ids: list[str], seen_ids: Collection[str]) -> None:
    if not 1 <= len(ids) <= MAX_IDS_PER_ITEM:
        raise ScribeOutputInvalid(_msg("ids_count", where=where, n=MAX_IDS_PER_ITEM))
    if len(set(ids)) != len(ids):
        raise ScribeOutputInvalid(_msg("ids_dup", where=where))
    for passage_id in ids:
        if passage_id not in seen_ids:
            raise ScribeOutputInvalid(_msg("ids_unseen", where=where, id=passage_id))


def _check_claim(item: Any, seen_ids: Collection[str], valid_refs: Collection[str]) -> str | None:
    """Why a ``checked_claims`` entry is unusable, or ``None`` when it is fine."""

    if not isinstance(item, Mapping):
        return _msg("claim_not_object")
    ref, status, note, ids = item.get("ref"), item.get("status"), item.get("note_zh"), item.get("passage_ids")
    if ref not in valid_refs:
        return _msg("bad_ref", ref=ref)
    if status not in CHECK_STATUSES:
        return _msg("bad_status", status=status)
    if not isinstance(note, str) or not note.strip():
        return _msg("note_empty")
    if language_guard.has_cjk(note) and language_guard.enforced():
        return _msg("cjk_text", where="note_zh")
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return _msg("ids_not_strings")
    try:
        _check_ids("checked_claims", ids, seen_ids)
    except ScribeOutputInvalid as exc:
        return str(exc)
    return None


def validate_sections(
    output: Any,
    *,
    seen_ids: Collection[str],
    valid_refs: Collection[str],
    summary_required: bool,
    final: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return ``(validated output, dropped checked_claims)`` or raise :class:`ScribeOutputInvalid`.

    ``theory_basis`` and the summary are strict. ``checked_claims`` is optional
    extra material, so an unusable entry is dropped (and reported as
    ``{"item", "reason"}``) rather than failing the whole submission.
    ``seen_ids`` are the passage IDs returned by tool calls in this session;
    ``valid_refs`` the panelist reason IDs present in the input.

    A ``theory_basis`` item keeps its first ``MAX_IDS_PER_ITEM`` ids that tools
    returned and is dropped when none is valid; only an empty result fails.
    English locale: Chinese in a claim or the summary fails (so the loop repairs
    once); with ``final`` (the repaired submission) those items are dropped and
    the summary emptied instead.
    """

    if not isinstance(output, Mapping):
        raise ScribeOutputInvalid(_msg("not_object"))
    strict = {key: value for key, value in output.items() if key != "checked_claims"}
    try:
        jsonschema.validate(strict, submit_schema())
    except jsonschema.ValidationError as exc:
        path = "/".join(str(p) for p in exc.absolute_path) or "<root>"
        raise ScribeOutputInvalid(f"{path}: {exc.message}") from exc

    raw_basis = output["theory_basis"]
    if not 1 <= len(raw_basis) <= MAX_THEORY_ITEMS:
        raise ScribeOutputInvalid(_msg("basis_count", n=MAX_THEORY_ITEMS))
    guard = language_guard.enforced()
    basis: list[dict[str, Any]] = []
    first_problem: ScribeOutputInvalid | None = None
    for index, item in enumerate(raw_basis):
        if not item["claim_zh"].strip():
            raise ScribeOutputInvalid(_msg("claim_empty", i=index))
        if guard and language_guard.has_cjk(item["claim_zh"]):
            if not final:
                raise ScribeOutputInvalid(_msg("cjk_text", where=f"theory_basis[{index}].claim_zh"))
            continue
        ids = _usable_ids(item["passage_ids"], seen_ids)
        if ids:
            basis.append({"claim_zh": item["claim_zh"], "passage_ids": ids})
        elif first_problem is None:
            try:  # the strict message names what was wrong, for the repair turn
                _check_ids(f"theory_basis[{index}]", item["passage_ids"], seen_ids)
            except ScribeOutputInvalid as exc:
                first_problem = exc
    if not basis:
        raise first_problem or ScribeOutputInvalid(_msg("basis_count", n=MAX_THEORY_ITEMS))

    summary = output["discussion_summary_zh"].strip()
    limit = max_summary_chars()
    if len(summary) > limit:
        raise ScribeOutputInvalid(_msg("summary_long", n=limit))
    if guard and language_guard.has_cjk(summary):
        if not final:
            raise ScribeOutputInvalid(_msg("cjk_text", where="discussion_summary_zh"))
        summary = ""  # emptied on purpose, so the required-summary check is skipped
    elif summary_required and not summary:
        raise ScribeOutputInvalid(_msg("summary_empty"))

    raw_checked = output.get("checked_claims", [])
    if not isinstance(raw_checked, list):
        raw_checked = []
    checked: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for item in raw_checked:
        reason = _check_claim(item, seen_ids, valid_refs)
        if reason is None and len(checked) >= MAX_CHECKED_CLAIMS:
            reason = _msg("over_limit", n=MAX_CHECKED_CLAIMS)
        if reason is not None:
            dropped.append({"item": item, "reason": reason})
            continue
        checked.append(
            {"ref": item["ref"], "status": item["status"], "passage_ids": list(item["passage_ids"]), "note_zh": item["note_zh"]}
        )

    validated = {
        "theory_basis": basis,
        "discussion_summary_zh": summary,
        "checked_claims": checked,
    }
    return validated, dropped
