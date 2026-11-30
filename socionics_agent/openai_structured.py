"""OpenAI client factory with an opt-in forced-tool mode for structured output.

Some OpenAI-compatible relays drop the Responses ``text.format`` json_schema
parameter and answer in prose. They still honour a forced strict function
tool, so in ``tool`` mode every json_schema request is rewritten into one and
the tool-call arguments are surfaced as ``output_text``.

Other relays reject structured Responses requests outright but accept Chat
Completions ``response_format``; ``chat`` mode translates json_schema calls to
``chat.completions.create`` and returns the raw chat completion.
"""

from __future__ import annotations

from typing import Any

from . import config


def build_openai_client(**kwargs: Any) -> Any:
    """Return ``OpenAI(**kwargs)``, wrapped when the structured-output mode is ``tool`` or ``chat``."""

    mode = config.structured_output_mode()
    from openai import OpenAI

    client = OpenAI(**kwargs)
    base_url = kwargs.get("base_url")
    if isinstance(base_url, str) and base_url.rstrip("/") == config.SILICONFLOW_BASE_URL:
        # SiliconFlow has no Responses API: always translate to Chat Completions.
        return ChatModeClient(client, siliconflow=True)
    if mode == "tool":
        return ToolModeClient(client)
    if mode == "chat":
        return ChatModeClient(client)
    return client


def _field(item: Any, name: str) -> Any:
    if isinstance(item, dict):
        return item.get(name)
    return getattr(item, name, None)


def _to_forced_tool(kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """Translate json_schema ``text.format`` into a forced function tool, or ``None`` to pass through."""

    text = kwargs.get("text")
    if kwargs.get("tools") or kwargs.get("stream") or not isinstance(text, dict):
        return None
    fmt = text.get("format")
    if not isinstance(fmt, dict) or fmt.get("type") != "json_schema":
        return None
    name = fmt["name"]
    translated = dict(kwargs)
    remaining = {key: value for key, value in text.items() if key != "format"}
    if remaining:
        translated["text"] = remaining
    else:
        del translated["text"]
    translated["tools"] = [
        {
            "type": "function",
            "name": name,
            "description": f"Return the {name} result as structured arguments.",
            "strict": fmt.get("strict", True),
            "parameters": fmt["schema"],
        }
    ]
    translated["tool_choice"] = {"type": "function", "name": name}
    return translated


class _ToolResponse:
    """Response proxy whose ``output_text`` is the forced tool call's arguments."""

    def __init__(self, response: Any, tool_name: str) -> None:
        self._response = response
        self._tool_name = tool_name

    @property
    def output_text(self) -> Any:
        for item in getattr(self._response, "output", None) or []:
            if _field(item, "type") == "function_call" and _field(item, "name") == self._tool_name:
                return _field(item, "arguments")
        return getattr(self._response, "output_text", None)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._response, name)


class _ToolModeResponses:
    def __init__(self, responses: Any) -> None:
        self._responses = responses

    def create(self, **kwargs: Any) -> Any:
        translated = _to_forced_tool(kwargs)
        if translated is None:
            return self._responses.create(**kwargs)
        response = self._responses.create(**translated)
        return _ToolResponse(response, translated["tool_choice"]["name"])

    def __getattr__(self, name: str) -> Any:
        return getattr(self._responses, name)


class ToolModeClient:
    def __init__(self, client: Any) -> None:
        self._client = client
        self.responses = _ToolModeResponses(client.responses)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def _is_json_schema_call(kwargs: dict[str, Any]) -> dict[str, Any] | None:
    """Return the json_schema ``text.format`` mapping when the call should be translated."""

    text = kwargs.get("text")
    if kwargs.get("tools") or kwargs.get("stream") or not isinstance(text, dict):
        return None
    fmt = text.get("format")
    if isinstance(fmt, dict) and fmt.get("type") == "json_schema":
        return fmt
    return None


def _chat_content(content: Any) -> Any:
    if not isinstance(content, list):
        return content
    parts = []
    for part in content:
        if isinstance(part, str):
            parts.append(part)
        elif _field(part, "type") in ("input_text", "text") and isinstance(_field(part, "text"), str):
            parts.append(_field(part, "text"))
    return "\n".join(parts)


def _to_chat_completion(kwargs: dict[str, Any], *, siliconflow: bool = False) -> dict[str, Any] | None:
    """Translate a json_schema Responses call into Chat Completions kwargs, or ``None`` to pass through."""

    fmt = _is_json_schema_call(kwargs)
    if fmt is None:
        return None
    translated = {key: value for key, value in kwargs.items() if key not in _CHAT_DROPPED_KWARGS}
    raw_input = translated.pop("input", None)
    if isinstance(raw_input, str):
        translated["messages"] = [{"role": "user", "content": raw_input}]
    else:
        translated["messages"] = [
            {"role": _field(message, "role"), "content": _chat_content(_field(message, "content"))}
            for message in raw_input or []
        ]
    translated["response_format"] = {
        "type": "json_schema",
        "json_schema": {"name": fmt["name"], "strict": fmt.get("strict", True), "schema": fmt["schema"]},
    }
    reasoning = translated.pop("reasoning", None)
    if isinstance(reasoning, dict) and reasoning.get("effort") is not None:
        translated["reasoning_effort"] = reasoning["effort"]
    if "max_output_tokens" in translated:
        translated["max_completion_tokens"] = translated.pop("max_output_tokens")
    if siliconflow:
        # 2026-11-30 probe: thinking makes Qwen take 19-29 s per route call and DeepSeek
        # return unparseable JSON, and reasoning_effort does not switch it off.
        translated.pop("reasoning_effort", None)
        translated["extra_body"] = {**(translated.get("extra_body") or {}), **config.NO_THINKING}
        if "max_completion_tokens" in translated:
            translated["max_tokens"] = translated.pop("max_completion_tokens")
    return translated


# ``text`` is replaced by response_format; ``store`` has no Chat Completions equivalent here.
_CHAT_DROPPED_KWARGS = frozenset({"text", "store"})


class _ChatModeResponses:
    def __init__(self, client: Any, siliconflow: bool = False) -> None:
        self._client = client
        self._siliconflow = siliconflow

    def create(self, **kwargs: Any) -> Any:
        translated = _to_chat_completion(kwargs, siliconflow=self._siliconflow)
        if translated is None:
            return self._client.responses.create(**kwargs)
        return self._client.chat.completions.create(**translated)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client.responses, name)


class ChatModeClient:
    def __init__(self, client: Any, siliconflow: bool = False) -> None:
        self._client = client
        self.responses = _ChatModeResponses(client, siliconflow)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)
