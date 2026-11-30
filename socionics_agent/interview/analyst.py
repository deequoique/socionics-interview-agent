"""The typing analyst: a background agent that decides what is worth learning next.

It reads the whole conversation (user words and interviewer words), may call the
theory MCP tools (theory search, element/position/type lookups, probe intents),
and submits a structured analysis: who the person currently leans toward, which
evidence points where, what is still unclear, and one *question intent* for the
interviewer. The analyst never talks to the respondent; its ``leaning`` is
private (notebook technical details only) and is never given to the interviewer
or the report panel.

The tool loop mirrors the report scribe's (``report/scribe/loop.py``): the real
stdio MCP server, ``tool_choice: "auto"``, a bounded number of tool calls, one
repair turn for an invalid submission, and a hard wall-clock deadline enforced
from a daemon thread. Helpers shared with the scribe are imported from there.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import json
import re
import time
from typing import Any

from .. import config
from ..constants import SOCIONICS_TYPES
from ..label_safety import contains_type_label
from ..theory_vocab import ELEMENTS
from .diagnostics import measured, observe
from .observations import locate_verbatim_span

MAX_TOOL_CALLS = 4
ANALYST_TIMEOUT_SECONDS = 90
ANALYST_MAX_TOKENS = 1800
MAX_DIALOGUE_MESSAGES = 40
MAX_RETRIEVED_PASSAGES = 8
SUBMIT_TOOL_NAME = "submit_analysis"

_THEORY_WORD_RE = re.compile(r"(?<![A-Za-z])(?:Ti|Te|Fi|Fe|Ni|Ne|Si|Se)(?![A-Za-z])")

SYSTEM_PROMPT = (
    "你是一名索奇尼克（Socionics）判型分析员，在后台阅读访谈对话，不直接和用户说话。"
    "你的任务：判断目前最可能是哪几个类型，找出还分不清的地方，并给访谈者一个“下一步想了解什么”的问题意图。\n"
    "规则：\n"
    "1. 只根据用户的原话判断。访谈者的话不是证据。key_evidence 里的 quote 必须逐字摘自用户的话，不要改写。\n"
    "2. 你可以调用工具：search_theory / get_element / get_model_a_position / get_type_profile 查理论；"
    "probe_intents 查某个信息元素或对比项“想观察什么”。只参考它想看到的线索，不要照搬题面。"
    f"最多调用工具 {MAX_TOOL_CALLS} 次，不必每次都调用；写 leaning 之前，建议先用 search_theory 或 get_type_profile 核对一次相关理论段落。\n"
    "3. next_intent 不是一句问话，而是说明“想了解什么、什么样的经历能看出来”。要日常、具体、好回答："
    "优先顺着用户刚讲过的某件事追问一个点（anchor 里逐字引用用户的话），其次请用户讲一件相关的具体经历。"
    "learn、kind_of_experience、anchor 里用大白话，不要出现类型代码、信息元素名（如 Ne、Fi）或理论术语。\n"
    "4. 如果用户这一轮表示不想聊、敷衍或在求建议，仍要给出一个更轻、更容易回答的意图（换一个日常小切入点），不要逼问。\n"
    "5. 如果用户拒绝或回避过某个话题（例如说“不想聊这个”），整份分析都不要围绕它：unresolved 的 why、next_intent（learn、kind_of_experience、anchor）永远不要再指向或描述它，改从其他日常经历入手；"
    "拒绝之前已经说过的话可以留在 key_evidence，但不要据此规划下一步。\n"
    "6. 指代用户时一律写“用户”，不要假设性别，不要写“他”或“她”。\n"
    "7. 证据太少时 leaning 可以为空或把握很低，不要硬判。enough_to_type 只在证据足以区分最前面两个类型时才为 true。\n"
    "8. 生活状况（年龄、职业、家庭、地区等）只是背景，本身不能作为类型证据，只用来找话题（例如“程序员”不能推出逻辑型）；"
    "只有用户在具体经历里的做法、反应和想法才算证据。request.known_background 若有，只用来选话题，不要写进 key_evidence。\n"
    "9. 兴趣地图：根据用户自己提过的内容，在 life_domains 里列出用户的生活领域（如学业、实习、运动、家人），"
    "engagement 写 high/medium/low（哪个话题回得多、聊得起劲就是 high），note 用大白话一句；"
    "main_thread 写一条建议深聊的主线（短语，没有就填 null）。episode_told 在用户已讲过一件具体的经历（有过程、有做法或反应）时为 true。\n"
    "10. next_intent 必须锚定在用户自己提过的生活领域或经历里，优先在 main_thread 上往深里聊，不要凭空换到用户没提过的场景。"
    "如果拿不出有意义的下一步，learn 写“没有合适的下一步，可以问用户想聊什么”。用户连续几轮回得很短时同理。\n"
    "11. dialogue 里带 answer_kind=choice 的用户消息是点选了访谈者给的选项，选项文字不是用户的原话：只算较弱的信号，不能引用为 quote 或 anchor；"
    "遇到这类回答，下一步意图优先请用户举一个对应的具体经历。\n"
    "12. 完成后必须调用函数 " + SUBMIT_TOOL_NAME + " 提交，不要用普通文本回答。"
)
NUDGE = f"请调用函数 {SUBMIT_TOOL_NAME} 提交。"


class AnalysisInvalid(ValueError):
    """The submitted analysis broke a hard rule (our own message, never provider text)."""


def _short_text(value: Any, name: str, *, limit: int, required: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        if required:
            raise AnalysisInvalid(f"{name} 不能为空")
        return ""
    return value.strip()[:limit]


def _mentions_theory(text: str) -> bool:
    return contains_type_label(text) or bool(_THEORY_WORD_RE.search(text))


ENGAGEMENTS = ("high", "medium", "low")


def _normalize_domains(raw: Any) -> list[dict[str, str]]:
    domains: list[dict[str, str]] = []
    for entry in raw or ():
        if not isinstance(entry, Mapping):
            continue
        domain = _short_text(entry.get("domain"), "domain", limit=20)
        note = _short_text(entry.get("note"), "note", limit=80)
        engagement = entry.get("engagement")
        if not domain or engagement not in ENGAGEMENTS or _mentions_theory(f"{domain} {note}"):
            continue
        domains.append({"domain": domain, "engagement": engagement, "note": note})
    return domains[:6]


def normalize_analysis(raw: Any, user_texts: Sequence[str]) -> dict[str, Any]:
    """Validate one submitted analysis into the stored shape.

    Hard failures (``AnalysisInvalid``): not an object, no usable ``learn``,
    theory words inside ``next_intent``. Everything else degrades: an invalid
    ``leaning``/``unresolved`` entry is dropped, evidence whose quote is not
    verbatim in a user turn is dropped, a non-verbatim ``anchor`` becomes null.
    """

    if not isinstance(raw, Mapping):
        raise AnalysisInvalid("提交内容必须是对象")
    intent = raw.get("next_intent")
    if not isinstance(intent, Mapping):
        raise AnalysisInvalid("next_intent 必须是对象")
    learn = _short_text(intent.get("learn"), "next_intent.learn", limit=200, required=True)
    kind = _short_text(intent.get("kind_of_experience"), "next_intent.kind_of_experience", limit=200)
    anchor_raw = _short_text(intent.get("anchor"), "next_intent.anchor", limit=200)
    anchor = None
    if anchor_raw:
        for text in user_texts:
            anchor = locate_verbatim_span(anchor_raw, text)
            if anchor:
                break
    if _mentions_theory(f"{learn} {kind}"):
        raise AnalysisInvalid("next_intent 里不要出现类型代码或信息元素名，请改成大白话")

    leaning: list[dict[str, Any]] = []
    for entry in raw.get("leaning") or ():
        if not isinstance(entry, Mapping) or entry.get("type") not in SOCIONICS_TYPES:
            continue
        confidence = entry.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            continue
        leaning.append({"type": entry["type"], "confidence": round(min(1.0, max(0.0, float(confidence))), 3)})
    leaning = sorted(leaning, key=lambda item: -item["confidence"])[:3]

    evidence: list[dict[str, str]] = []
    for entry in raw.get("key_evidence") or ():
        if not isinstance(entry, Mapping) or not isinstance(entry.get("quote"), str):
            continue
        quote = next((found for text in user_texts if (found := locate_verbatim_span(entry["quote"], text))), None)
        if quote is None:
            observe("analyst", "evidence_not_verbatim")
            continue
        evidence.append({"quote": quote, "points_to": _short_text(entry.get("points_to"), "points_to", limit=20)})

    unresolved: list[dict[str, Any]] = []
    valid_labels = set(ELEMENTS) | set(SOCIONICS_TYPES)
    for entry in raw.get("unresolved") or ():
        if not isinstance(entry, Mapping):
            continue
        between = entry.get("between")
        why = _short_text(entry.get("why"), "why", limit=200)
        if (not isinstance(between, Sequence) or isinstance(between, str) or len(between) != 2
                or any(item not in valid_labels for item in between) or not why):
            continue
        unresolved.append({"between": list(between), "why": why})

    main_thread = _short_text(raw.get("main_thread"), "main_thread", limit=40) or None
    if main_thread and _mentions_theory(main_thread):
        main_thread = None
    return {
        "leaning": leaning,
        "key_evidence": evidence[:6],
        "unresolved": unresolved[:3],
        "next_intent": {"learn": learn, "kind_of_experience": kind, "anchor": anchor},
        "enough_to_type": raw.get("enough_to_type") is True,
        "life_domains": _normalize_domains(raw.get("life_domains")),
        "main_thread": main_thread,
        "episode_told": raw.get("episode_told") is True,
    }


def build_analyst_request(
    turns: Sequence[Any], previous: Mapping[str, Any] | None,
    known_background: Mapping[str, str] | None = None,
    choice_turn_ids: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Dialogue (user and interviewer words only) plus the analyst's own previous result."""

    dialogue = [
        {"speaker": turn.speaker, "text": turn.text,
         **({"answer_kind": "choice"} if turn.turn_id in choice_turn_ids else {})}
        for turn in turns
        if turn.speaker in {"user", "assistant"} and turn.turn_kind not in {"verification", "guardrail_blocked"}
    ][-MAX_DIALOGUE_MESSAGES:]
    carried = None
    if previous:
        carried = {key: previous[key] for key in ("leaning", "unresolved", "next_intent", "life_domains", "main_thread") if key in previous}
    request: dict[str, Any] = {"dialogue": dialogue, "previous_analysis": carried}
    if known_background:
        request["known_background"] = dict(known_background)
    return request


