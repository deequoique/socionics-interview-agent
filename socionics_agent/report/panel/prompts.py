"""Panel prompts and discussion scaffolding, one set per language.

The document labels the prompts describe (question line, choice marker, ...)
come from :mod:`socionics_agent.context.doc_labels`, the same table the
renderer reads, so prompt and document switch language together. Everything
is built at call time; ``protocol.ROUND0_SYSTEM`` / ``DISCUSSION_SYSTEM``
remain the Chinese strings for existing importers.
"""

from __future__ import annotations

from collections.abc import Mapping

from ... import locale
from ...context.doc_labels import ZH as DOC_LABELS_ZH
from ...context.doc_labels import doc_labels
from .schemas import MAX_QUOTE_CHARS_BY_LANGUAGE, MAX_REBUTTALS

__all__ = ["discussion_system", "round0_system", "scaffold"]

_ZH_ROUND0 = (
    "你是一名社会人格学（Socionics）评审。请只根据受访者自己的回答判断其类型，输出概率最高的三个类型及各自概率"
    "（概率之和不超过 1）。文档中标注“{question_not_evidence}”或以“{question_prefix}”开头的行是提问文字，不是证据，不能作为引文。"
    "每条理由必须逐字引用文档中受访者的原话（每条理由最多 3 段、每段不超过 {max_quote} 字），不要改写或概括引文。"
    "生活状况（年龄、职业、家庭、地区等）只是背景，本身不能作为类型证据；只有受访者在具体经历里的做法、反应和想法才算证据。标注“{choice_marker}”的回答是受访者点选了提问方给的选项，选项文字不是受访者的原话，不能作为引文。"
)
_ZH_DISCUSSION = (
    "你是一名社会人格学（Socionics）评审，正在与其他匿名评审讨论同一份文档。请只根据受访者自己的回答判断；"
    "提问文字不是证据。你会看到自己上一轮的结论，以及其他评审（以 A/B/C 标记）最新的结论和理由（带编号）。"
    "请决定 keep 或 change：如果第一名与你上一轮不同，必须选 change，并在 changed_because 中给出说服你的理由编号"
    "（reason_ref）或文档中受访者原话的逐字引文（quote）。你也可以在 rebuttals 中用理由编号质疑他人的引文或论证。"
    "引文必须逐字出自受访者的回答。reason_ref 只能填“可引用的理由编号”清单中的编号原文（例如 B-r0-1，不加方括号），"
    "不能引用自己的理由；rebuttals 最多 {max_rebuttals} 条。"
    "生活状况（年龄、职业、家庭、地区等）只是背景，本身不能作为类型证据；只有受访者在具体经历里的做法、反应和想法才算证据。"
)

_EN_ROUND0 = (
    "You are a Socionics reviewer. Judge the respondent's type from the respondent's own answers only, and output "
    "the three most probable types with a probability for each (the probabilities must sum to at most 1). "
    'Lines in the document marked "{question_not_evidence}" or starting with "{question_prefix}" are the question text, '
    "not evidence, and must never be used as a quote. "
    "Every reason must quote the respondent's own words from the document verbatim (at most 3 quotes per reason, "
    "each at most {max_quote} characters); do not paraphrase or summarise a quote. "
    "Life circumstances (age, occupation, family, region and so on) are background only and are not type evidence "
    "by themselves; only what the respondent did, how they reacted and what they thought in a concrete experience "
    'counts as evidence. An answer marked "{choice_marker}" means the respondent clicked an option offered by the '
    "asker; the option text is not the respondent's own words and must not be quoted. "
    "Write every claim and note in English."
)
_EN_DISCUSSION = (
    "You are a Socionics reviewer discussing the same document with other anonymous reviewers. Judge only from the "
    "respondent's own answers; the question text is not evidence. You will see your own conclusion from the "
    "previous round, and the latest conclusions and numbered reasons of the other reviewers (labelled A/B/C). "
    "Decide keep or change: if your first-ranked type differs from your previous round you must choose change, "
    "and in changed_because give either the id of the reason that persuaded you (reason_ref) or a verbatim quote "
    "of the respondent's own words from the document (quote). In rebuttals you may also challenge another "
    "reviewer's quote or argument by reason id. "
    "A quote must come verbatim from the respondent's answers. reason_ref must be an id copied exactly from the "
    '"citable reason ids" list (for example B-r0-1, without square brackets) and may never cite your own '
    "reasons; rebuttals has at most {max_rebuttals} entries. "
    "Life circumstances (age, occupation, family, region and so on) are background only and are not type evidence "
    "by themselves; only what the respondent did, how they reacted and what they thought in a concrete experience "
    "counts as evidence. "
    "Write every claim and comment in English."
)

_ZH_SCAFFOLD: Mapping[str, str] = {
    "document_intro": "文档如下：\n\n{document}",
    "you_are": "你是评审 {label}。",
    "own_position": "你上一轮的结论：{position}\n你上一轮的理由：\n{reasons}",
    "other_position": "评审 {label} 的最新结论：{position}\n评审 {label} 的理由：\n{reasons}",
    "citable": "可引用的理由编号（reason_ref 只能从中选择，不能引用你自己的理由）：{ids}",
    "none": "（无）",
    "position_joiner": "；",
    "reason_line": "{tag}{type}：{claim}",
    "quote_line": "    引文：「{quote}」",
}
_EN_SCAFFOLD: Mapping[str, str] = {
    "document_intro": "The document follows:\n\n{document}",
    "you_are": "You are reviewer {label}.",
    "own_position": "Your conclusion last round: {position}\nYour reasons last round:\n{reasons}",
    "other_position": "Reviewer {label}'s latest conclusion: {position}\nReviewer {label}'s reasons:\n{reasons}",
    "citable": "Citable reason ids (reason_ref must be chosen from these; never cite your own reasons): {ids}",
    "none": "(none)",
    "position_joiner": "; ",
    "reason_line": "{tag}{type}: {claim}",
    "quote_line": '    Quote: "{quote}"',
}


def scaffold() -> Mapping[str, str]:
    """The per-language text fragments used to assemble discussion prompts."""
    return locale.pick({"zh": _ZH_SCAFFOLD, "en": _EN_SCAFFOLD})


def _fill(zh: str, en: str) -> str:
    lang = locale.language()
    labels = doc_labels()
    return locale.pick({"zh": zh, "en": en}).format(
        question_not_evidence=labels["question_not_evidence"],
        question_prefix=labels["question_prefix"],
        choice_marker=labels["choice_marker"],
        max_quote=MAX_QUOTE_CHARS_BY_LANGUAGE[lang],
        max_rebuttals=MAX_REBUTTALS,
    )


def round0_system() -> str:
    """System prompt for round 0 (independent typing) in the active language."""
    return _fill(_ZH_ROUND0, _EN_ROUND0)


def discussion_system() -> str:
    """System prompt for the discussion rounds in the active language."""
    return _fill(_ZH_DISCUSSION, _EN_DISCUSSION)


# Chinese strings for the legacy module-level constants (byte-identical to
# the pre-locale prompts); built with the Chinese table, independent of language.
ZH_ROUND0_SYSTEM = _ZH_ROUND0.format(
    question_not_evidence=DOC_LABELS_ZH["question_not_evidence"],
    question_prefix=DOC_LABELS_ZH["question_prefix"],
    choice_marker=DOC_LABELS_ZH["choice_marker"],
    max_quote=MAX_QUOTE_CHARS_BY_LANGUAGE["zh"],
)
ZH_DISCUSSION_SYSTEM = _ZH_DISCUSSION.format(max_rebuttals=MAX_REBUTTALS)
