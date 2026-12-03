"""Chat Completions client for one panelist.

The panel owns its transport (it does not use ``build_openai_client``): each
vendor needs a different structured mode, and all output is validated in code
whatever the provider guarantees. One repair attempt is allowed; after that the
panelist abstains.
"""

from __future__ import annotations

import json
import contextvars
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

import jsonschema

from ... import config, locale
from .schemas import strip_cjk
from .slots import MODE_AUTO_TOOL, MODE_FORCED_TOOL, MODE_JSON_SCHEMA, PANEL_MAX_TOKENS, PanelSlot

TOOL_DESCRIPTION = "Submit the structured answer."
# Chinese texts under their old names; the live ones are picked by language.
AUTO_TOOL_INSTRUCTION = "必须调用函数 {name} 提交答案，不要用普通文本回答。"
_AUTO_TOOL_INSTRUCTIONS = {
    "zh": AUTO_TOOL_INSTRUCTION,
    "en": "You must call the function {name} to submit the answer; do not answer in plain text.",
}
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)

TRUNCATED_REPAIR_PROMPT = (
    "上一次输出因过长被截断。请重新提交一个更短的完整答案：最多 3 条理由，每条理由只给 1 段简短引文，claim_zh 不超过 40 字，notes_zh 留空。"
)
_TRUNCATED_REPAIR_PROMPTS = {
    "zh": TRUNCATED_REPAIR_PROMPT,
    "en": (
        "Your previous output was cut off for being too long. Submit a shorter, complete answer: at most 3 reasons, "
        "only 1 short quote per reason, claim_zh at most 120 characters, and leave notes_zh empty."
    ),
}
# Messages of ``_OutputInvalid`` (they reach the repair prompt and panel.json).
_INVALID_MESSAGES = {
    "zh": {
        "truncated": "输出被长度上限截断",
        "invalid_json": "输出不是合法 JSON",
        "empty": "输出为空",
        "not_object": "输出必须是 JSON 对象",
        "repair_feedback": "上一次输出未通过校验：{error}。请只修正这个问题并重新提交完整答案。",
    },
    "en": {
        "truncated": "the output was cut off by the length limit",
        "invalid_json": "the output is not valid JSON",
        "empty": "the output is empty",
        "not_object": "the output must be a JSON object",
        "repair_feedback": (
            "Your previous output failed validation: {error}. Fix only that problem and resubmit the complete answer."
        ),
    },
}


def _invalid(key: str) -> str:
    return locale.pick(_INVALID_MESSAGES)[key]

SemanticValidator = Callable[[Mapping[str, Any]], None]
# Applied to parsed output before the semantic validator; returns (output, tags).
Normalizer = Callable[[Mapping[str, Any]], "tuple[dict[str, Any], list[str]]"]

# Transient provider errors are retried before the panelist abstains (task 11-30).
# 429 / timeouts / connection errors / 5xx only; other 4xx (451 = content
# refusal) never retry. Waits are seconds; Retry-After overrides them.
TRANSIENT_RETRY_BACKOFF = (2.0, 6.0)
MAX_RETRY_AFTER_SECONDS = 30.0
# Hard wall-clock budget for one ``PanelistClient.call`` (retries and the repair
# call included). Each round waits for every seat, so one hung seat (a 375 s
# first call on 2026-11-30) used to stall the whole report. A seat that misses
# the budget abstains and may rejoin the next round.
PANEL_CALL_DEADLINE_SECONDS = 60
# A further attempt (retry or repair) is only started when at least this much
# budget remains after any backoff wait.
MIN_ATTEMPT_SECONDS = 5.0


class PanelistAbstained(Exception):
    """Raised when a panelist gives no valid answer (after the allowed retry and repair); the panel then continues without it."""

    def __init__(self, error_code: str, detail: str = "", retries: int = 0) -> None:
        super().__init__(error_code)
        self.error_code = error_code
        self.detail = detail
        self.retries = retries


