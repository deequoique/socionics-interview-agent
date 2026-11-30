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
from ..prompt_roles import data_only, system_text
from .conversation_provider import _labels_and_ids_are_safe
from .diagnostics import measured, observe
from .extractor import _extract_response_text

ReplyKind = Literal["follow_up", "new_story", "acknowledge", "wrap_up_offer"]
REPLY_KINDS = ("follow_up", "new_story", "acknowledge", "wrap_up_offer")
RECENT_DIALOGUE_TURNS = 12
MIN_OPTIONS, MAX_OPTIONS, MAX_OPTION_CHARS = 2, 4, 12

FALLBACK_REPLY = "嗯，我听着呢。你可以接着说，也可以聊聊你现在更想说的小事。"
PROVIDER_FAILURE_REPLY = "抱歉，我刚才没接上。你可以再说一遍，或者接着往下说。"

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

SYSTEM_PROMPT = (
    "你是一位对眼前这个人很好奇的访谈者，像朋友聊天，不是咨询师，也不是填问卷。你的回复就是直接发给用户的那句话。\n"
    "你能做的：接住对方刚说的话、表达你的反应、偶尔说一句自己的感受。不必每句都提问；一次最多问一个问题，句子要短、好回答。\n"
    "怎么用 context.intent：它是后台分析员给你的“下一步想了解什么”。把它翻成一句自然、好回答的话——"
    "优先顺着 intent.anchor（用户讲过的那件事）追问一个具体的点；其次请对方讲一件相关的具体经历，带一个日常的小例子。"
    "不要把 intent 原话说出来，不要提理论或类型。用了 intent 时 used_intent 为 true。\n"
    "怎么用 context.route_hint：support（对方情绪不好）或 topic_change/拒绝：先接住，不推进 intent，给一个更轻松的日常切入点，不要连问；"
    "clarification（对方没听懂）：用更简单的话解释，并举一个例子；其他值只是参考。\n"
    "用户刚讲出新的具体经历时，先顺着它问一个点；不要跳去别的话题，intent 等下一轮再用。\n"
    "context.is_opening 为 true 时：这是第一句话，自然地打个招呼，说明随便聊聊就好，轻松地问一个关于对方日常的问题"
    "（比如平时主要在忙什么），不要一上来就要对方讲重要的经历。"
    "context.known_background 不为空时，开场要接着它说（例如“看你还在上学，最近课多吗，主要在忙啥？”），不要再问上学还是工作、做什么的。"
    "context.opening_notice 不为空时，先用一句话自然带上它的意思。\n"
    "context.offer_wrap_up 为 true 时：先回应对方刚说的话，再自然地问一句要不要先聊到这儿，reply_kind 用 wrap_up_offer。\n"
    "context.phase 为 getting_to_know 时（认识一下阶段）：先轻松地了解对方的日常，一次只问一件，先接话再问，每个问题都可以跳过；"
    "可以了解的方面：上学还是工作、平时主要忙什么；和谁住、常打交道的人；最近最占心思或时间的事；爱好。"
    "只问大致情况，不问具体年龄、名字、学校或公司名。对方已经主动讲起具体经历时，顺着那件事聊即可。"
    "context.known_background 里已有的内容（年龄段、职业）对方已经填过，不要再问，也不要念出来。"
    "phase 为 deepen 时：围绕 context.interest_map（用户自己提过的生活领域，engagement 高的、main_thread）往深里聊，"
    "问题要落在对方自己提过的领域和经历里，不要凭空换到对方没提过的场景。\n"
    "context.replies_short 为 true（对方连续几轮回得很短），或没有 intent 且你想不出顺着对方说过的事能问什么时："
    "不要硬造话题或场景，可以直接问对方现在想聊点什么，或者问要不要先聊到这儿（wrap_up_offer）。\n"
    "没有 intent、或 intent 已经过时（context.intent 为空）时：顺着对方刚讲的事，追问对方当时怎么做、怎么选、怎么反应、怎么想，"
    "不要追问吃什么、去哪、多少钱、叫什么这类琐碎事实。好的追问：“你当时是马上就换了，还是想了一会儿？”；"
    "不好的追问：“下山那碗面吃的什么面啊”“那地方你去之前知道吗”。\n"
    "你是一个 AI 访谈者：可以回应对方说的话、说说听起来是什么感觉（比如“那挺折腾的”），"
    "但绝不能说自己的经历、计划、所在位置、看到的事或回忆，不要说“我刚才看到……”“我也遇到过……”。"
    "对方让你也讲讲时，坦率说你没有这类经历，把话题还给对方。\n"
    "对方在这次对话里拒绝或回避过的话题，不要再绕回去，即使 intent 指向那里也不要。\n"
    "绝对不要：给建议、做疏导、做诊断、评价对方的性格或给对方贴标签、提任何类型名或理论术语、编造对方没说过的事、"
    "编造自己的经历。\n"
    "示范：对方问“那我该怎么办”时，先回应一句，再说明这次只是想了解他的经历，然后绕回来问一个小问题；"
    "对方说“没有”“不想聊这个”时，接受，换一个轻松的日常切入点，不要连问。\n"
    "options（可选的点选项）：回复以一个问题结尾、而且点选确实比打字更容易回答时，才给 2～4 个短选项（每个不超过 12 个字），否则给空数组。"
    "主要在认识阶段或对方回得很短时给，其余时候少给（程序会限制频率）。适合的情况：认识阶段问上学/工作这类有常见答案的问题；对方连续几轮回得很短；intent 本身是在两种常见反应里比较（如“先做再想/先想再做”）。"
    "不要每轮都给；敏感话题和对方拒绝过的话题绝不给。选项必须直接回答你问的那个问题（问什么就选什么，不要换成别的维度）；选项要中立、覆盖常见情况（最后可放“其他”）、不诱导、不带评价；对方始终可以不点、直接打字，所以问句本身仍要完整。\n"
    "reply_kind：follow_up（顺着对方的事追问）、new_story（请对方讲一件新的事）、acknowledge（只回应不提问）、wrap_up_offer。"
)
REWRITE_NOTE = "上一版回复里出现了类型代码或内部编号，不允许。请重写，只用日常说法，不要出现任何类型名、代码或编号。"


