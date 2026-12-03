"""The scribe's agent loop: MCP tool calls, then ``submit_report_sections``.

The model (Chat Completions, ``tool_choice: "auto"``) decides which theory
tools to call and how often, up to ``MAX_TOOL_CALLS``; afterwards only the
submit tool is offered. Every cited passage ID must have been returned by a
tool in this session. One nudge for a plain-text reply and one repair turn for
a failed validation are allowed. ``mcp`` is imported lazily so the rest of the
report package imports without it.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import sys
import threading
import time
from collections.abc import Collection, Mapping
from typing import Any

from ... import config, locale
from ...interview.diagnostics import measured
from ..panel.client import slot_completions
from ..panel.slots import ALL_SLOTS, SCRIBE_MAX_TOKENS, PanelSlot, budget_kwargs
from . import result as result_module
from .input import panel_refs
from .prompts import messages as loop_messages
from .prompts import refs_instruction, system_prompt
from .result import ScribeResult
from .schema import SUBMIT_TOOL_NAME, ScribeOutputInvalid, submit_schema, validate_sections

__all__ = ["LiveScribe", "MAX_TOOL_CALLS", "SCRIBE_SLOT_PREFERENCE", "SCRIBE_TIMEOUT_SECONDS", "ScribeLoop", "mcp_available"]

MAX_TOOL_CALLS = 6
# Tools on the shared MCP server that only the interview analyst uses.
ANALYST_ONLY_TOOLS = frozenset({"probe_intents"})
# Hard wall-clock deadline for the whole scribe (see ``_run_with_deadline``);
# each model call gets min(remaining budget, shared client timeout).
SCRIBE_TIMEOUT_SECONDS = 120
# Claude first: on the 2026-11-27 relay probe its auto tool calls work while
# forced tool calls are rejected. GPT stays second until the live smoke shows
# its auto tool calls work.
SCRIBE_SLOT_PREFERENCE = ("deepseek", "qwen", "claude", "gpt")
# Model turns: every MCP call may need its own turn, plus nudge, repair and submit.
_MAX_MODEL_TURNS = MAX_TOOL_CALLS + 5
# Internal channel read by ``config.language_fallback()`` in the MCP subprocess.
_LANGUAGE_ENV = "SOCIONICS_LANGUAGE"

# Chinese prompt under its old name; the loop uses ``prompts.system_prompt()``.
SYSTEM_PROMPT = (
    "你是一名索奇尼克（Socionics）报告撰写助手。评审结论已经确定，你不能更改结论。"
    "请用理论检索工具查证后，为报告写两部分：理论依据（每条是一个理论论断，并引用你检索到的段落编号）"
    "和讨论纪要（简短中文，概述评审过程；输入中没有评审讨论时留空字符串）。"
    "你自己决定查什么、查几次；所有引用的 passage_ids 必须来自本次工具返回的段落。"
    f"最多可调用理论工具 {MAX_TOOL_CALLS} 次，完成后必须调用函数 {SUBMIT_TOOL_NAME} 提交，不要用普通文本回答。"
    "如果输入中有 panel_theory_claims，可在 checked_claims 中对照检索到的段落，说明其是否与理论一致。"
)
NUDGE = f"请调用函数 {SUBMIT_TOOL_NAME} 提交。"
SUBMIT_DESCRIPTION = "Submit the report's theory basis and discussion summary. Cite only passage ids returned by the theory tools."


def mcp_available() -> bool:
    """True when the optional ``mcp`` package can be imported."""
    try:
        import mcp  # noqa: F401
    except ImportError:
        return False
    return True


def _server_params() -> Any:
    from mcp import StdioServerParameters
    from mcp.client.stdio import get_default_environment

    # The MCP SDK passes a subprocess only a short allow-list of variables, so
    # the language is handed over explicitly (the server reads it in
    # ``locale.language()``). The server is spawned per call, so it always gets
    # the language in force now.
    env = {**get_default_environment(), _LANGUAGE_ENV: locale.language()}
    return StdioServerParameters(
        command=sys.executable, args=["-m", "socionics_agent.knowledge.mcp_server"], env=env
    )


def convert_tools(mcp_tools: list[Any], valid_refs: Collection[str] = ()) -> list[dict[str, Any]]:
    """MCP tool descriptors -> Chat Completions function tools (plus the local submit tool)."""

    converted = [
        {
            "type": "function",
            "function": {"name": tool.name, "description": tool.description or "", "parameters": dict(tool.input_schema)},
        }
        for tool in mcp_tools
    ]
    converted.append(
        {
            "type": "function",
            "function": {"name": SUBMIT_TOOL_NAME, "description": SUBMIT_DESCRIPTION, "parameters": submit_schema(valid_refs)},
        }
    )
    return converted


def _tool_payload(result: Any) -> Any:
    data = getattr(result, "structured_content", None)
    if data is None:
        content = getattr(result, "content", None) or []
        text = getattr(content[0], "text", "") if content else ""
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return text
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    return data


def _passages(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict) and isinstance(payload.get("passages"), list):
        return [p for p in payload["passages"] if isinstance(p, dict) and isinstance(p.get("id"), str)]
    return []


class _Failure(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ScribeLoop:
    """One scribe run against the real MCP server with a given completions client."""

    def __init__(
        self, completions: Any, vendor: str, model: str, *, server_params: Any | None = None,
        extra_body: Mapping[str, Any] | None = None,
    ) -> None:
        self._extra_body = extra_body
        self._completions = completions
        self._vendor = vendor
        self._model = model
        self._server_params = server_params

    def run(self, scribe_input: Mapping[str, Any]) -> ScribeResult:
        """Never raises and never outlives ``SCRIBE_TIMEOUT_SECONDS``; failures come back as a ``failed`` result."""

        started = time.perf_counter()
        state = _State(time.monotonic() + SCRIBE_TIMEOUT_SECONDS)
        try:
            output = _run_with_deadline(
                lambda: asyncio.run(self._session(scribe_input, state)), SCRIBE_TIMEOUT_SECONDS
            )
        except TimeoutError:
            # The abandoned thread may still finish; it only touches ``state``,
            # which this (already returned) result no longer reads.
            return self._result(state, started, result_module.STATUS_FAILED, "timeout")
        except _Failure as exc:
            return self._result(state, started, result_module.STATUS_FAILED, exc.reason)
        except Exception as exc:
            return self._result(state, started, result_module.STATUS_FAILED, f"scribe_error:{type(exc).__name__}")
        return self._result(state, started, result_module.STATUS_OK, None, output)

    def _result(self, state: "_State", started: float, status: str, reason: str | None, output: Any = None) -> ScribeResult:
        return ScribeResult(
            status=status,
            reason=reason,
            vendor=self._vendor,
            model=self._model,
            tool_calls=tuple(list(state.calls)),
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            output=output,
            dropped_checked_claims=tuple(list(state.dropped)) if status == result_module.STATUS_OK else (),
            passage_titles=dict(state.titles),
        )

    async def _session(self, scribe_input: Mapping[str, Any], state: "_State") -> dict[str, Any]:
        from mcp import Client

        params = self._server_params if self._server_params is not None else _server_params()
        try:
            client_cm = Client(params)
            client = await asyncio.wait_for(client_cm.__aenter__(), state.remaining())
        except Exception as exc:
            raise _Failure(f"mcp_error:{type(exc).__name__}") from exc
        try:
            listed = await asyncio.wait_for(client.list_tools(), state.remaining())
            refs = panel_refs(scribe_input)
            tools = convert_tools([t for t in listed.tools if t.name not in ANALYST_ONLY_TOOLS], refs)
            state.tool_names = [t["function"]["name"] for t in tools if t["function"]["name"] != SUBMIT_TOOL_NAME]
            return await self._converse(client, tools, scribe_input, refs, state)
        finally:
            try:
                await asyncio.wait_for(client_cm.__aexit__(None, None, None), 5)
            except Exception:
                pass

    async def _converse(
        self, client: Any, tools: list[dict[str, Any]], scribe_input: Mapping[str, Any], refs: set[str], state: "_State"
    ) -> dict[str, Any]:
        submit_only = [t for t in tools if t["function"]["name"] == SUBMIT_TOOL_NAME]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt(MAX_TOOL_CALLS, SUBMIT_TOOL_NAME) + refs_instruction(refs)},
            {"role": "user", "content": json.dumps(scribe_input, ensure_ascii=False)},
        ]
        summary_required = bool(scribe_input.get("changes") or scribe_input.get("panel_theory_claims"))
        nudged = repaired = False
        for _ in range(_MAX_MODEL_TURNS):
            offered = tools if len(state.calls) < MAX_TOOL_CALLS else submit_only
            request = {
                "model": self._model, "messages": messages, "tools": offered, "tool_choice": "auto",
                **budget_kwargs(self._vendor, SCRIBE_MAX_TOKENS),
                # Explicit per-request bound. The call is synchronous on purpose: no
                # executor thread to outlive a timeout (the outer deadline covers a stuck call).
                "timeout": min(state.remaining(), config.timeout_seconds()),
            }
            if self._extra_body:
                request["extra_body"] = dict(self._extra_body)
            try:
                with measured("scribe_model"):
                    response = self._completions.create(**request)
            except Exception as exc:
                raise _Failure(f"provider_error:{type(exc).__name__}") from exc
            message = response.choices[0].message if getattr(response, "choices", None) else None
            calls = list(getattr(message, "tool_calls", None) or [])
            messages.append(_assistant_message(message, calls))
            if not calls:
                if nudged:
                    raise _Failure("no_submit")
                nudged = True
                messages.append({"role": "user", "content": loop_messages()["nudge"].format(submit=SUBMIT_TOOL_NAME)})
                continue

            submit_call = None
            for call in calls:
                name = call.function.name
                if name == SUBMIT_TOOL_NAME:
                    submit_call = submit_call or call
                    continue
                messages.append(await self._tool_turn(client, call, state))
            if submit_call is None:
                continue
            try:
                output, dropped = validate_sections(
                    _parse_arguments(submit_call.function.arguments),
                    seen_ids=state.titles.keys(),
                    valid_refs=refs,
                    summary_required=summary_required,
                    final=repaired,
                )
            except ScribeOutputInvalid as exc:
                if repaired:
                    raise _Failure(f"validation_failed:{exc}"[:200]) from exc
                repaired = True
                feedback = loop_messages()["repair"].format(error=exc, submit=SUBMIT_TOOL_NAME)
                messages.append({"role": "tool", "tool_call_id": submit_call.id, "content": feedback})
                continue
            state.dropped = dropped
            return output
        raise _Failure("no_submit")

    async def _tool_turn(self, client: Any, call: Any, state: "_State") -> dict[str, Any]:
        name = call.function.name
        try:
            arguments = _parse_arguments(call.function.arguments)
        except ScribeOutputInvalid as exc:
            return {"role": "tool", "tool_call_id": call.id, "content": loop_messages()["bad_args"].format(error=exc)}
        if len(state.calls) >= MAX_TOOL_CALLS:
            return {"role": "tool", "tool_call_id": call.id, "content": loop_messages()["calls_used_up"].format(submit=SUBMIT_TOOL_NAME)}
        if name not in state.tool_names:
            return {"role": "tool", "tool_call_id": call.id, "content": loop_messages()["unknown_tool"].format(name=name)}
        started = time.perf_counter()
        ids: list[str] = []
        is_error = False
        try:
            with measured(f"scribe_tool_{name}"):
                result = await asyncio.wait_for(client.call_tool(name, arguments), state.remaining())
            payload = _tool_payload(result)
            is_error = bool(getattr(result, "is_error", False))
            if not is_error:
                for passage in _passages(payload):
                    ids.append(passage["id"])
                    state.titles[passage["id"]] = str(passage.get("title", passage["id"]))
            content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        except Exception as exc:
            is_error = True
            content = loop_messages()["tool_failed"].format(error=type(exc).__name__)
        state.calls.append(
            {
                "name": name,
                "arguments": arguments,
                "passage_ids": ids,
                "elapsed_ms": int((time.perf_counter() - started) * 1000),
                "is_error": is_error,
            }
        )
        return {"role": "tool", "tool_call_id": call.id, "content": content}


class _State:
    def __init__(self, deadline: float) -> None:
        self.deadline = deadline
        self.calls: list[dict[str, Any]] = []
        self.dropped: list[dict[str, Any]] = []
        self.titles: dict[str, str] = {}  # passage id -> title, for ids returned so far
        self.tool_names: list[str] = []

    def remaining(self) -> float:
        """Seconds left before the loop deadline, floored above zero."""
        # Floor keeps a request timeout positive; the outer deadline still wins.
        return max(0.001, self.deadline - time.monotonic())


def _run_with_deadline(fn: Any, timeout: float) -> Any:
    """Run ``fn`` in a daemon thread and give up after ``timeout`` seconds.

    A blocking call anywhere inside (provider, subprocess pipe, event-loop
    teardown) cannot hold the report worker past the deadline. The context is
    copied so trace attribution still works in the thread. Raises
    ``TimeoutError``; the abandoned thread is left to finish on its own.
    """

    box: dict[str, Any] = {}
    context = contextvars.copy_context()

    def target() -> None:
        try:
            box["value"] = context.run(fn)
        except BaseException as exc:  # handed to the caller below
            box["error"] = exc

    thread = threading.Thread(target=target, name="soc-scribe", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError("scribe deadline exceeded")
    if "error" in box:
        raise box["error"]
    return box["value"]


def _parse_arguments(raw: Any) -> Any:
    if isinstance(raw, Mapping):
        return dict(raw)
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError) as exc:
        raise ScribeOutputInvalid(loop_messages()["json_error"]) from exc


def _assistant_message(message: Any, calls: list[Any]) -> dict[str, Any]:
    entry: dict[str, Any] = {"role": "assistant", "content": getattr(message, "content", None)}
    if calls:
        entry["tool_calls"] = [
            {"id": c.id, "type": "function", "function": {"name": c.function.name, "arguments": c.function.arguments}}
            for c in calls
        ]
    return entry


class LiveScribe:
    """The production scribe: first available slot in ``SCRIBE_SLOT_PREFERENCE``."""

    def __init__(self, *, completions: Any | None = None, slot: PanelSlot | None = None) -> None:
        self._completions = completions
        self._slot = slot

    def _pick_slot(self) -> PanelSlot | None:
        if self._slot is not None:
            return self._slot
        by_vendor = {slot.vendor: slot for slot in ALL_SLOTS}
        for vendor in SCRIBE_SLOT_PREFERENCE:
            if by_vendor[vendor].api_key():
                return by_vendor[vendor]
        return None

    def run(self, scribe_input: Mapping[str, Any]) -> ScribeResult:
        """Run the scribe with a live model, or return a ``skipped`` result when MCP or a model slot is unavailable, so the report still renders without it."""
        if not mcp_available():
            return ScribeResult(status=result_module.STATUS_SKIPPED, reason="scribe_unavailable:mcp_missing")
        slot = self._pick_slot()
        if slot is None:
            return ScribeResult(status=result_module.STATUS_SKIPPED, reason="scribe_unavailable:no_slot")
        completions = self._completions if self._completions is not None else slot_completions(slot)
        return ScribeLoop(completions, slot.vendor, slot.model, extra_body=slot.extra_body).run(scribe_input)