class _OutputInvalid(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class PanelistResult:
    """A validated panelist answer plus call metadata (latency, token usage, whether it needed repair)."""

    output: dict[str, Any]
    elapsed_ms: int
    usage: dict[str, int] = field(default_factory=dict)
    repaired: bool = False
    retries: int = 0
    normalized: tuple[str, ...] = ()


def slot_completions(slot: PanelSlot, *, timeout: float | None = None, max_retries: int | None = None) -> Any:
    """``chat.completions`` of an OpenAI client built for ``slot``.

    Shared with the report scribe and the guardrail judge, which keep the
    configured defaults; the panel passes a tighter ``timeout`` and 0 retries.
    """

    from openai import OpenAI

    kwargs: dict[str, Any] = {
        "api_key": slot.api_key(),
        "timeout": config.timeout_seconds() if timeout is None else timeout,
        "max_retries": config.max_retries() if max_retries is None else max_retries,
    }
    base_url = slot.base_url()
    if base_url is not None:
        kwargs["base_url"] = base_url
    return OpenAI(**kwargs).chat.completions


class PanelistClient:
    """Chat Completions client for one panel slot.

    One repair attempt and a bounded transient-error retry loop sit inside a single per-call deadline; after that the panelist abstains.
    """

    def __init__(
        self,
        slot: PanelSlot,
        *,
        completions: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
        deadline_seconds: float = PANEL_CALL_DEADLINE_SECONDS,
    ) -> None:
        self.slot = slot
        self._completions = completions
        self._sleep = sleep
        self._deadline_seconds = deadline_seconds

    def _get_completions(self) -> Any:
        if self._completions is None:
            # Our own transient loop is the only retry (the SDK's would run
            # inside the budget unseen); the timeout is capped by the budget.
            self._completions = slot_completions(
                self.slot,
                timeout=min(config.timeout_seconds(), self._deadline_seconds),
                max_retries=0,
            )
        return self._completions

    def build_request(
        self,
        messages: list[dict[str, Any]],
        schema: Mapping[str, Any],
        name: str,
        *,
        max_tokens: int = PANEL_MAX_TOKENS,
    ) -> dict[str, Any]:
        """Build the request kwargs for this slot's structured-output mode: JSON schema, forced tool, or auto tool with an added instruction."""
        slot = self.slot
        request: dict[str, Any] = {"model": slot.model, "messages": messages, **slot.budget_kwargs(max_tokens)}
        effort = slot.reasoning_effort()
        if effort:
            request["reasoning_effort"] = effort
        if slot.extra_body:
            request["extra_body"] = dict(slot.extra_body)
        if slot.mode == MODE_JSON_SCHEMA:
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": name, "strict": True, "schema": dict(schema)},
            }
            return request
        request["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": TOOL_DESCRIPTION,
                    "strict": True,
                    "parameters": dict(schema),
                },
            }
        ]
        if slot.mode == MODE_FORCED_TOOL:
            request["tool_choice"] = {"type": "function", "function": {"name": name}}
        elif slot.mode == MODE_AUTO_TOOL:
            request["tool_choice"] = "auto"
            request["messages"] = [
                *messages[:-1],
                {**messages[-1], "content": f"{messages[-1]['content']}\n\n{locale.pick(_AUTO_TOOL_INSTRUCTIONS).format(name=name)}"},
            ]
        else:
            raise ValueError(f"unknown panel mode: {slot.mode}")
        return request

    def call(
        self,
        system: str,
        user: str,
        schema: Mapping[str, Any],
        name: str,
        *,
        semantic_validator: SemanticValidator | None = None,
        normalizer: Normalizer | None = None,
    ) -> PanelistResult:
        """One validated answer within ``deadline_seconds`` of wall-clock time.

        Runs in a daemon thread (same pattern as the scribe) so a stuck socket
        cannot outlive the budget; on expiry the seat abstains with
        ``deadline`` and the abandoned thread's result is discarded.
        """

        box: dict[str, Any] = {}
        context = contextvars.copy_context()
        run_bound = locale.bound(self._call)
        deadline_at = time.monotonic() + self._deadline_seconds

        def target() -> None:
            try:
                box["value"] = context.run(
                    run_bound, system, user, schema, name, semantic_validator, normalizer, deadline_at
                )
            except BaseException as exc:  # handed to the caller below
                box["error"] = exc

        thread = threading.Thread(target=target, name="soc-panelist", daemon=True)
        thread.start()
        thread.join(self._deadline_seconds)
        if thread.is_alive():
            raise PanelistAbstained("deadline", f"no answer within {self._deadline_seconds:g}s")
        if "error" in box:
            raise box["error"]
        return box["value"]

    def _call(
        self,
        system: str,
        user: str,
        schema: Mapping[str, Any],
        name: str,
        semantic_validator: SemanticValidator | None,
        normalizer: Normalizer | None,
        deadline_at: float,
    ) -> PanelistResult:
        started = time.perf_counter()
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        usage: dict[str, int] = {}
        repaired = False
        retries = 0
        for attempt in range(2):
            transient_failures = 0
            while True:
                try:
                    response = self._get_completions().create(**self.build_request(messages, schema, name))
                    break
                except Exception as exc:
                    if not _is_transient(exc) or transient_failures >= len(TRANSIENT_RETRY_BACKOFF):
                        raise PanelistAbstained(
                            "provider_error", _provider_error_detail(exc, self.slot), retries
                        ) from exc
                    delay = _retry_delay(exc, TRANSIENT_RETRY_BACKOFF[transient_failures])
                    if deadline_at - time.monotonic() - delay < MIN_ATTEMPT_SECONDS:
                        raise PanelistAbstained(
                            "deadline", _provider_error_detail(exc, self.slot), retries
                        ) from exc
                    self._sleep(delay)
                    transient_failures += 1
                    retries += 1
            _add_usage(usage, response)
            raw = _raw_output(response)
            try:
                if _finish_reason(response) == "length":
                    raise _OutputInvalid("truncated", _invalid("truncated"))
                output, normalized = _parse_and_validate(raw, schema, semantic_validator, normalizer, final=attempt == 1)
            except _OutputInvalid as exc:
                if attempt == 1:
                    detail = str(exc)
                    if exc.code == "invalid_json":
                        detail += _shape_note(raw, _finish_reason(response))
                    raise PanelistAbstained(exc.code, detail, retries) from exc
                if deadline_at - time.monotonic() < MIN_ATTEMPT_SECONDS:
                    raise PanelistAbstained(exc.code, f"{exc} (repair skipped: budget spent)", retries) from exc
                repaired = True
                if exc.code == "truncated":
                    # The cut-off partial answer is not echoed back; ask for a shorter one.
                    messages = [*messages, {"role": "user", "content": locale.pick(_TRUNCATED_REPAIR_PROMPTS)}]
                else:
                    messages = [
                        *messages,
                        {"role": "assistant", "content": raw or ""},
                        {
                            "role": "user",
                            "content": _invalid("repair_feedback").format(error=exc),
                        },
                    ]
                continue
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            return PanelistResult(
                output=output,
                elapsed_ms=elapsed_ms,
                usage=usage,
                repaired=repaired,
                retries=retries,
                normalized=tuple(normalized),
            )
        raise PanelistAbstained("invalid_output")  # pragma: no cover