def request_user_texts(request: Mapping[str, Any]) -> tuple[str, ...]:
    # A clicked option is the interviewer's wording, not the user's: never a verbatim source.
    return tuple(
        item["text"] for item in request["dialogue"]
        if item["speaker"] == "user" and item.get("answer_kind") != "choice"
    )


# --- Providers --------------------------------------------------------------------------------


class DeterministicAnalyst:
    """Offline fixture: a plain intent, no tools, ``enough_to_type`` after four user turns."""

    model_version = "deterministic-analyst.v1"

    def analyze(self, request: Mapping[str, Any]) -> dict[str, Any]:
        users = request_user_texts(request)
        last = users[-1] if users else ""
        anchor = last if 0 < len(last) <= 40 else None
        return normalize_analysis(
            {
                "leaning": [],
                "key_evidence": [],
                "unresolved": [],
                "next_intent": {
                    "learn": "了解他遇到突发变化时先做什么、怎么想",
                    "kind_of_experience": "最近一次计划被打乱的小事",
                    "anchor": anchor,
                },
                "enough_to_type": len(users) >= 4,
                "life_domains": [],
                "main_thread": None,
                "episode_told": len(users) >= 3,
            },
            users,
        )


def _submit_tool() -> dict[str, Any]:
    pair = {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2}
    return {
        "type": "function",
        "function": {
            "name": SUBMIT_TOOL_NAME,
            "description": "Submit the analysis: leaning, evidence, unresolved contrasts and the next question intent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "leaning": {"type": "array", "items": {"type": "object", "properties": {
                        "type": {"type": "string"}, "confidence": {"type": "number"}},
                        "required": ["type", "confidence"]}},
                    "key_evidence": {"type": "array", "items": {"type": "object", "properties": {
                        "quote": {"type": "string"}, "points_to": {"type": "string"}},
                        "required": ["quote", "points_to"]}},
                    "unresolved": {"type": "array", "items": {"type": "object", "properties": {
                        "between": pair, "why": {"type": "string"}}, "required": ["between", "why"]}},
                    "next_intent": {"type": "object", "properties": {
                        "learn": {"type": "string"}, "kind_of_experience": {"type": "string"},
                        "anchor": {"type": ["string", "null"]}}, "required": ["learn", "kind_of_experience"]},
                    "enough_to_type": {"type": "boolean"},
                    "life_domains": {"type": "array", "items": {"type": "object", "properties": {
                        "domain": {"type": "string"},
                        "engagement": {"type": "string", "enum": list(ENGAGEMENTS)},
                        "note": {"type": "string"}}, "required": ["domain", "engagement"]}},
                    "main_thread": {"type": ["string", "null"]},
                    "episode_told": {"type": "boolean"},
                },
                "required": ["leaning", "key_evidence", "unresolved", "next_intent", "enough_to_type",
                             "life_domains", "main_thread", "episode_told"],
            },
        },
    }


