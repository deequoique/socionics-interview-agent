"""Output contract of the scribe's ``submit_report_sections`` tool and its validation.

The JSON schema stays structural (non-strict: the Claude relay uses
``tool_choice: "auto"``); bounds and the citation rule are checked in code and
the messages are reused verbatim in the repair turn.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any

import jsonschema

__all__ = [
    "MAX_CHECKED_CLAIMS",
    "MAX_IDS_PER_ITEM",
    "MAX_SUMMARY_CHARS",
    "MAX_THEORY_ITEMS",
    "SUBMIT_TOOL_NAME",
    "ScribeOutputInvalid",
    "submit_schema",
    "validate_sections",
]

SUBMIT_TOOL_NAME = "submit_report_sections"
MAX_THEORY_ITEMS = 5
MAX_IDS_PER_ITEM = 3
MAX_SUMMARY_CHARS = 300
MAX_CHECKED_CLAIMS = 5
CHECK_STATUSES = ("consistent", "inconsistent", "unclear")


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
                    "properties": {"claim_zh": {"type": "string"}, "passage_ids": ids},
                    "required": ["claim_zh", "passage_ids"],
                },
            },
            "discussion_summary_zh": {"type": "string"},
            "checked_claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ref": {"type": "string"},
                        "status": {"type": "string", "enum": list(CHECK_STATUSES)},
                        "passage_ids": ids,
                        "note_zh": {"type": "string"},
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


def _check_ids(where: str, ids: list[str], seen_ids: Collection[str]) -> None:
    if not 1 <= len(ids) <= MAX_IDS_PER_ITEM:
        raise ScribeOutputInvalid(f"{where}.passage_ids 需要 1 到 {MAX_IDS_PER_ITEM} 个")
    if len(set(ids)) != len(ids):
        raise ScribeOutputInvalid(f"{where}.passage_ids 不得重复")
    for passage_id in ids:
        if passage_id not in seen_ids:
            raise ScribeOutputInvalid(f"{where} 引用了本次检索中没有返回过的段落编号 {passage_id}")


def _check_claim(item: Any, seen_ids: Collection[str], valid_refs: Collection[str]) -> str | None:
    """Why a ``checked_claims`` entry is unusable, or ``None`` when it is fine."""

    if not isinstance(item, Mapping):
        return "条目必须是对象"
    ref, status, note, ids = item.get("ref"), item.get("status"), item.get("note_zh"), item.get("passage_ids")
    if ref not in valid_refs:
        return f"ref {ref} 不在输入的评审理由中"
    if status not in CHECK_STATUSES:
        return f"status {status} 不合法"
    if not isinstance(note, str) or not note.strip():
        return "note_zh 不能为空"
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        return "passage_ids 必须是字符串数组"
    try:
        _check_ids("checked_claims", ids, seen_ids)
    except ScribeOutputInvalid as exc:
        return str(exc)
    return None


def validate_sections(
    output: Any, *, seen_ids: Collection[str], valid_refs: Collection[str], summary_required: bool
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return ``(validated output, dropped checked_claims)`` or raise :class:`ScribeOutputInvalid`.

    ``theory_basis`` and the summary are strict. ``checked_claims`` is optional
    extra material, so an unusable entry is dropped (and reported as
    ``{"item", "reason"}``) rather than failing the whole submission.
    ``seen_ids`` are the passage IDs returned by tool calls in this session;
    ``valid_refs`` the panelist reason IDs present in the input.
    """

    if not isinstance(output, Mapping):
        raise ScribeOutputInvalid("提交内容必须是 JSON 对象")
    strict = {key: value for key, value in output.items() if key != "checked_claims"}
    try:
        jsonschema.validate(strict, submit_schema())
    except jsonschema.ValidationError as exc:
        path = "/".join(str(p) for p in exc.absolute_path) or "<root>"
        raise ScribeOutputInvalid(f"{path}: {exc.message}") from exc

    basis = output["theory_basis"]
    if not 1 <= len(basis) <= MAX_THEORY_ITEMS:
        raise ScribeOutputInvalid(f"theory_basis 需要 1 到 {MAX_THEORY_ITEMS} 条")
    for index, item in enumerate(basis):
        if not item["claim_zh"].strip():
            raise ScribeOutputInvalid(f"theory_basis[{index}].claim_zh 不能为空")
        _check_ids(f"theory_basis[{index}]", item["passage_ids"], seen_ids)

    summary = output["discussion_summary_zh"].strip()
    if len(summary) > MAX_SUMMARY_CHARS:
        raise ScribeOutputInvalid(f"discussion_summary_zh 不得超过 {MAX_SUMMARY_CHARS} 字")
    if summary_required and not summary:
        raise ScribeOutputInvalid("discussion_summary_zh 不能为空")

    raw_checked = output.get("checked_claims", [])
    if not isinstance(raw_checked, list):
        raw_checked = []
    checked: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for item in raw_checked:
        reason = _check_claim(item, seen_ids, valid_refs)
        if reason is None and len(checked) >= MAX_CHECKED_CLAIMS:
            reason = f"超过 {MAX_CHECKED_CLAIMS} 条上限"
        if reason is not None:
            dropped.append({"item": item, "reason": reason})
            continue
        checked.append(
            {"ref": item["ref"], "status": item["status"], "passage_ids": list(item["passage_ids"]), "note_zh": item["note_zh"]}
        )

    validated = {
        "theory_basis": [{"claim_zh": i["claim_zh"], "passage_ids": list(i["passage_ids"])} for i in basis],
        "discussion_summary_zh": summary,
        "checked_claims": checked,
    }
    return validated, dropped
