"""End-of-interview review (human in the loop): "the things I noted".

A reviewer lists 3 to 5 one-sentence items drawn only from what the user said.
The user can correct (free text, items are regenerated) or delete items, then
confirm. Deleted items never reach the report panel's summary; the user's own
words stay in the conversation either way. State lives in ``progress.review``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any

from .. import config
from ..label_safety import contains_type_label
from ..prompt_roles import data_only, system_text
from .conversation_provider import _labels_and_ids_are_safe
from .extractor import _extract_response_text

MAX_ITEMS = 5
MAX_ITEM_CHARS = 80

_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"items": {"type": "array", "items": {"type": "string", "minLength": 1}, "maxItems": MAX_ITEMS}},
    "required": ["items"],
}
SYSTEM_PROMPT = (
    "根据访谈对话，列出 3 到 5 件“我记下的事”。每条一句话（不超过 60 字），用第二人称“你……”，"
    "只写用户自己说过的内容，不要评价、不要分析性格、不要提类型名或理论术语，不要加用户没说过的信息。"
    "如果用户在对话后面纠正过某件事，以纠正后的为准。dialogue 里 removed_items 是用户已经划掉的条目，"
    "不要再写同样的内容。对话很短时，少于 3 条也可以。"
)


def build_review_request(turns: Sequence[Any], removed_texts: Sequence[str]) -> dict[str, Any]:
    return {
        "operation": "review_items",
        "dialogue": [
            {"speaker": turn.speaker, "text": turn.text}
            for turn in turns
            if turn.speaker in {"user", "assistant"} and turn.turn_kind not in {"verification", "guardrail_blocked"}
        ],
        "removed_items": list(removed_texts),
    }


def _first_clause(text: str) -> str:
    clause = re.split(r"[。！？!?\n]", text.strip(), maxsplit=1)[0].strip()
    return clause[:50]


class DeterministicReviewer:
    """Offline fixture and the fallback: quote the opening clause of the longest user turns."""

    model_version = "deterministic-reviewer.v1"

    def generate(self, request: Mapping[str, Any]) -> list[str]:
        removed = set(request.get("removed_items", ()))
        users = [item["text"] for item in request["dialogue"] if item["speaker"] == "user"]
        longest = sorted(range(len(users)), key=lambda i: -len(users[i]))[:MAX_ITEMS]
        items = []
        for index in sorted(longest):
            clause = _first_clause(users[index])
            item = f"你提到：{clause}"
            if clause and item not in removed:
                items.append(item)
        return items


class ProviderReviewer:
    def __init__(self, client: Any, *, model: str) -> None:
        self.client = client
        self.model = model
        self.model_version = model

    def generate(self, request: Mapping[str, Any]) -> list[str]:
        raw = self.client.responses.create(
            model=self.model, store=False,
            reasoning={"effort": config.reasoning_effort("response")},
            input=[{"role": "system", "content": system_text(SYSTEM_PROMPT)},
                   {"role": "user", "content": json.dumps(data_only(request), ensure_ascii=False)}],
            text={"format": {"type": "json_schema", "name": "review_items", "strict": True, "schema": _SCHEMA}},
        )
        payload = _extract_response_text(raw)
        value = json.loads(payload) if isinstance(payload, str) else payload
        return validate_items(value.get("items") if isinstance(value, Mapping) else None, None)


def validate_items(items: Any, state: Any) -> list[str]:
    """Trim to a clean list or raise ``ValueError`` (the caller falls back)."""

    if not isinstance(items, Sequence) or isinstance(items, str):
        raise ValueError("review items must be a list")
    cleaned: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            continue
        text = item.strip()[:MAX_ITEM_CHARS]
        if contains_type_label(text) or (state is not None and not _labels_and_ids_are_safe(text, state)):
            raise ValueError("review item contains a label or private id")
        cleaned.append(text)
    if not cleaned:
        raise ValueError("review has no items")
    return cleaned[:MAX_ITEMS]


LEAD_FIRST = "我先把听到的几件事记在这里："
LEAD_CORRECTED = "好，我改了一下。现在记下的是："
LEAD_REMOVED = "好，这一条不记了。现在记下的是："


def render_review_text(items: Sequence[Mapping[str, Any]], *, lead: str = LEAD_FIRST) -> str:
    """Chat text listing the active items. Local wording: nothing here needs a model."""

    active = [item for item in items if not item["removed"]]
    if not active:
        return "现在没有记下的内容了。你想补充什么直接说，或者点确认结束。"
    lines = "\n".join(f"{index}. {item['text']}" for index, item in enumerate(active, start=1))
    return f"{lead}\n{lines}\n哪里不对直接告诉我，不想记的可以删掉；没问题就点确认。"


def new_review(texts: Sequence[str], previous: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Fresh items continuing the id sequence; previously removed items are kept as removed."""

    kept = [dict(item) for item in (previous or {}).get("items", ()) if item["removed"]]
    used = [int(item["item_id"][1:]) for item in kept if item["item_id"][1:].isdigit()]
    counter = max(used, default=0)
    fresh = []
    for text in texts:
        counter += 1
        fresh.append({"item_id": f"r{counter}", "text": text, "removed": False})
    return {"items": fresh + kept, "confirmed": False}


__all__ = [
    "DeterministicReviewer",
    "LEAD_CORRECTED",
    "LEAD_FIRST",
    "LEAD_REMOVED",
    "MAX_ITEMS",
    "ProviderReviewer",
    "build_review_request",
    "new_review",
    "render_review_text",
    "validate_items",
]
