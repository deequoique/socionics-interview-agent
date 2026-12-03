"""Scribe prompt and loop messages, one set per language, chosen at call time.

``loop.SYSTEM_PROMPT`` / ``NUDGE`` stay as the Chinese strings for existing
importers; the loop itself calls these functions.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

from ... import locale
from . import schema

__all__ = ["messages", "refs_instruction", "system_prompt"]

_SYSTEM = {
    "zh": (
        "你是一名索奇尼克（Socionics）报告撰写助手。评审结论已经确定，你不能更改结论。"
        "请用理论检索工具查证后，为报告写两部分：理论依据（每条是一个理论论断，并引用你检索到的段落编号）"
        "和讨论纪要（简短中文，概述评审过程；输入中没有评审讨论时留空字符串）。"
        "你自己决定查什么、查几次；所有引用的 passage_ids 必须来自本次工具返回的段落。"
        "最多可调用理论工具 {max_calls} 次，完成后必须调用函数 {submit} 提交，不要用普通文本回答。"
        "如果输入中有 panel_theory_claims，可在 checked_claims 中对照检索到的段落，说明其是否与理论一致。"
    ),
    "en": (
        "You are a Socionics report-writing assistant. The panel's verdict is already decided and you must not "
        "change it. Use the theory search tools to check the theory, then write two parts of the report: the "
        "theory basis (each item is one theoretical claim that cites the passage ids you retrieved) and the "
        "discussion summary (brief English, at most 150 words and well under {max_summary_chars} characters, "
        "summarising how the panel deliberated; leave it an empty string when the input contains no panel discussion). Write every claim and note in English. "
        "You decide what to look up and how often; every cited passage_ids entry must come from passages returned "
        "by the tools in this session. "
        "You may call the theory tools at most {max_calls} times; when done you must submit by calling the "
        "function {submit}, and must not answer in plain text. "
        "If the input contains panel_theory_claims, you may compare them with the retrieved passages in "
        "checked_claims and say whether each is consistent with the theory."
    ),
}

_MESSAGES = {
    "zh": {
        "nudge": "请调用函数 {submit} 提交。",
        "refs_none": "输入中没有评审理由，不要提交 checked_claims。",
        "refs_some": "checked_claims 的 ref 只能取这些值：{refs}；用不上就不要提交 checked_claims。",
        "repair": "上一次提交未通过校验：{error}。请只修正这个问题，并重新调用 {submit}。",
        "json_error": "参数不是合法 JSON",
        "bad_args": "参数不是合法 JSON：{error}",
        "calls_used_up": "工具调用次数已用完，请调用 {submit} 提交。",
        "unknown_tool": "未知工具 {name}",
        "tool_failed": "工具调用失败：{error}",
    },
    "en": {
        "nudge": "Please submit by calling the function {submit}.",
        "refs_none": "The input has no panel reasons; do not submit checked_claims.",
        "refs_some": (
            "The ref of a checked_claims entry may only be one of these values: {refs}; "
            "if none applies, do not submit checked_claims."
        ),
        "repair": (
            "Your previous submission failed validation: {error}. Fix only that problem and call {submit} again."
        ),
        "json_error": "The arguments are not valid JSON",
        "bad_args": "The arguments are not valid JSON: {error}",
        "calls_used_up": "The tool-call budget is used up; please submit by calling {submit}.",
        "unknown_tool": "Unknown tool {name}",
        "tool_failed": "Tool call failed: {error}",
    },
}


def messages() -> Mapping[str, str]:
    """The loop's nudge and repair messages in the active language."""
    return locale.pick(_MESSAGES)


def system_prompt(max_calls: int, submit: str) -> str:
    """The scribe system prompt in the active language, with the tool-call budget and submit tool name filled in."""
    return locale.pick(_SYSTEM).format(
        max_calls=max_calls, submit=submit, max_summary_chars=schema.max_summary_chars()
    )


def refs_instruction(refs: Collection[str]) -> str:
    """Tell the model which panel refs it may cite, or that there are none."""
    table = messages()
    if not refs:
        return table["refs_none"]
    return table["refs_some"].format(refs=", ".join(sorted(refs)))
