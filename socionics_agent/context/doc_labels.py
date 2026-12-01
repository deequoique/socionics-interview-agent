"""Per-language labels of the rendered subject document.

One table feeds both the renderer (``render.py``, ``build_interview.py``) and
the panel prompts that describe these labels (``report/panel/protocol.py``),
so a document and the prompt reading it always switch language together.
Everything is looked up at call time via :func:`socionics_agent.locale.pick`.
"""

from __future__ import annotations

from collections.abc import Mapping

from .. import locale

__all__ = ["ZH", "EN", "doc_labels", "panel_prompt_labels"]

ZH: Mapping[str, str] = {
    "mask_token": "[类型代码]",
    "source_questionnaire": "问卷",
    "source_interview": "访谈",
    "source_mixed": "混合",
    "header": (
        "来源: {source} | 总片段数: {total} | 问答: {answers} | 导入文本: {imports} | "
        "用户发言: {turns} | 事件: {facts}"
    ),
    "none": "无",
    "unknown": "未知",
    "answer_header": "[{qid} | 元素: {elements} | 题面要求: {demands} | 可自然观察: {observable}]",
    "import_header": "[导入文本 {n}]",
    "turn_open_numbered": "[第{n}轮 | 用户发言",
    "turn_open": "[用户发言",
    "turn_probe": " | 回应探针: {element}{suffix}",
    "turn_panel_numbered": "[第{n}轮 | 用户发言]",
    "turn_panel": "[用户发言]",
    "fact_header": "[事件 {n} | 领域: {domain}]",
    "review_summary_header": "[访谈复核摘要（用户确认过的转述，不能作为引文证据）]",
    "theory_header": "[理论参考（检索结果）]",
    "question_prefix": "问:",
    "answer_prefix": "答:",
    "question_not_evidence": "提问（不是证据）",
    "answer_label": "回答",
    "choice_marker": "（选择）",
    "choice_answer": "（选择）在「{options}」中选了「{choice}」",
    "fact_situation": "情境",
    "fact_action": "行动",
    "fact_factors": "决定因素",
    "fact_outcome": "结果",
    "fact_joiner": "、",
}

EN: Mapping[str, str] = {
    "mask_token": "[type code]",
    "source_questionnaire": "questionnaire",
    "source_interview": "interview",
    "source_mixed": "mixed",
    "header": (
        "Source: {source} | Total segments: {total} | Q&A: {answers} | Imported text: {imports} | "
        "User turns: {turns} | Events: {facts}"
    ),
    "none": "none",
    "unknown": "unknown",
    "answer_header": "[{qid} | Elements: {elements} | Question requires: {demands} | Naturally observable: {observable}]",
    "import_header": "[Imported text {n}]",
    "turn_open_numbered": "[Turn {n} | User speech",
    "turn_open": "[User speech",
    "turn_probe": " | Responds to probe: {element}{suffix}",
    "turn_panel_numbered": "[Turn {n} | User speech]",
    "turn_panel": "[User speech]",
    "fact_header": "[Event {n} | Domain: {domain}]",
    "review_summary_header": "[Interview review summary (a restatement the user confirmed; not quotable evidence)]",
    "theory_header": "[Theory reference (retrieved passages)]",
    "question_prefix": "Q:",
    "answer_prefix": "A:",
    "question_not_evidence": "Question (not evidence)",
    "answer_label": "Answer",
    "choice_marker": "(Choice)",
    "choice_answer": '(Choice) picked "{choice}" from the options "{options}"',
    "fact_situation": "Situation",
    "fact_action": "Action",
    "fact_factors": "Deciding factors",
    "fact_outcome": "Outcome",
    "fact_joiner": ", ",
}


def doc_labels() -> Mapping[str, str]:
    return locale.pick({"zh": ZH, "en": EN})


def panel_prompt_labels() -> tuple[str, ...]:
    """The document labels the panel prompts tell the model about (current language)."""

    table = doc_labels()
    return (table["question_not_evidence"], table["question_prefix"], table["choice_marker"])
