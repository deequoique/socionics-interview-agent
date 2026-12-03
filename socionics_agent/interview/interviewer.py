"""The interviewer: turns the analyst's question intent into one natural reply.

Free-conversation flow (task 11-30-free-conversation-interview). The interviewer
has wide latitude (react, share a feeling, skip the question) and exactly one
hard output check: no type label or private id may appear. A violation is
rewritten once; a second failure uses a fixed safe sentence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any, Literal

from .. import config
from ..locale import pick
from ..prompt_roles import data_only, system_text
from .conversation_provider import _labels_and_ids_are_safe
from .diagnostics import measured, observe
from .extractor import _extract_response_text
from . import interviewer_prompts, texts

ReplyKind = Literal["follow_up", "new_story", "acknowledge", "wrap_up_offer"]
REPLY_KINDS = ("follow_up", "new_story", "acknowledge", "wrap_up_offer")
RECENT_DIALOGUE_TURNS = 12
MIN_OPTIONS, MAX_OPTIONS = 2, 4
MAX_OPTION_CHARS = texts.LIMITS["zh"]["max_option_chars"]  # zh value; calls use ``texts.limit``

# zh aliases for tests and old imports; calls read ``texts`` at call time.
FALLBACK_REPLY = texts.FALLBACK_REPLY["zh"]
PROVIDER_FAILURE_REPLY = texts.PROVIDER_FAILURE_REPLY["zh"]

_REPLY_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "reply": {"type": "string", "minLength": 1},
        "used_intent": {"type": "boolean"},
        "reply_kind": {"type": "string", "enum": list(REPLY_KINDS)},
        "options": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
    },
    "required": ["reply", "used_intent", "reply_kind", "options"],
}

SYSTEM_PROMPT = interviewer_prompts.ZH  # Chinese alias kept for tests; calls use ``system_prompt()``
REWRITE_NOTE = texts.REWRITE_NOTE["zh"]


def system_prompt() -> str:
    """The interviewer system prompt in the active interface language."""
    return pick({"zh": interviewer_prompts.ZH, "en": interviewer_prompts.EN})


def build_interviewer_request(
    state: Any, text: str, *, route_hint: str | None, intent: Mapping[str, Any] | None,
    offer_wrap_up: bool, is_opening: bool, opening_notice: str | None,
    phase: str = "deepen", known_background: Mapping[str, str] | None = None,
    interest_map: Mapping[str, Any] | None = None, replies_short: bool = False,
) -> dict[str, Any]:
    """Assemble the data-only request for one interviewer reply.

    Only user/assistant dialogue is included (verification and blocked turns are application bookkeeping), limited to the most recent turns.
    """
    dialogue = [
        {"speaker": turn.speaker, "text": turn.text}
        for turn in state.turns
        if turn.speaker in {"user", "assistant"} and turn.turn_kind not in {"verification", "guardrail_blocked"}
    ][-RECENT_DIALOGUE_TURNS:]
    return {
        "operation": "interviewer_reply",
        "context": {
            "recent_dialogue": dialogue,
            "route_hint": route_hint,
            "intent": dict(intent) if intent else None,
            "offer_wrap_up": offer_wrap_up,
            "is_opening": is_opening,
            "opening_notice": opening_notice,
            "phase": "getting_to_know" if is_opening else phase,
            "known_background": dict(known_background) if known_background else None,
            "interest_map": dict(interest_map) if interest_map else None,
            "replies_short": replies_short,
            "style": state.conversation_context.style,
        },
        "user_text": text,
    }


class DeterministicInterviewer:
    """Offline fixture with fixed wording; never needs a provider."""

    model_version = "deterministic-interviewer.v1"

    def reply(self, request: Mapping[str, Any], retry_note: str | None = None) -> dict[str, Any]:
        """Offline reply for tests and demos, chosen from fixed texts by opening, phase, wrap-up offer and route hint."""
        context = request["context"]
        intent = context.get("intent")
        if context.get("is_opening"):
            notice = context.get("opening_notice")
            background = context.get("known_background") or {}
            if background:
                job = background.get("occupation")
                who = texts.text(texts.WHO_WITH_JOB, job=job) if job else texts.text(texts.WHO_WITHOUT_JOB)
                greeting = texts.text(texts.GREETING_WITH_JOB, who=who)
            else:
                greeting = texts.text(texts.GREETING_NO_BACKGROUND)
            return {"reply": f"{notice}\n\n{greeting}" if notice else greeting,
                    "used_intent": False, "reply_kind": "new_story"}
        if context.get("phase") == "getting_to_know" and not intent and not context.get("known_background"):
            return {"reply": texts.text(texts.GETTING_TO_KNOW_REPLY),
                    "used_intent": False, "reply_kind": "new_story",
                    "options": list(pick(texts.GETTING_TO_KNOW_OPTIONS))}
        if context.get("offer_wrap_up"):
            return {"reply": texts.text(texts.WRAP_UP_OFFER),
                    "used_intent": False, "reply_kind": "wrap_up_offer"}
        if context.get("route_hint") in {"support", "topic_change", "clarification"}:
            return {"reply": texts.text(texts.CALM_REPLY),
                    "used_intent": False, "reply_kind": "acknowledge"}
        if intent:
            anchor = intent.get("anchor")
            lead = (texts.text(texts.FOLLOW_UP_WITH_ANCHOR, anchor=anchor) if anchor
                    else texts.text(texts.FOLLOW_UP_NO_ANCHOR))
            return {"reply": f"{lead}{texts.text(texts.FOLLOW_UP_QUESTION)}", "used_intent": True,
                    "reply_kind": "follow_up"}
        return {"reply": texts.text(texts.NEW_STORY_REPLY),
                "used_intent": False, "reply_kind": "new_story"}


class ProviderInterviewer:
    """One structured Responses-style call per reply (same client as routing)."""

    def __init__(self, client: Any, *, model: str) -> None:
        self.client = client
        self.model = model
        self.model_version = model

    def reply(self, request: Mapping[str, Any], retry_note: str | None = None) -> dict[str, Any]:
        """Ask the model for a structured reply; ``retry_note`` appends a correction to the prompt after a rejected first attempt."""
        prompt = system_prompt()
        instruction = prompt if retry_note is None else f"{prompt}\n{retry_note}"
        raw = self.client.responses.create(
            model=self.model, store=False,
            reasoning={"effort": config.reasoning_effort("response")},
            input=[{"role": "system", "content": system_text(instruction)},
                   {"role": "user", "content": json.dumps(data_only(request), ensure_ascii=False)}],
            text={"format": {"type": "json_schema", "name": "interviewer_reply",
                             "strict": True, "schema": _REPLY_SCHEMA}},
        )
        payload = _extract_response_text(raw)
        return json.loads(payload) if isinstance(payload, str) else dict(payload)


FILLER_OPTIONS = texts.FILLER_OPTIONS["zh"]  # zh alias; ``_clean_options`` uses ``texts.filler_options()``
_PUNCT_RE = re.compile(r"[\s\W_]+")


def _bare(text: str) -> str:
    return _PUNCT_RE.sub("", text).lower()


def _clean_options(value: Any, state: Any, user_text: str = "") -> list[str]:
    """2-4 distinct short, label-free options, else none (options are optional, never a failure)."""

    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    options: list[str] = []
    said = _bare(user_text)
    fillers = texts.filler_options()
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item.strip()) > texts.limit("max_option_chars"):
            return []
        if not _labels_and_ids_are_safe(item.strip(), state):
            return []
        bare = _bare(item)
        # Filler or refusal, an echo of what the user just said, or a duplicate: drop the item.
        if not bare or bare in fillers or item.strip() in options:
            continue
        if said and (bare in said or said in bare):
            continue
        options.append(item.strip())
    return options if MIN_OPTIONS <= len(options) <= MAX_OPTIONS else []


def _checked(payload: Any, state: Any) -> tuple[str, bool, str] | None:
    """The reply fields when well-formed and label/id safe, else ``None``."""

    if not isinstance(payload, Mapping):
        return None
    text, kind = payload.get("reply"), payload.get("reply_kind")
    if not isinstance(text, str) or not text.strip() or kind not in REPLY_KINDS:
        return None
    if not _labels_and_ids_are_safe(text.strip(), state):
        return None
    return text.strip(), payload.get("used_intent") is True, kind


def compose_reply(interviewer: Any, request: Mapping[str, Any], state: Any) -> dict[str, Any]:
    """Call the interviewer, rewrite once on a hard-check violation, else fall back.

    Returns ``{"reply", "used_intent", "reply_kind", "repaired"}``. A provider
    exception never fails the turn: the conversation continues with a fixed
    sentence and the failure is only an ``observe`` record.
    """

    repaired = False
    note: str | None = None
    for attempt in range(2):
        try:
            with measured("response"):
                payload = interviewer.reply(request, note)
        except Exception as exc:  # noqa: BLE001 - conversation must survive a provider hiccup
            observe("interviewer", f"fallback:provider_error:{type(exc).__name__}")
            return {"reply": texts.text(texts.PROVIDER_FAILURE_REPLY), "used_intent": False,
                    "reply_kind": "acknowledge", "options": [], "repaired": repaired}
        checked = _checked(payload, state)
        if checked is not None:
            options = _clean_options(payload.get("options"), state, str(request.get("user_text") or ""))
            if options and "?" not in checked[0] and "？" not in checked[0]:
                options = []
            return {"reply": checked[0], "used_intent": checked[1], "reply_kind": checked[2],
                    "options": options, "repaired": repaired}
        repaired = True
        note = texts.text(texts.REWRITE_NOTE)
        observe("interviewer", "rewrite" if attempt == 0 else "fallback:unsafe")
    return {"reply": texts.text(texts.FALLBACK_REPLY), "used_intent": False, "reply_kind": "acknowledge", "options": [], "repaired": True}


__all__ = [
    "DeterministicInterviewer",
    "FALLBACK_REPLY",
    "ProviderInterviewer",
    "REPLY_KINDS",
    "build_interviewer_request",
    "compose_reply",
]
