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
from ..locale import pick
from ..prompt_roles import data_only, system_text
from .conversation_provider import _labels_and_ids_are_safe
from .extractor import _extract_response_text
from . import review_prompts
from . import texts as ftexts

MAX_ITEMS = 5
MAX_ITEM_CHARS = ftexts.LIMITS["zh"]["max_item_chars"]  # zh value; calls use ``ftexts.limit``

_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"items": {"type": "array", "items": {"type": "string", "minLength": 1}, "maxItems": MAX_ITEMS}},
    "required": ["items"],
}
SYSTEM_PROMPT = review_prompts.ZH  # zh alias for tests; calls use ``system_prompt()``


def system_prompt() -> str:
    """The reviewer system prompt in the active interface language."""
    return pick({"zh": review_prompts.ZH, "en": review_prompts.EN})


def build_review_request(turns: Sequence[Any], removed_texts: Sequence[str]) -> dict[str, Any]:
    """Assemble the data-only request that asks for the review list; items the user already removed are passed so they are not suggested again."""
    return {
        "operation": "review_items",
        "dialogue": [
            {"speaker": turn.speaker, "text": turn.text}
            for turn in turns
            if turn.speaker in {"user", "assistant"} and turn.turn_kind not in {"verification", "guardrail_blocked"}
        ],
        "removed_items": list(removed_texts),
    }


# Chinese keeps the original separators. English also ends a clause at ". " / "! " / "? " (the
# following space or the end of text is required, so "3.5" or "e.g." do not split mid-token).
_CLAUSE_END_RE = {
    "zh": re.compile(r"[。！？!?\n]"),
    "en": re.compile(r"[。！？!?\n]|\.+(?=\s|$)"),
}


def _first_clause(text: str) -> str:
    clause = pick(_CLAUSE_END_RE).split(text.strip(), maxsplit=1)[0].strip()
    return clause[:ftexts.limit("first_clause_chars")]


class DeterministicReviewer:
    """Offline fixture and the fallback: quote the opening clause of the longest user turns."""

    model_version = "deterministic-reviewer.v1"

    def generate(self, request: Mapping[str, Any]) -> list[str]:
        """Offline review items: one "you mentioned ..." line from the first clause of each of the longest user turns."""
        removed = set(request.get("removed_items", ()))
        users = [item["text"] for item in request["dialogue"] if item["speaker"] == "user"]
        longest = sorted(range(len(users)), key=lambda i: -len(users[i]))[:MAX_ITEMS]
        items = []
        for index in sorted(longest):
            clause = _first_clause(users[index])
            item = ftexts.text(ftexts.REVIEW_YOU_MENTIONED, clause=clause)
            if clause and item not in removed:
                items.append(item)
        return items


class ProviderReviewer:
    """Model-backed reviewer that proposes the items the user confirms before the report."""

    def __init__(self, client: Any, *, model: str) -> None:
        self.client = client
        self.model = model
        self.model_version = model

    def generate(self, request: Mapping[str, Any]) -> list[str]:
        """Ask the model for review items under a strict JSON schema and validate them before returning."""
        raw = self.client.responses.create(
            model=self.model, store=False,
            reasoning={"effort": config.reasoning_effort("response")},
            input=[{"role": "system", "content": system_text(system_prompt())},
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
        text = item.strip()[:ftexts.limit("max_item_chars")]
        if contains_type_label(text) or (state is not None and not _labels_and_ids_are_safe(text, state)):
            raise ValueError("review item contains a label or private id")
        cleaned.append(text)
    if not cleaned:
        raise ValueError("review has no items")
    return cleaned[:MAX_ITEMS]


LEAD_FIRST = ftexts.LEAD_FIRST["zh"]  # zh aliases; ``render_review_text`` picks the language when no lead is given
LEAD_CORRECTED = ftexts.LEAD_CORRECTED["zh"]
LEAD_REMOVED = ftexts.LEAD_REMOVED["zh"]


def render_review_text(items: Sequence[Mapping[str, Any]], *, lead: str | None = None) -> str:
    """Chat text listing the active items. Local wording: nothing here needs a model."""

    active = [item for item in items if not item["removed"]]
    if not active:
        return ftexts.text(ftexts.REVIEW_EMPTY)
    lines = "\n".join(f"{index}. {item['text']}" for index, item in enumerate(active, start=1))
    return f"{lead or ftexts.text(ftexts.LEAD_FIRST)}\n{lines}\n{ftexts.text(ftexts.REVIEW_FOOTER)}"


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
