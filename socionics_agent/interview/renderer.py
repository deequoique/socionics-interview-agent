"""Relationship and expression layer for the fact-gated interview.

This module formats already-structured intents and fact candidates.  It has no
reference to the inference engine's ranking or score fields and does not own
or mutate interview state.  Crisis handling pauses follow-up questions and
offers brief support without making a diagnosis.

Wording is owned locally (``kind``, referent, fields) while an optional
``composer`` decides *how* to phrase it in colloquial Chinese.  Every render
method falls back to a short, deterministic local wording whenever there is
no composer, no state, or the composed text fails validation.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
import re

from ..constants import SOCIONICS_TYPES
from ..facts import FactCandidate, QuestionIntent
from .diagnostics import measured, observe
from .models import ConversationContext, ExpressionIntent, NaturalResponse, recent_active_facts
from .progress import EventDraft


_PAUSE_MODES = frozenset({"pause", "paused", "support", "crisis"})
_END_MODES = frozenset({"end", "stop", "complete", "completed", "done"})

_FIELD_QUESTIONS = {
    "situation": "那是在什么情况下？",
    "actual_action": "你当时具体做了什么？",
    "decision_factors": "那会儿脑子里最先冒出来的念头是什么？",
    "outcome": "后来呢，结果怎么样？",
}
_FIELD_QUESTIONS_CONCISE = {
    "situation": "当时是什么情况？",
    "actual_action": "你做了什么？",
    "decision_factors": "当时怎么考虑的？",
    "outcome": "后来怎么样了？",
}
_OPENING_WARM = "先聊点轻松的，小事就行。这周你有没有哪天印象比较深，比如某顿饭、周末安排或跟朋友出去？"
_OPENING_CONCISE = "小事就行。这周有哪天印象比较深，比如某顿饭或周末安排？"
_NON_EVENT_TEXT = "这更像是你对自己的看法。想一件昨天或这周的具体小事，比如吃饭或周末安排，你当时是怎么做的？"
_CONTINUE_WITH_MISSING = "记下了。关于{missing_fact}，最近一次类似的小事，比如这周的一顿饭或一次安排，当时是怎么回事？"
_CONTINUE_WITHOUT_MISSING = "记下了。再说一件吧，比如昨天或这周的一顿饭、一次出门，当时是怎么回事？"
_WITHDRAWAL_QUESTION = "好，那件事我先划掉。当时实际发生的是什么？你做了什么？"
_DRAFT_EXHAUSTED_TEXT = "这件事我先记着。再说一件吧，比如昨天或这周的一顿饭、一次出门，当时是怎么回事？"
_DENIAL_CLARIFICATION_QUESTION = "哪一部分和实际不一样？你当时实际做的是什么？"
_FIELD_LABELS = {
    "situation": "情境",
    "actual_action": "行动",
    "decision_factors": "考虑因素",
    "outcome": "结果",
}
_FINAL_REVIEW_QUESTION = "这几件事里有哪件记得不对吗？"
_CLOSING_TEXT = "好，今天就先聊到这。谢谢你讲这些。"

_CJK_RE = re.compile(r"[一-鿿]")


def _safe_fragment(value: Any, fallback: str) -> str:
    """Keep provider wording out of expression unless it is safe to display."""

    if not isinstance(value, str):
        return fallback
    text = value.strip()
    if not text or any(re.search(r"(?<![A-Za-z])" + re.escape(label) + r"(?![A-Za-z])", text)
                       for label in SOCIONICS_TYPES):
        return fallback
    return text


def _looks_chinese(value: str) -> bool:
    return bool(_CJK_RE.search(value))


def _support_response(style: str, *, intent_id: str | None = None) -> NaturalResponse:
    return NaturalResponse(
        kind="support_pause",
        text=(
            "我先暂停追问。你现在的安全和支持更重要；如果你正处于立即危险中，"
            "请联系当地急救服务或身边可信任的人。等你准备好后，我们再继续。"
        ),
        style=style,
        intent_id=intent_id,
        paused=True,
    )


_TIME_WORDS = ("当时", "那时", "那次", "当天", "那天", "后来", "之后", "当年", "那年", "此前")


def _recap_situation_clause(situation: Any) -> str:
    """Prefix a recap's situation clause with "当时", without doubling a time word.

    Some extracted ``situation`` values already open with a time word (e.g.
    "当时我很忙"); prepending the template's own "当时" then reads as
    "当时当时我很忙" (defect 7).
    """

    text = situation if isinstance(situation, str) else ""
    if any(text.startswith(word) for word in _TIME_WORDS):
        return text
    return f"当时{text}"


def _recap_action_clause(actual_action: Any) -> str:
    """Prefix a recap's action clause with "你", without a "你我" collision.

    Some extracted ``actual_action`` values already name the first person
    (e.g. "我直接叫车了"); prepending "你" then reads as "你我直接叫车了"
    (defect 7).
    """

    text = actual_action if isinstance(actual_action, str) else ""
    if text.startswith("我") or text.startswith("你"):
        return text
    return f"你{text}"


_OUTER_PUNCTUATION = "。！？；：，、"


def _already_said(text: str, *others: str) -> bool:
    """True when ``text`` (ignoring its own outer punctuation) already appears in ``others``.

    Real extracted fields are not always independent clauses: an ``outcome``
    sometimes repeats a clause already present in ``actual_action`` or even
    ``situation`` verbatim (defect: messy real fixtures, e.g. an outcome that
    restates the situation). This is a plain substring check, so it only
    catches a clause that is copied near-verbatim, never a paraphrase.
    """

    normalized = text.strip().strip(_OUTER_PUNCTUATION)
    if not normalized:
        return True
    return any(isinstance(other, str) and normalized in other for other in others)


def _join_recap_clauses(*clauses: str, max_length: int = 90) -> str:
    """Join non-empty recap clauses into one line without doubled punctuation.

    If the joined line would exceed ``max_length``, the first clause
    (conventionally the situation clause, usually the longest and least
    essential once action/outcome are stated) is truncated with "…".
    """

    parts = [clause for clause in clauses if clause]
    if not parts:
        return ""

    def _render(parts: list[str]) -> str:
        line = "，".join(parts) + "。"
        for pair in ("。，", "；，", "，，", "。。"):
            line = line.replace(pair, pair[0])
        return line

    line = _render(parts)
    if len(line) > max_length:
        overhead = len(line) - len(parts[0])
        budget = max(max_length - overhead, 1)
        truncated = parts[0] if len(parts[0]) <= budget else parts[0][: max(budget - 1, 0)] + "…"
        line = _render([truncated, *parts[1:]])
        if len(line) > max_length:
            line = line[: max(max_length - 1, 0)] + "…"
    return line


def _recap_line_for_fact(situation: Any, actual_action: Any, outcome: Any, *, max_length: int = 90) -> str:
    """Build one non-overlapping "situation[, action][, 后来 outcome]。" recap line.

    A clause already said verbatim in an earlier clause is dropped instead
    of repeated (defect: a messy real fixture where ``actual_action``/
    ``outcome`` restate part of ``situation``/each other almost word for
    word).
    """

    situation_text = situation if isinstance(situation, str) else ""
    action_text = actual_action if isinstance(actual_action, str) else ""
    outcome_text = outcome if isinstance(outcome, str) else ""

    situation_clause = _recap_situation_clause(situation_text) if situation_text else ""
    action_clause = (
        _recap_action_clause(action_text)
        if action_text and not _already_said(action_text, situation_text)
        else ""
    )
    outcome_clause = (
        f"后来{outcome_text}"
        if outcome_text and not _already_said(outcome_text, situation_text, action_text)
        else ""
    )
    return _join_recap_clauses(situation_clause, action_clause, outcome_clause, max_length=max_length)


def _fact_dict(fact: Any) -> dict[str, Any]:
    return {
        "situation": fact.situation,
        "actual_action": fact.actual_action,
        "decision_factors": list(fact.decision_factors),
        "outcome": fact.outcome,
        "alternative_explanations": list(fact.alternative_explanations),
        "counterevidence": list(fact.counterevidence),
    }


class ConversationRenderer:
    """Render the same intent in different expression styles."""

    presentation_version = 2

    def __init__(self, *, style: str = "warm", composer: Any | None = None) -> None:
        if style not in {"warm", "concise"}:
            raise ValueError("renderer style must be warm or concise")
        self.style = style
        self.composer = composer

    def _compose(self, intent: ExpressionIntent, state: Any | None) -> str | None:
        """Ask the composer for wording; never raise, never partially apply it."""

        if self.composer is None or state is None:
            return None
        try:
            with measured("expression"):
                text = self.composer.compose(intent, state)
            if text is None:
                observe("expression", f"fallback:{intent.kind}")
                return None
            from .conversation_provider import validate_expression
            return validate_expression(text, intent, state)
        except Exception:
            observe("expression", f"fallback:{intent.kind}")
            return None

    def render(
        self,
        question_intent: QuestionIntent,
        conversation_context: ConversationContext | Any = None,
        *,
        state: Any | None = None,
    ) -> NaturalResponse:
        if not isinstance(question_intent, QuestionIntent):
            raise TypeError("conversation renderer requires QuestionIntent")
        context = ConversationContext.from_value(conversation_context)
        style = context.style if context.style in {"warm", "concise"} else self.style
        if context.crisis or context.pressure_level == "crisis":
            return _support_response(style, intent_id=question_intent.intent_id)
        mode = question_intent.question_mode.strip().lower()
        if mode in _PAUSE_MODES:
            return _support_response(style, intent_id=question_intent.intent_id)
        if mode in _END_MODES:
            return NaturalResponse(
                kind="end",
                text="我们先停在这里。感谢你愿意分享；之后准备好时，可以再继续。",
                style=style,
                intent_id=question_intent.intent_id,
            )
        missing = _safe_fragment(question_intent.missing_fact, "")
        missing = missing if _looks_chinese(missing) else ""
        intent = ExpressionIntent(kind="continue_after_fact", style=style, missing_fact=missing or None)
        text = self._compose(intent, state)
        if text is None:
            text = (
                _CONTINUE_WITH_MISSING.format(missing_fact=missing)
                if missing
                else _CONTINUE_WITHOUT_MISSING
            )
        return NaturalResponse(
            kind="question",
            text=text,
            style=style,
            intent_id=question_intent.intent_id,
        )

    def render_narrative_request(
        self,
        conversation_context: ConversationContext | Any = None,
        *,
        state: Any | None = None,
    ) -> NaturalResponse:
        context = ConversationContext.from_value(conversation_context)
        style = context.style
        if context.crisis or context.pressure_level == "crisis":
            return NaturalResponse(
                kind="support_pause",
                text=(
                    "我先不继续追问。请优先照顾当下的安全；如果有立即危险，"
                    "请联系当地急救服务或可信任的人。"
                ),
                style=style,
                paused=True,
            )
        intent = ExpressionIntent(kind="opening", style=style, notice=context.opening_notice)
        text = self._compose(intent, state)
        if text is None:
            # No composer, no state, or a composed reply that failed
            # validation: fall back to the fixed opening line, prefixed with
            # the application-owned notice verbatim when one is set (09-26-
            # questionnaire-import R7) -- the notice is already known
            # label-safe (it is a fixed, owner-authored string), so this
            # fallback path does not need to run it through
            # ``validate_expression`` the way a composed reply does.
            fixed_opening = _OPENING_CONCISE if style == "concise" else _OPENING_WARM
            text = f"{context.opening_notice}。{fixed_opening}" if context.opening_notice else fixed_opening
        return NaturalResponse(kind="narrative_request", text=text, style=style)

    def render_confirmation(
        self,
        candidates: Sequence[FactCandidate],
        conversation_context: ConversationContext | Any = None,
        *, presentation_version: int = 2,
        state: Any | None = None,
    ) -> NaturalResponse:
        context = ConversationContext.from_value(conversation_context)
        style = context.style
        values = tuple(candidates)
        if not values:
            raise ValueError("confirmation rendering requires at least one candidate")
        # Only one immutable candidate is presented, regardless of queue size.
        candidate = values[0]
        fact = candidate.fact
        if presentation_version == 2:
            recap_line = _recap_line_for_fact(fact.situation, fact.actual_action, fact.outcome)
            parts = [f"我记下了这件事：{recap_line}"]
            if fact.decision_factors:
                parts.append(f"你提到的考虑是“{'、'.join(fact.decision_factors)}”。")
            else:
                parts.append("原因暂未明确；这不代表你没有原因，也不作为性格依据。")
            if fact.alternative_explanations:
                parts.append(f"你还提到其他可能的解释：“{'、'.join(fact.alternative_explanations)}”。")
            if fact.counterevidence:
                parts.append(f"与之不符的情况是“{'、'.join(fact.counterevidence)}”。")
            fallback = "".join(parts) + "有哪里不对吗？"
            intent = ExpressionIntent(kind="fact_confirmation", style=style, fact=_fact_dict(fact))
            text = self._compose(intent, state) or fallback
            return NaturalResponse(kind="fact_confirmation", text=text, style=style,
                                   candidate_ids=(candidate.candidate_id,))
        factors = "、".join(fact.decision_factors) if fact.decision_factors else "（未提取到）"
        lines = [
            f"情境：{fact.situation}",
            f"实际行动：{fact.actual_action}",
            f"决策因素：{factors}",
            f"结果：{fact.outcome}",
        ]
        if fact.alternative_explanations:
            lines.append(f"其他可能的解释：{'、'.join(fact.alternative_explanations)}")
        if fact.counterevidence:
            lines.append(f"与之不符的情况：{'、'.join(fact.counterevidence)}")
        lead = (
            "我把你刚才讲的内容整理成下面这件具体事件，请逐项核对。"
            if style == "warm"
            else "请核对这条候选事实。"
        )
        tail = "这件事是否准确？你可以说“是”“不是”，或直接指出需要改动的部分。"
        return NaturalResponse(
            kind="fact_confirmation",
            text=lead + "\n\n" + "\n".join(lines) + "\n\n" + tail,
            style=style,
            candidate_ids=(candidate.candidate_id,),
        )

    def render_draft_question(
        self, draft: EventDraft, context: ConversationContext, *, anchor_quote: str | None = None,
        requested_field: str | None = None,
        state: Any | None = None,
    ) -> NaturalResponse:
        field = requested_field or draft.next_field
        if field is None:
            return NaturalResponse(kind="conversation", text="这部分先放着，我们可以聊别的。", style=context.style)
        intent = ExpressionIntent(kind="field_question", style=context.style,
                                  requested_field=field, anchor_quote=anchor_quote)
        text = self._compose(intent, state)
        if text is None:
            questions = _FIELD_QUESTIONS_CONCISE if context.style == "concise" else _FIELD_QUESTIONS
            text = questions[field]
            if anchor_quote is not None:
                text = f"你提到“{anchor_quote}”。{text}"
            if any(status in {"unknown", "declined", "not_applicable"} for status in draft.field_statuses.values()):
                text = "不确定的部分先留空。" + text
        return NaturalResponse(kind="question", text=text, style=context.style)

    def render_draft_exhausted(
        self, draft: EventDraft, conversation_context: ConversationContext | Any = None,
        *, state: Any | None = None,
    ) -> NaturalResponse:
        """Move on when every remaining missing field has spent its follow-up budget.

        This is a genuine dead end (unlike a field explicitly marked unknown/
        declined/not-applicable): the draft is suspended so the next
        narrative starts fresh, and the reply still pushes the conversation
        forward with a question.
        """

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        missing = "、".join(_FIELD_LABELS.get(name, name) for name in draft.missing_fields)
        notice = f"该事件仍缺{missing}" if missing else "该事件仍有信息缺失"
        intent = ExpressionIntent(kind="continue_after_fact", style=style, notice=notice)
        text = self._compose(intent, state) or _DRAFT_EXHAUSTED_TEXT
        return NaturalResponse(kind="question", text=text, style=style)

    def render_denial_clarification(
        self, conversation_context: ConversationContext | Any = None, *, state: Any | None = None,
    ) -> NaturalResponse:
        """Ask what is actually wrong for a bare denial with no resolvable target.

        Unlike ``render_withdrawal_question`` this never implies anything was
        withdrawn: the ledger stays untouched until the user names a part.
        """

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        if context.crisis or context.pressure_level == "crisis":
            return _support_response(style)
        intent = ExpressionIntent(kind="denial_clarification", style=style)
        text = self._compose(intent, state) or _DENIAL_CLARIFICATION_QUESTION
        return NaturalResponse(kind="question", text=text, style=style)

    def render_continue(
        self,
        conversation_context: ConversationContext | Any = None,
        *,
        fact: Any | None = None,
        missing_fact: str | None = None,
        state: Any | None = None,
    ) -> NaturalResponse:
        """Present-and-continue reply after a fact is accepted without a ranked question."""

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        if context.crisis or context.pressure_level == "crisis":
            return _support_response(style)
        missing = _safe_fragment(missing_fact, "") if missing_fact else ""
        missing = missing if _looks_chinese(missing) else ""
        intent = ExpressionIntent(
            kind="continue_after_fact", style=style,
            fact=_fact_dict(fact) if fact is not None else None,
            missing_fact=missing or None,
        )
        text = self._compose(intent, state)
        if text is None:
            text = (
                _CONTINUE_WITH_MISSING.format(missing_fact=missing)
                if missing
                else _CONTINUE_WITHOUT_MISSING
            )
        return NaturalResponse(kind="question", text=text, style=style)

    def render_non_event(
        self,
        candidates: Sequence[FactCandidate],
        conversation_context: ConversationContext | Any = None,
        *,
        state: Any | None = None,
    ) -> NaturalResponse:
        context = ConversationContext.from_value(conversation_context)
        style = context.style
        ids = tuple(candidate.candidate_id for candidate in candidates)
        intent = ExpressionIntent(kind="non_event", style=style)
        text = self._compose(intent, state) or _NON_EVENT_TEXT
        return NaturalResponse(kind="narrative_request", text=text, style=style, candidate_ids=ids)

    def render_withdrawal_question(
        self,
        conversation_context: ConversationContext | Any = None,
        *,
        fact: Any | None = None,
        state: Any | None = None,
    ) -> NaturalResponse:
        """Ask what actually happened after a bare denial withdraws an accepted fact."""

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        if context.crisis or context.pressure_level == "crisis":
            return _support_response(style)
        intent = ExpressionIntent(
            kind="withdrawal_question", style=style,
            fact=_fact_dict(fact) if fact is not None else None,
        )
        text = self._compose(intent, state) or _WITHDRAWAL_QUESTION
        return NaturalResponse(kind="question", text=text, style=style)

    def render_final_review(
        self,
        facts: Sequence[Any],
        conversation_context: ConversationContext | Any = None,
        *,
        state: Any | None = None,
    ) -> NaturalResponse:
        """Recap accepted facts once, before the interview can complete."""

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        if context.crisis or context.pressure_level == "crisis":
            return _support_response(style)
        values = tuple(facts)
        intent = ExpressionIntent(
            kind="final_review", style=style,
            facts_for_review=tuple(_fact_dict(fact) for fact in values),
        )
        text = self._compose(intent, state)
        if text is None:
            lines = [
                f"{index}. {_recap_line_for_fact(fact.situation, fact.actual_action, fact.outcome)}"
                for index, fact in enumerate(values, start=1)
            ]
            text = "\n".join(lines) + "\n" + _FINAL_REVIEW_QUESTION
        return NaturalResponse(kind="final_review", text=text, style=style)

    def render_closing(
        self,
        conversation_context: ConversationContext | Any = None,
        *,
        state: Any | None = None,
    ) -> NaturalResponse:
        """End the interview after the final review is settled."""

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        intent = ExpressionIntent(kind="closing", style=style)
        text = self._compose(intent, state) or _CLOSING_TEXT
        return NaturalResponse(kind="end", text=text, style=style)

    def render_probe(
        self,
        probe: Any,
        conversation_context: ConversationContext | Any = None,
        *,
        state: Any | None = None,
    ) -> NaturalResponse:
        """Render one probe bank question. Fallback is ``probe.prompt_zh`` verbatim.

        Unlike other renderers' short fixed templates, the fallback here is
        already a validated, situated, label-free question (see
        ``socionics_agent.probe_bank``), so it needs no local template.
        """

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        if context.crisis or context.pressure_level == "crisis":
            return _support_response(style)
        # Ground the composer in what the user actually said so it can
        # connect the probe to a real fact without fabricating history
        # (defect 5): up to 3 most recent active facts, same shape the
        # composer already sees for every other intent.
        facts_for_review = (
            tuple(_fact_dict(item.fact) for item in recent_active_facts(state, limit=3))
            if state is not None
            else ()
        )
        intent = ExpressionIntent(
            kind="probe", style=style, notice=probe.prompt_zh, facts_for_review=facts_for_review,
        )
        text = self._compose(intent, state) or probe.prompt_zh
        return NaturalResponse(kind="question", text=text, style=style)

    def render_notice(
        self,
        notice: str,
        conversation_context: ConversationContext | Any = None,
        *,
        kind: str = "revision_notice",
        response_kind: str = "conversation",
        state: Any | None = None,
    ) -> NaturalResponse:
        """Render a short application-owned statement (declined/unknown/side-correction)."""

        context = ConversationContext.from_value(conversation_context)
        style = context.style
        intent = ExpressionIntent(kind=kind, style=style, notice=notice)
        text = self._compose(intent, state) or notice
        return NaturalResponse(kind=response_kind, text=text, style=style)


__all__ = ["ConversationRenderer"]