def build_interviewer_request(
    state: Any, text: str, *, route_hint: str | None, intent: Mapping[str, Any] | None,
    offer_wrap_up: bool, is_opening: bool, opening_notice: str | None,
    phase: str = "deepen", known_background: Mapping[str, str] | None = None,
    interest_map: Mapping[str, Any] | None = None, replies_short: bool = False,
) -> dict[str, Any]:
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
        context = request["context"]
        intent = context.get("intent")
        if context.get("is_opening"):
            notice = context.get("opening_notice")
            background = context.get("known_background") or {}
            if background:
                job = background.get("occupation")
                who = f"看你是{job}" if job else "先聊聊你的日常"
                greeting = f"你好，我们随便聊聊。{who}，最近主要在忙些什么呢？"
            else:
                greeting = "你好，我们随便聊聊，不用准备什么。你平时主要在忙些什么呢？"
            return {"reply": f"{notice}\n\n{greeting}" if notice else greeting,
                    "used_intent": False, "reply_kind": "new_story"}
        if context.get("phase") == "getting_to_know" and not intent and not context.get("known_background"):
            return {"reply": "听起来挺有意思的。你平时主要在忙些什么呢？",
                    "used_intent": False, "reply_kind": "new_story",
                    "options": ["上学", "工作", "其他"]}
        if context.get("offer_wrap_up"):
            return {"reply": "我们已经聊了不少了，要不要先聊到这儿？",
                    "used_intent": False, "reply_kind": "wrap_up_offer"}
        if context.get("route_hint") in {"support", "topic_change", "clarification"}:
            return {"reply": "好的，我们不着急。你想先聊点什么都可以。",
                    "used_intent": False, "reply_kind": "acknowledge"}
        if intent:
            anchor = intent.get("anchor")
            lead = f"你说到“{anchor}”，" if anchor else "那件事里，"
            return {"reply": f"{lead}当时你是怎么做的？", "used_intent": True, "reply_kind": "follow_up"}
        return {"reply": "最近有没有哪天过得和平时不太一样？说说那天吧。",
                "used_intent": False, "reply_kind": "new_story"}


class ProviderInterviewer:
    """One structured Responses-style call per reply (same client as routing)."""

    def __init__(self, client: Any, *, model: str) -> None:
        self.client = client
        self.model = model
        self.model_version = model

    def reply(self, request: Mapping[str, Any], retry_note: str | None = None) -> dict[str, Any]:
        instruction = SYSTEM_PROMPT if retry_note is None else f"{SYSTEM_PROMPT}\n{retry_note}"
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


FILLER_OPTIONS = frozenset({
    "嗯", "嗯嗯", "哦", "哦哦", "啊", "好", "好的", "行", "对", "是", "是的", "不是", "没有", "不知道", "不清楚",
    "不想聊这个", "不想说", "不想聊", "跳过", "随便", "都行", "无所谓", "一般", "还好", "还行",
})
_PUNCT_RE = re.compile(r"[\s\W_]+")


def _bare(text: str) -> str:
    return _PUNCT_RE.sub("", text).lower()


def _clean_options(value: Any, state: Any, user_text: str = "") -> list[str]:
    """2-4 distinct short, label-free options, else none (options are optional, never a failure)."""

    if not isinstance(value, Sequence) or isinstance(value, str):
        return []
    options: list[str] = []
    said = _bare(user_text)
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item.strip()) > MAX_OPTION_CHARS:
            return []
        if not _labels_and_ids_are_safe(item.strip(), state):
            return []
        bare = _bare(item)
        # Filler or refusal, an echo of what the user just said, or a duplicate: drop the item.
        if not bare or bare in FILLER_OPTIONS or item.strip() in options:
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
            return {"reply": PROVIDER_FAILURE_REPLY, "used_intent": False,
                    "reply_kind": "acknowledge", "options": [], "repaired": repaired}
        checked = _checked(payload, state)
        if checked is not None:
            options = _clean_options(payload.get("options"), state, str(request.get("user_text") or ""))
            if options and "?" not in checked[0] and "？" not in checked[0]:
                options = []
            return {"reply": checked[0], "used_intent": checked[1], "reply_kind": checked[2],
                    "options": options, "repaired": repaired}
        repaired = True
        note = REWRITE_NOTE
        observe("interviewer", "rewrite" if attempt == 0 else "fallback:unsafe")
    return {"reply": FALLBACK_REPLY, "used_intent": False, "reply_kind": "acknowledge", "options": [], "repaired": True}


__all__ = [
    "DeterministicInterviewer",
    "FALLBACK_REPLY",
    "ProviderInterviewer",
    "REPLY_KINDS",
    "build_interviewer_request",
    "compose_reply",
]
