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
from ..locale import pick
from ..theory_vocab import ELEMENTS
from .diagnostics import measured, observe
from .observations import locate_verbatim_span
from . import analyst_prompts, texts

MAX_TOOL_CALLS = 4
ANALYST_TIMEOUT_SECONDS = 90
ANALYST_MAX_TOKENS = 1800
MAX_DIALOGUE_MESSAGES = 40
MAX_RETRIEVED_PASSAGES = 8
SUBMIT_TOOL_NAME = "submit_analysis"

_THEORY_WORD_RE = re.compile(r"(?<![A-Za-z])(?:Ti|Te|Fi|Fe|Ni|Ne|Si|Se)(?![A-Za-z])")


def system_prompt() -> str:
    """The analyst system prompt in the active interface language, with the tool budget and submit-tool name filled in."""
    template = pick({"zh": analyst_prompts.ZH, "en": analyst_prompts.EN})
    return template.format(max_tool_calls=MAX_TOOL_CALLS, submit_tool=SUBMIT_TOOL_NAME)


# zh aliases for tests and old imports; calls use ``system_prompt()`` / ``texts``.
SYSTEM_PROMPT = analyst_prompts.ZH.format(max_tool_calls=MAX_TOOL_CALLS, submit_tool=SUBMIT_TOOL_NAME)
NUDGE = texts.NUDGE["zh"].format(tool=SUBMIT_TOOL_NAME)


class AnalysisInvalid(ValueError):
    """The submitted analysis broke a hard rule (our own message, never provider text)."""


def _short_text(value: Any, name: str, *, limit: int, required: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        if required:
            raise AnalysisInvalid(texts.text(texts.ANALYSIS_EMPTY, name=name))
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
        domain = _short_text(entry.get("domain"), "domain", limit=texts.limit("analyst_domain"))
        note = _short_text(entry.get("note"), "note", limit=texts.limit("analyst_note"))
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
        raise AnalysisInvalid(texts.text(texts.ANALYSIS_NOT_OBJECT))
    intent = raw.get("next_intent")
    if not isinstance(intent, Mapping):
        raise AnalysisInvalid(texts.text(texts.ANALYSIS_INTENT_NOT_OBJECT))
    long_limit = texts.limit("analyst_long")
    learn = _short_text(intent.get("learn"), "next_intent.learn", limit=long_limit, required=True)
    kind = _short_text(intent.get("kind_of_experience"), "next_intent.kind_of_experience", limit=long_limit)
    anchor_raw = _short_text(intent.get("anchor"), "next_intent.anchor", limit=long_limit)
    anchor = None
    if anchor_raw:
        for text in user_texts:
            anchor = locate_verbatim_span(anchor_raw, text)
            if anchor:
                break
    if _mentions_theory(f"{learn} {kind}"):
        raise AnalysisInvalid(texts.text(texts.ANALYSIS_THEORY_WORDS))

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
        evidence.append({"quote": quote, "points_to": _short_text(entry.get("points_to"), "points_to", limit=texts.limit("analyst_points_to"))})

    unresolved: list[dict[str, Any]] = []
    valid_labels = set(ELEMENTS) | set(SOCIONICS_TYPES)
    for entry in raw.get("unresolved") or ():
        if not isinstance(entry, Mapping):
            continue
        between = entry.get("between")
        why = _short_text(entry.get("why"), "why", limit=texts.limit("analyst_long"))
        if (not isinstance(between, Sequence) or isinstance(between, str) or len(between) != 2
                or any(item not in valid_labels for item in between) or not why):
            continue
        unresolved.append({"between": list(between), "why": why})

    main_thread = _short_text(raw.get("main_thread"), "main_thread", limit=texts.limit("analyst_main_thread")) or None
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
    """The user's own free-text messages from an analyst request."""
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
        """Offline analysis for tests and demos: no leaning, a fixed next-intent, and ``enough_to_type`` after four user turns."""
        users = request_user_texts(request)
        last = users[-1] if users else ""
        anchor = last if 0 < len(last) <= texts.limit("analyst_fixture_anchor") else None
        return normalize_analysis(
            {
                "leaning": [],
                "key_evidence": [],
                "unresolved": [],
                "next_intent": {
                    "learn": texts.text(texts.ANALYST_FIXTURE_LEARN),
                    "kind_of_experience": texts.text(texts.ANALYST_FIXTURE_KIND),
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
        """Seconds left before the analyst deadline, floored above zero so it is always a valid timeout."""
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
        """Run the model-backed analysis within ``ANALYST_TIMEOUT_SECONDS``.

        Uses the MCP knowledge tools when available, otherwise a plain tool loop. A timeout is raised as ``AnalysisInvalid`` so the caller treats it like any failed analysis and keeps the previous one.
        """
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
            {"role": "system", "content": system_prompt()},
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
                messages.append({"role": "user", "content": texts.text(texts.NUDGE, tool=SUBMIT_TOOL_NAME)})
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
                    "content": texts.text(texts.ANALYSIS_REPAIR, error=exc, tool=SUBMIT_TOOL_NAME),
                })
        raise AnalysisInvalid("analyst did not submit")

    async def _tool_turn(self, client: Any, call: Any, run: _Run) -> dict[str, Any]:
        from ..report.scribe.loop import _parse_arguments, _passages, _tool_payload

        name = call.function.name
        try:
            arguments = _parse_arguments(call.function.arguments)
        except ValueError:
            return {"role": "tool", "tool_call_id": call.id, "content": texts.text(texts.TOOL_BAD_JSON)}
        if client is None or name not in run.tool_names:
            return {"role": "tool", "tool_call_id": call.id, "content": texts.text(texts.TOOL_UNKNOWN, name=name)}
        if len(run.calls) >= MAX_TOOL_CALLS:
            return {"role": "tool", "tool_call_id": call.id,
                    "content": texts.text(texts.TOOL_BUDGET_SPENT, tool=SUBMIT_TOOL_NAME)}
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
            content = texts.text(texts.TOOL_FAILED, error=type(exc).__name__)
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
