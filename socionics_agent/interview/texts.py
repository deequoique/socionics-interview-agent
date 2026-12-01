"""Short fixed texts and per-language limits for the free-conversation flow.

Every entry is ``{"zh": ..., "en": ...}`` and is read at call time through
``locale.pick`` (never at import time), so a request's language decides the
wording. The long LLM prompts live next to their modules in ``*_prompts.py``.

The Chinese values are the pre-localisation wording and must not change: the
modules keep their old constant names as aliases of the ``zh`` entries.
"""

from __future__ import annotations

from ..locale import language, pick

# --- interviewer -----------------------------------------------------------------------------

FALLBACK_REPLY = {
    "zh": "嗯，我听着呢。你可以接着说，也可以聊聊你现在更想说的小事。",
    "en": "I'm listening. Feel free to keep going, or tell me about something small that's on your mind right now.",
}
PROVIDER_FAILURE_REPLY = {
    "zh": "抱歉，我刚才没接上。你可以再说一遍，或者接着往下说。",
    "en": "Sorry, I lost the thread for a moment. Could you say that again, or just carry on?",
}
REWRITE_NOTE = {
    "zh": "上一版回复里出现了类型代码或内部编号，不允许。请重写，只用日常说法，不要出现任何类型名、代码或编号。",
    "en": "The previous reply contained a type code or an internal id, which is not allowed. "
          "Rewrite it using everyday wording only, with no type names, codes or ids.",
}

# Deterministic offline interviewer (fixture; also used when no provider key is set).
GREETING_WITH_JOB = {
    "zh": "你好，我们随便聊聊。{who}，最近主要在忙些什么呢？",
    "en": "Hi, let's just chat. {who}, what have you mostly been busy with lately?",
}
WHO_WITH_JOB = {"zh": "看你是{job}", "en": "I see you work as {job}"}
WHO_WITHOUT_JOB = {"zh": "先聊聊你的日常", "en": "Let's start with your everyday life"}
GREETING_NO_BACKGROUND = {
    "zh": "你好，我们随便聊聊，不用准备什么。你平时主要在忙些什么呢？",
    "en": "Hi, let's just chat, no preparation needed. What do you usually spend your time on?",
}
GETTING_TO_KNOW_REPLY = {
    "zh": "听起来挺有意思的。你平时主要在忙些什么呢？",
    "en": "That sounds interesting. What do you usually spend your time on?",
}
GETTING_TO_KNOW_OPTIONS = {"zh": ["上学", "工作", "其他"], "en": ["Studying", "Working", "Something else"]}
WRAP_UP_OFFER = {
    "zh": "我们已经聊了不少了，要不要先聊到这儿？",
    "en": "We've talked quite a bit already. Shall we wrap up here?",
}
CALM_REPLY = {
    "zh": "好的，我们不着急。你想先聊点什么都可以。",
    "en": "Sure, no rush. We can talk about whatever you like.",
}
FOLLOW_UP_WITH_ANCHOR = {"zh": "你说到“{anchor}”，", "en": "You mentioned \"{anchor}\", "}
FOLLOW_UP_NO_ANCHOR = {"zh": "那件事里，", "en": "In that situation, "}
FOLLOW_UP_QUESTION = {"zh": "当时你是怎么做的？", "en": "what did you do at the time?"}
NEW_STORY_REPLY = {
    "zh": "最近有没有哪天过得和平时不太一样？说说那天吧。",
    "en": "Has there been a day lately that felt different from usual? Tell me about it.",
}

# Option texts that carry no information; the English set is added on top of the Chinese one.
FILLER_OPTIONS = {
    "zh": frozenset({
        "嗯", "嗯嗯", "哦", "哦哦", "啊", "好", "好的", "行", "对", "是", "是的", "不是", "没有", "不知道", "不清楚",
        "不想聊这个", "不想说", "不想聊", "跳过", "随便", "都行", "无所谓", "一般", "还好", "还行",
    }),
    "en": frozenset({
        "hmm", "mm", "mmhm", "uh", "uhh", "um", "yes", "no", "yeah", "yep", "nope", "ok", "okay", "sure", "fine",
        "idk", "dontknow", "notsure", "dontknowreally", "skip", "pass", "whatever", "maybe", "meh", "soso",
        "dontwanttotalkaboutit", "rathernotsay", "nothing", "none", "noidea",
    }),
}

# --- analyst ---------------------------------------------------------------------------------