def _shape_note(raw: str | None, finish_reason: str | None) -> str:
    """Structure of an unparseable output (no text), for panel.json diagnostics."""

    text = (raw or "").strip()
    mark = lambda ch: ch if ch in '{}[]"' else "x"  # noqa: E731 - never echo model text
    return (
        f" [finish={finish_reason} len={len(text)} head={mark(text[:1])} tail={mark(text[-1:])} "
        f"open_braces={text.count('{') - text.count('}')}]"
    )


def _is_transient(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status == 429 or status >= 500
    return type(exc).__name__ in ("APITimeoutError", "APIConnectionError") or isinstance(
        exc, (TimeoutError, ConnectionError)
    )


def _retry_delay(exc: Exception, default: float) -> float:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    value = headers.get("retry-after") if headers is not None else None
    try:
        return min(max(float(value), 0.0), MAX_RETRY_AFTER_SECONDS) if value is not None else default
    except (TypeError, ValueError):
        return default


def _finish_reason(response: Any) -> str | None:
    choices = getattr(response, "choices", None)
    return getattr(choices[0], "finish_reason", None) if choices else None


def _provider_error_detail(exc: Exception, slot: PanelSlot) -> str:
    """``Class status: message`` (<= 200 chars), with the slot's key scrubbed."""

    status = getattr(exc, "status_code", None)
    text = f"{type(exc).__name__}{f' {status}' if status is not None else ''}: {exc}"
    key = slot.api_key()
    if key:
        text = text.replace(key, "***")
    return text[:200]


def _message(response: Any) -> Any:
    choices = getattr(response, "choices", None)
    if not choices:
        return None
    return getattr(choices[0], "message", None)


def _raw_output(response: Any) -> str | None:
    """Tool arguments when a tool was called, otherwise message content."""

    message = _message(response)
    if message is None:
        return None
    tool_calls = getattr(message, "tool_calls", None)
    if tool_calls:
        arguments = getattr(getattr(tool_calls[0], "function", None), "arguments", None)
        if arguments:
            return arguments
    content = getattr(message, "content", None)
    return content if isinstance(content, str) else None


def _load_json(text: str) -> tuple[Any, list[str]]:
    """Parse ``text``; returns ``(data, tags)``. Tolerates a code fence, and
    junk after the first complete JSON object (tagged ``json_trailing_text``)."""

    try:
        return json.loads(text), []
    except json.JSONDecodeError:
        pass
    match = _FENCE_RE.search(text)
    candidate = match.group(1).strip() if match else text
    try:
        return json.loads(candidate), []
    except json.JSONDecodeError:
        pass
    try:
        data, _end = json.JSONDecoder().raw_decode(candidate)
    except json.JSONDecodeError:
        raise _OutputInvalid("invalid_json", _invalid("invalid_json")) from None
    return data, ["json_trailing_text"]


def _parse_and_validate(
    raw: str | None,
    schema: Mapping[str, Any],
    semantic_validator: SemanticValidator | None,
    normalizer: Normalizer | None = None,
    *,
    final: bool = False,
) -> tuple[dict[str, Any], list[str]]:
    if raw is None or not raw.strip():
        raise _OutputInvalid("empty_output", _invalid("empty"))
    data, tags = _load_json(raw.strip())
    if not isinstance(data, dict):
        raise _OutputInvalid("schema_invalid", _invalid("not_object"))
    try:
        jsonschema.validate(data, schema)
    except jsonschema.ValidationError as exc:
        path = "/".join(str(p) for p in exc.absolute_path) or "<root>"
        raise _OutputInvalid("schema_invalid", f"{path}: {exc.message}") from exc
    if normalizer is not None:
        data, normalize_tags = normalizer(data)
        tags = [*tags, *normalize_tags]
    if final:
        # After the one repair, Chinese free text (English locale) is dropped, not fatal.
        data, strip_tags = strip_cjk(data)
        tags = [*tags, *strip_tags]
    if semantic_validator is not None:
        try:
            semantic_validator(data)
        except ValueError as exc:
            raise _OutputInvalid("semantic_invalid", str(exc)) from exc
    return data, tags


def _add_usage(total: dict[str, int], response: Any) -> None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    for key in ("prompt_tokens", "completion_tokens"):
        value = getattr(usage, key, None)
        if isinstance(value, int):
            total[key] = total.get(key, 0) + value
