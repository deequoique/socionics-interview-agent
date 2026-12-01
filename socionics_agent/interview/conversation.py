"""Conversation policy contracts and deterministic offline fixtures."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal, get_args

RouteKind = Literal["conversation", "support", "topic_change", "event_contribution",
                    "assent", "denial", "correction", "clarification", "resume_review", "mixed",
                    "finish"]


@dataclass(frozen=True, slots=True)
class ConversationRoute:
    kind: RouteKind
    new_event: bool = False
    correction_field: str | None = None
    correction_value: str | None = None
    factual_text: str | None = None
    conversation_text: str | None = None
    target_index: int | None = None

    def __post_init__(self) -> None:
        if self.kind not in get_args(RouteKind) or type(self.new_event) is not bool:
            raise ValueError("invalid conversation route")
        if self.target_index is not None and (
            type(self.target_index) is bool
            or not isinstance(self.target_index, int)
            or self.target_index < 1
        ):
            raise ValueError("invalid conversation route target_index")

    def validate_spans(self, text: str) -> None:
        if self.kind == "correction":
            if (self.correction_field not in {"situation", "actual_action", "decision_factors", "outcome"}
                    or not isinstance(self.correction_value, str) or not self.correction_value.strip()
                    or self.correction_value not in text):
                raise ValueError("correction requires an exact user replacement")
        elif self.correction_field is not None or self.correction_value is not None:
            raise ValueError("only corrections may supply replacement authority")
        if self.kind not in {"correction", "denial"} and self.target_index is not None:
            raise ValueError("only correction or denial routes may target a prior event")
        if self.kind != "mixed":
            # Non-mixed spans confer no authority: extraction uses original input.
            return
        intervals = []
        for value in (self.factual_text, self.conversation_text):
            if not isinstance(value, str) or not value.strip() or text.count(value) != 1:
                raise ValueError("mixed spans must be unique verbatim user text")
            start = text.index(value)
            intervals.append((start, start + len(value)))
        if max(i[0] for i in intervals) < min(i[1] for i in intervals):
            raise ValueError("mixed conversation and fact spans must not overlap")
        # Quoted topic/refusal words are not proof of conversational intent.
        # Semantic routing decides eligibility; exact span authority remains strict.
        if (_TOPIC_INSTRUCTION.match(self.factual_text) or _CONVERSATION_INSTRUCTION.match(self.factual_text)
                or _SKIP_INSTRUCTION.match(self.conversation_text) or _TOPIC_INSTRUCTION.match(self.conversation_text)):
            raise ValueError("direct conversation controls require their dedicated route")


_ASSENT = re.compile(
    r"^(?:是的?|对|没错|可以|好|嗯|yes|yeah|yep|sure|确认|confirm"
    r"|yup|ok(?:ay)?|correct|right|exactly|(?:yes,? )?please|sounds good|looks good|that'?s (?:right|correct)"
    r"|all good|no changes|go ahead|fine)[。.!！]?$", re.I)
_CORRECTION = re.compile(r"^(?:不是|不对|不准确|no)[，,:： ]*(结果|行动|情境|考虑|因素|outcome|action|situation|factors)[是为：: ]*(.+)$", re.I)
_TOPIC_INSTRUCTION = re.compile(
    r"换个话题|我想聊|我们聊|聊点别的|先不聊这个|改变话题|别的事情|change.*topic|talk about something else|"
    r"^(?:let's|can we|i want to) talk about|change the subject|(?:different|another|new) topic|"
    r"^(?:can|could) we (?:change|switch|move on)|^let'?s (?:change|switch|move on)|"
    r"^(?:i'd|i would) (?:rather|prefer to) talk about", re.I)
# English finish phrases are anchored: a bare "finish" would fire on "I finished my exam".
_FINISH_INSTRUCTION = re.compile(
    r"结束|就到这|差不多了|不聊了|先到这|^(?:finish|stop|done)[.!]?$|that's all|wrap up|"
    r"\bi(?:'m| am) (?:done|finished)\b|\bthat'?s enough\b|^(?:let's|let us|can we|could we|i want to|i'd like to) "
    r"(?:stop|finish|end)\b|\bend (?:the|this) (?:interview|chat|conversation)\b", re.I)
_SKIP_INSTRUCTION = re.compile(
    r"先跳过|不想说|不方便说|先不说|^(?:please )?skip|^i (?:don't want to|would rather not) (?:say|answer|discuss)|"
    r"^(?:i'd|i would) rather not|^(?:i )?(?:prefer not to|don't want to talk about)|^pass\b", re.I)
_CONVERSATION_INSTRUCTION = re.compile(r"^(?:请|能否|可以)?(?:解释|聊聊|谈谈|讨论)|^(?:please )?(?:explain|discuss|talk about)\b", re.I)


def route_user_text(text: str, *, awaiting_confirmation: bool = False) -> ConversationRoute:
    """Transparent offline fixture; production uses a structured provider."""
    value = text.strip()
    correction = _CORRECTION.fullmatch(value)
    if correction:
        names = {"结果": "outcome", "行动": "actual_action", "情境": "situation",
                 "考虑": "decision_factors", "因素": "decision_factors",
                 "outcome": "outcome", "action": "actual_action", "situation": "situation", "factors": "decision_factors"}
        replacement = correction[2]
        if replacement.startswith("不是") and "，是" in replacement:
            replacement = replacement.split("，是", 1)[1]
        return ConversationRoute("correction", correction_field=names[correction[1].lower()], correction_value=replacement)
    if _ASSENT.fullmatch(value):
        return ConversationRoute("assent")
    if re.fullmatch(r"(?:不是|不对|不准确|no|nope|incorrect|not right|that'?s (?:wrong|not right|incorrect))[。.!！]?", value, re.I):
        return ConversationRoute("denial")
    if re.match(r"(?:我)?(?:不确定|不知道|不想说|拒绝|不方便|先跳过|没想好|难受|痛苦|崩溃|不适用)|(?:i(?:'d| would)? )?(?:uncertain|not sure|don't know|rather not|prefer not to|no idea|help|not applicable|skip|pass)\b", value, re.I):
        return ConversationRoute("support")
    if _FINISH_INSTRUCTION.search(value):
        return ConversationRoute("finish")
    if _TOPIC_INSTRUCTION.search(value):
        return ConversationRoute("topic_change")
    if re.search(r"继续核对|重新核对|回到刚才|resume review", value, re.I):
        return ConversationRoute("resume_review")
    mixed = re.fullmatch(r"(.+?)(?:[，,；; ]*同时|[; ]+and also )(.+)", value, re.I | re.S)
    if mixed and re.search(r"解释|想法|explain|idea", mixed[1], re.I):
        factual = mixed[2].strip()
        if re.match(r"(?:我(?:买了|去了|做了)|I (?:bought|went|did)|情境[：:]|Situation:)", factual, re.I):
            return ConversationRoute("mixed", factual_text=factual, conversation_text=mixed[1].strip("，,；; "))
    if re.search(r"怎么想|有什么建议|给我.*想法|解释|什么意思|why|how do i|idea|suggest|你好|hello", value, re.I):
        return ConversationRoute("conversation")
    if re.search(r"^(?:不是|不对|不准确)|[?？]$", value):
        return ConversationRoute("clarification")
    return ConversationRoute("event_contribution", new_event=bool(re.search(r"另一件|另外一件|another event|different event", value, re.I)))


class DeterministicConversationPolicy:
    """Offline routing and expression, never an evidence writer."""

    def route(self, text, state):
        if state.progress.requested_field and re.fullmatch(
            r"(?:还没(?:有)?结果|目前还不知道|暂时不清楚|不适用|not yet|no outcome yet)[。.!！]?",
            text.strip(), re.I,
        ):
            return ConversationRoute("support")
        return route_user_text(text, awaiting_confirmation=state.progress.confirmation is not None)

    def compose(self, intent, state):
        """Offline fixture never authors wording; the renderer's local text applies."""
        return None

    def respond(self, text, route, state, *, statement_only: bool = False,
                escalate_clarification: bool = False):
        # ``statement_only`` is accepted for interface parity with
        # ``ProviderConversationPolicy.respond``; this fixture's replies are
        # never questions for the routes that pass it (clarification aside,
        # which is short and non-question-shaped already), so it is unused.
        if route.kind == "mixed":
            return "这里的意思是先看实际发生了什么，不必急着给自己下结论。"
        if route.kind == "support":
            return "可以先不说，也不必现在确定。你想停一会儿，还是换个轻松的话题？"
        if route.kind == "clarification":
            return "我还不确定你指的是哪一部分，可以再说具体一点吗？"
        return "可以先从一个小决定想起，比如最近买过的东西；没有合适的经历也可以换个话题。"