NUDGE = {
    "zh": "请调用函数 {tool} 提交。",
    "en": "Please call the function {tool} to submit.",
}
ANALYSIS_EMPTY = {"zh": "{name} 不能为空", "en": "{name} must not be empty"}
ANALYSIS_NOT_OBJECT = {"zh": "提交内容必须是对象", "en": "The submission must be an object"}
ANALYSIS_INTENT_NOT_OBJECT = {"zh": "next_intent 必须是对象", "en": "next_intent must be an object"}
ANALYSIS_THEORY_WORDS = {
    "zh": "next_intent 里不要出现类型代码或信息元素名，请改成大白话",
    "en": "next_intent must not contain type codes or information element names; rewrite it in plain everyday words",
}
ANALYSIS_REPAIR = {
    "zh": "上一次提交未通过校验：{error}。请只修正这个问题，并重新调用 {tool}。",
    "en": "The previous submission failed validation: {error}. Fix only that problem and call {tool} again.",
}
TOOL_BAD_JSON = {"zh": "参数不是合法 JSON", "en": "The arguments are not valid JSON"}
TOOL_UNKNOWN = {"zh": "未知工具 {name}", "en": "Unknown tool {name}"}
TOOL_BUDGET_SPENT = {
    "zh": "工具调用次数已用完，请调用 {tool} 提交。",
    "en": "The tool-call budget is used up; call {tool} to submit.",
}
TOOL_FAILED = {"zh": "工具调用失败：{error}", "en": "Tool call failed: {error}"}
ANALYST_FIXTURE_LEARN = {
    "zh": "了解他遇到突发变化时先做什么、怎么想",
    "en": "How the user reacts first, and what they think, when something changes suddenly",
}
ANALYST_FIXTURE_KIND = {
    "zh": "最近一次计划被打乱的小事",
    "en": "A recent small occasion when a plan was disrupted",
}

# --- review card -----------------------------------------------------------------------------

REVIEW_YOU_MENTIONED = {"zh": "你提到：{clause}", "en": "You mentioned: {clause}"}
LEAD_FIRST = {"zh": "我先把听到的几件事记在这里：", "en": "Here are the things I've noted so far:"}
LEAD_CORRECTED = {"zh": "好，我改了一下。现在记下的是：", "en": "Okay, I've updated it. Here is what I have now:"}
LEAD_REMOVED = {"zh": "好，这一条不记了。现在记下的是：", "en": "Okay, I've dropped that one. Here is what I have now:"}
REVIEW_EMPTY = {
    "zh": "现在没有记下的内容了。你想补充什么直接说，或者点确认结束。",
    "en": "There's nothing noted right now. Tell me anything you'd like to add, or press confirm to finish.",
}
REVIEW_FOOTER = {
    "zh": "哪里不对直接告诉我，不想记的可以删掉；没问题就点确认。",
    "en": "If anything is off, just tell me; delete anything you don't want noted; if it all looks right, press confirm.",
}
GENERIC_REVIEW_ITEM = {"zh": "你和我聊了一些近况。", "en": "You told me a bit about how things have been lately."}

# --- coordinator / orchestrator --------------------------------------------------------------

RESUME_TEXT = {
    "zh": "好，我们慢慢来。想接着聊刚才的，或者换个轻松的话题，都可以。",
    "en": "Okay, let's take it slowly. We can pick up where we left off, or switch to something lighter.",
}
CLOSING_TEXT = {
    "zh": "好，谢谢你愿意聊这么多。我这就整理评审材料，报告生成后你可以在这里查看。",
    "en": "Thank you for sharing so much. I'll put the review material together now, "
          "and you can see the report here once it's ready.",
}
EMPTY_CLOSING_TEXT = {
    "zh": "好，那我们就先到这里。谢谢你抽时间来聊。",
    "en": "Okay, let's stop here. Thank you for taking the time to chat.",
}
ERROR_TEXT = {"zh": "这一步没成功，我们接着聊就行。", "en": "That step didn't work, but we can just keep talking."}

# --- limits ----------------------------------------------------------------------------------
# Counted in characters; English needs roughly 2.5x the characters for the same meaning
# (design D4). The prompts quote these numbers, so change both together.

LIMITS = {
    "zh": {
        "max_option_chars": 12,
        "max_item_chars": 80,
        "item_prompt_chars": 60,  # the review prompt asks for less than the hard cap
        "first_clause_chars": 50,  # the offline reviewer's quoted opening clause
        "analyst_domain": 20,
        "analyst_points_to": 20,
        "analyst_note": 80,
        "analyst_main_thread": 40,
        "analyst_long": 200,  # learn / kind_of_experience / anchor / why
        "analyst_fixture_anchor": 40,
    },
    "en": {
        "max_option_chars": 32,
        "max_item_chars": 200,
        "item_prompt_chars": 150,
        "first_clause_chars": 125,
        "analyst_domain": 50,
        "analyst_points_to": 50,
        "analyst_note": 200,
        "analyst_main_thread": 100,
        "analyst_long": 500,
        "analyst_fixture_anchor": 100,
    },
}


def text(table: dict[str, str], **fields: object) -> str:
    """The current language's entry, with ``str.format`` fields filled in."""

    value = pick(table)
    return value.format(**fields) if fields else value


def limit(name: str) -> int:
    return pick(LIMITS)[name]


def filler_options() -> frozenset[str]:
    """Chinese fillers always apply (a Chinese reply can arrive in either mode); English adds its own."""

    if language() == "en":
        return FILLER_OPTIONS["zh"] | FILLER_OPTIONS["en"]
    return FILLER_OPTIONS["zh"]