def _convert_tools(mcp_tools: Sequence[Any]) -> list[dict[str, Any]]:
    converted = [
        {"type": "function", "function": {"name": tool.name, "description": tool.description or "",
                                          "parameters": dict(tool.input_schema)}}
        for tool in mcp_tools
    ]
    converted.append(_submit_tool())
    return converted


def _call_summary(name: str, arguments: Mapping[str, Any]) -> dict[str, str]:
    detail = ", ".join(str(value) for value in arguments.values() if value not in (None, ""))
    return {"tool": name, "query": detail[:80]}


class _Run:
    def __init__(self) -> None:
        self.deadline = time.monotonic() + ANALYST_TIMEOUT_SECONDS
        self.calls: list[dict[str, str]] = []
        self.titles: dict[str, str] = {}
        self.tool_names: list[str] = []

    def remaining(self) -> float:
        return max(0.001, self.deadline - time.monotonic())


class ProviderAnalyst:
    """Chat Completions tool loop against the real stdio MCP server.

    ``client`` is the interview's OpenAI-compatible client; its ``chat.completions``
    is used directly because the loop needs ``tools`` with ``tool_choice: auto``,
    which the Responses translation layer does not carry. On SiliconFlow the
    request disables thinking and uses ``max_tokens`` like every other call there.
    """

    def __init__(self, client: Any, *, model: str, server_params: Any | None = None) -> None:
        self.client = client
        self.model = model
        self.model_version = model
        self._server_params = server_params
        self._siliconflow = config.base_url() == config.SILICONFLOW_BASE_URL

    def analyze(self, request: Mapping[str, Any]) -> dict[str, Any]:
        from ..report.scribe.loop import _run_with_deadline, mcp_available

        run = _Run()
        users = request_user_texts(request)
        try:
            if mcp_available():
                output = _run_with_deadline(
                    lambda: asyncio.run(self._session(request, users, run)), ANALYST_TIMEOUT_SECONDS,
                )
            else:
                observe("analyst", "mcp_missing")
                output = self._converse_sync(request, users, run)
        except TimeoutError as exc:
            raise AnalysisInvalid("analyst timeout") from exc
        output["tool_calls"] = list(run.calls)
        output["retrieved_passages"] = [
            {"passage_id": pid, "title": title} for pid, title in list(run.titles.items())[:MAX_RETRIEVED_PASSAGES]
        ]
        return output

    # -- MCP session ------------------------------------------------------------------------

    async def _session(self, request: Mapping[str, Any], users: Sequence[str], run: _Run) -> dict[str, Any]:
        from mcp import Client

        from ..report.scribe.loop import _server_params

        params = self._server_params if self._server_params is not None else _server_params()
        client_cm = Client(params)
        client = await asyncio.wait_for(client_cm.__aenter__(), run.remaining())
        try:
            listed = await asyncio.wait_for(client.list_tools(), run.remaining())
            tools = _convert_tools(list(listed.tools))
            run.tool_names = [t["function"]["name"] for t in tools if t["function"]["name"] != SUBMIT_TOOL_NAME]
            return await self._converse(client, tools, request, users, run)
        finally:
            try:
                await asyncio.wait_for(client_cm.__aexit__(None, None, None), 5)
            except Exception:
                pass

    def _converse_sync(self, request: Mapping[str, Any], users: Sequence[str], run: _Run) -> dict[str, Any]:
        return asyncio.run(self._converse(None, [_submit_tool()], request, users, run))

    def _completion(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], run: _Run) -> Any:
        kwargs: dict[str, Any] = {
            "model": self.model, "messages": messages, "tools": tools, "tool_choice": "auto",
            "timeout": min(run.remaining(), config.timeout_seconds()),
        }
        if self._siliconflow:
            kwargs["max_tokens"] = ANALYST_MAX_TOKENS
            kwargs["extra_body"] = dict(config.NO_THINKING)
        else:
            kwargs["max_completion_tokens"] = ANALYST_MAX_TOKENS
        return self.client.chat.completions.create(**kwargs)

    async def _converse(
        self, client: Any, tools: list[dict[str, Any]], request: Mapping[str, Any],
        users: Sequence[str], run: _Run,
    ) -> dict[str, Any]:
        from ..report.scribe.loop import _assistant_message, _parse_arguments

        submit_only = [t for t in tools if t["function"]["name"] == SUBMIT_TOOL_NAME]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
        ]
        nudged = repaired = False
        for _ in range(MAX_TOOL_CALLS + 5):
            offered = tools if len(run.calls) < MAX_TOOL_CALLS else submit_only
            with measured("analyst_model"):
                response = self._completion(messages, offered, run)
            message = response.choices[0].message if getattr(response, "choices", None) else None
            calls = list(getattr(message, "tool_calls", None) or [])
            messages.append(_assistant_message(message, calls))
            if not calls:
                if nudged:
                    raise AnalysisInvalid("analyst did not submit")
                nudged = True
                messages.append({"role": "user", "content": NUDGE})
                continue
            submit_call = None
            for call in calls:
                if call.function.name == SUBMIT_TOOL_NAME:
                    submit_call = submit_call or call
                    continue
                messages.append(await self._tool_turn(client, call, run))
            if submit_call is None:
                continue
            try:
                return normalize_analysis(_parse_arguments(submit_call.function.arguments), users)
            except Exception as exc:
                if repaired or not isinstance(exc, (AnalysisInvalid, ValueError)):
                    raise AnalysisInvalid(f"submission rejected: {exc}"[:120]) from exc
                repaired = True
                messages.append({
                    "role": "tool", "tool_call_id": submit_call.id,
                    "content": f"上一次提交未通过校验：{exc}。请只修正这个问题，并重新调用 {SUBMIT_TOOL_NAME}。",
                })
        raise AnalysisInvalid("analyst did not submit")

    async def _tool_turn(self, client: Any, call: Any, run: _Run) -> dict[str, Any]:
        from ..report.scribe.loop import _parse_arguments, _passages, _tool_payload

        name = call.function.name
        try:
            arguments = _parse_arguments(call.function.arguments)
        except ValueError:
            return {"role": "tool", "tool_call_id": call.id, "content": "参数不是合法 JSON"}
        if client is None or name not in run.tool_names:
            return {"role": "tool", "tool_call_id": call.id, "content": f"未知工具 {name}"}
        if len(run.calls) >= MAX_TOOL_CALLS:
            return {"role": "tool", "tool_call_id": call.id,
                    "content": f"工具调用次数已用完，请调用 {SUBMIT_TOOL_NAME} 提交。"}
        run.calls.append(_call_summary(name, arguments))
        try:
            with measured(f"analyst_tool_{name}"):
                result = await asyncio.wait_for(client.call_tool(name, arguments), run.remaining())
            payload = _tool_payload(result)
            if not getattr(result, "is_error", False):
                for passage in _passages(payload):
                    run.titles[passage["id"]] = str(passage.get("title", passage["id"]))
            content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        except Exception as exc:
            content = f"工具调用失败：{type(exc).__name__}"
        return {"role": "tool", "tool_call_id": call.id, "content": content}


__all__ = [
    "ANALYST_TIMEOUT_SECONDS",
    "AnalysisInvalid",
    "DeterministicAnalyst",
    "MAX_TOOL_CALLS",
    "ProviderAnalyst",
    "SUBMIT_TOOL_NAME",
    "build_analyst_request",
    "normalize_analysis",
    "request_user_texts",
]
