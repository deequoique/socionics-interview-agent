"""OpenAI Responses API adapter for the A1 tool-calling loop.

This adapter is intentionally separate from :mod:`openai_adapter`, whose
whole-response Structured Outputs integration is retained as a legacy path.
It translates provider-neutral tool definitions and model events at the
boundary; the loop and executor remain provider independent.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Callable, Mapping, Sequence

from . import config
from .adapters import AdapterError
from .loop import ToolAgentResponse, ToolCall, ToolLoopRequest
from .openai_adapter import (
    DEFAULT_OPENAI_MODEL,
    DEFAULT_REASONING_EFFORT,
    _load_local_env,
)
from .policy import BaseFullReplayPolicy


def _get(value: Any, key: str, default: Any = None) -> Any:
    """Read a field from either an SDK object or a plain mock dictionary."""

    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _json_value(value: Any, *, field_name: str) -> Any:
    """Convert SDK-compatible values to JSON-compatible Python values."""

    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_value(child, field_name=field_name) for key, child in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json_value(child, field_name=field_name) for child in value]
    # Pydantic-style SDK objects occasionally expose model_dump; use it only
    # for response inspection and never include arbitrary provider metadata.
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump()
        if isinstance(dumped, Mapping):
            return _json_value(dumped, field_name=field_name)
    raise ValueError(f"{field_name} is not JSON-compatible")


def _safe_json(value: Any, *, field_name: str) -> str:
    try:
        return json.dumps(
            _json_value(value, field_name=field_name),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} is not JSON-compatible") from exc


def _usage_summary(value: Any) -> dict[str, int]:
    """Extract only numeric usage counters from an SDK or mapping object.

    The OpenAI SDK exposes ``ResponseUsage`` as a typed object in some
    versions and as a mapping in lightweight test doubles.  Reading through
    ``_get`` supports both shapes while keeping arbitrary provider metadata
    out of the durable telemetry record.
    """

    result: dict[str, int] = {}
    for key in ("input_tokens", "output_tokens", "total_tokens"):
        raw = _get(value, key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            result[key] = int(raw)
    return result


def _request_context(request: ToolLoopRequest) -> dict[str, Any]:
    """Build the only user context sent to the model.

    The state summary is produced by the workflow and has no reference label
    or raw answer text.  Tool results are sent separately below as official
    ``function_call_output`` input items; this keeps the answer visibility
    boundary explicit.
    """

    return {
        "run_id": request.run_id,
        "respondent_id": request.respondent_id,
        "protocol_version": request.protocol_version,
        "state_summary": _json_value(request.state_summary, field_name="state_summary"),
    }


def responses_input(request: ToolLoopRequest) -> list[dict[str, Any]]:
    """Translate a provider-neutral loop request into Responses input items.

    ``function_call_output`` is the official Responses shape for returning a
    tool result.  We do not use ``previous_response_id``: every call carries a
    fresh safe state summary, and only the immediately preceding tool results
    are appended as output items.
    """

    context_text = _safe_json(_request_context(request), field_name="request context")
    items: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [{"type": "input_text", "text": context_text}],
        }
    ]
    for index, raw_result in enumerate(request.tool_results):
        if not isinstance(raw_result, Mapping):
            raise ValueError(f"tool_results[{index}] must be an object")
        call_id = raw_result.get("call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError(f"tool_results[{index}] is missing call_id")
        function_call = raw_result.get("_function_call")
        if not isinstance(function_call, Mapping):
            raise ValueError(f"tool_results[{index}] is missing function_call metadata")
        if function_call.get("call_id") != call_id:
            raise ValueError(f"tool_results[{index}] function_call call_id mismatch")
        items.append(
            {
                "type": "function_call",
                "name": function_call.get("name"),
                "call_id": call_id,
                "arguments": _safe_json(
                    function_call.get("arguments", {}),
                    field_name="function call arguments",
                ),
            }
        )
        # Preserve the complete result, including answer text, only when it
        # came from the just-completed executor transaction.  ToolLoop passes
        # no checkpoint/state answer text through this field.
        output = _safe_json(raw_result, field_name="tool result")
        items.append(
            {
                "type": "function_call_output",
                "call_id": call_id,
                "output": output,
            }
        )
    return items


def _function_call_items(response: Any) -> list[Any]:
    output = _get(response, "output")
    if output is None and isinstance(response, Mapping):
        output = response.get("output")
    if output is None:
        return []
    if isinstance(output, (str, bytes)) or not isinstance(output, Sequence):
        raise ValueError("OpenAI response output is not a list")
    return [item for item in output if _get(item, "type") == "function_call"]


def parse_responses_tool_calls(response: Any) -> ToolAgentResponse:
    """Parse Responses output items into provider-neutral ``ToolCall`` values."""

    items = _function_call_items(response)
    # The request sets ``parallel_tool_calls=false`` as a preference. Some
    # OpenAI-compatible gateways nevertheless return multiple calls. Preserve
    # their order here; ToolLoop applies the workflow boundary policy and will
    # stop after the first successful ``ask_questions`` call.
    calls: list[ToolCall] = []
    for item in items:
        name = _get(item, "name")
        call_id = _get(item, "call_id")
        arguments = _get(item, "arguments")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("function_call is missing name")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError("function_call is missing call_id")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError as exc:
                raise ValueError("function_call arguments are not valid JSON") from exc
        if not isinstance(arguments, Mapping):
            raise ValueError("function_call arguments must be an object")
        calls.append(ToolCall(call_id=call_id, name=name, arguments=dict(arguments)))

    if calls:
        return ToolAgentResponse(tool_calls=tuple(calls))

    # A text-only response is useful for diagnostics but cannot advance the
    # A1 workflow; ToolLoop will turn it into a safe no-tool failure.
    output_text = _get(response, "output_text")
    if isinstance(output_text, str) and output_text.strip():
        return ToolAgentResponse(message=output_text.strip())
    return ToolAgentResponse()


@dataclass
class OpenAIResponsesToolCallingAdapter:
    """Call an OpenAI Responses endpoint and return normalized tool calls."""

    client: Any
    model: str = DEFAULT_OPENAI_MODEL
    reasoning_effort: str | None = DEFAULT_REASONING_EFFORT
    max_output_tokens: int = 4096
    # Safe metadata copied from the latest response; request/response bodies
    # are deliberately not retained.
    last_usage: Mapping[str, int] | None = None
    last_request_id: str | None = None
    progress_callback: Callable[[str, Mapping[str, Any]], None] | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("OpenAI model must not be empty")
        if not isinstance(self.max_output_tokens, int) or self.max_output_tokens < 256:
            raise ValueError("max_output_tokens must be at least 256")

    @property
    def model_version(self) -> str:
        return self.model

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
    ) -> "OpenAIResponsesToolCallingAdapter":
        _load_local_env()
        api_key = config.api_key()
        if not api_key:
            raise AdapterError("OPENAI_API_KEY is not set")
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError("OpenAI SDK is not installed; install the 'openai' project extra") from exc

        resolved_model = config.model(model)
        resolved_effort = config.legacy_reasoning_effort(reasoning_effort)
        token_value = (
            max_output_tokens if max_output_tokens is not None else config.max_output_tokens()
        )
        timeout_seconds = config.timeout_seconds()
        options: dict[str, Any] = {
            "api_key": api_key,
            "timeout": timeout_seconds,
            # ToolLoop owns the only retry layer so HTTP attempts are
            # observable and cannot be silently multiplied by the SDK.
            "max_retries": 0,
        }
        base_url = config.base_url()
        if base_url is not None:
            options["base_url"] = base_url
        return cls(
            client=OpenAI(**options),
            model=resolved_model,
            reasoning_effort=resolved_effort,
            max_output_tokens=token_value,
        )

    def respond(self, request: ToolLoopRequest) -> ToolAgentResponse:
        # Do not let a previous successful response's metadata leak into a
        # later failed or malformed request.
        self.last_usage = None
        self.last_request_id = None
        try:
            if not request.tools:
                raise AdapterError(
                    "tool loop request is missing policy-owned definitions",
                    code="invalid_tool_request",
                )
            call: dict[str, Any] = {
                "model": self.model,
                "instructions": request.protocol_text,
                "input": responses_input(request),
                "tools": [dict(tool) for tool in request.tools],
                # A1 is a tool-driven state machine.  Allowing a plain text
                # response leaves the durable run stuck without a legal
                # transition, so require one policy-owned tool action.
                "tool_choice": "required",
                "parallel_tool_calls": False,
                "max_output_tokens": self.max_output_tokens,
                "store": False,
            }
            if self.reasoning_effort:
                call["reasoning"] = {"effort": self.reasoning_effort}
            if self.progress_callback is None:
                response = self.client.responses.create(**call)
            else:
                call["stream"] = True
                stream = self.client.responses.create(**call)
                response = None
                for event in stream:
                    event_type = _get(event, "type")
                    if isinstance(event_type, str):
                        details: dict[str, Any] = {}
                        if event_type in {
                            "response.output_item.added",
                            "response.output_item.done",
                        }:
                            item = _get(event, "item")
                            item_type = _get(item, "type")
                            tool_name = _get(item, "name")
                            if isinstance(item_type, str) and item_type:
                                details["item_type"] = item_type
                            if isinstance(tool_name, str) and tool_name:
                                details["tool_name"] = tool_name
                        elif event_type == "response.function_call_arguments.delta":
                            delta = _get(event, "delta")
                            if isinstance(delta, str):
                                details["delta"] = delta
                        self.progress_callback(event_type, details)
                    if event_type == "response.completed":
                        response = _get(event, "response")
                    elif event_type in {"response.failed", "error"}:
                        raise AdapterError(
                            "OpenAI streaming response failed",
                            code="provider_stream_error",
                        )
                if response is None:
                    raise AdapterError(
                        "OpenAI stream ended without a completed response",
                        code="provider_stream_incomplete",
                    )
            usage = _get(response, "usage")
            self.last_usage = _usage_summary(usage) if usage is not None else None
            request_id = _get(response, "id")
            self.last_request_id = request_id if isinstance(request_id, str) else None
            return parse_responses_tool_calls(response)
        except AdapterError:
            raise
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise AdapterError(
                f"invalid OpenAI tool response: {type(exc).__name__}",
                code="invalid_provider_response",
            ) from exc
        except Exception as exc:  # provider details may contain request metadata
            status_code = _get(exc, "status_code")
            if isinstance(status_code, int) and 100 <= status_code <= 599:
                raise AdapterError(
                    f"OpenAI request failed: HTTP {status_code}",
                    code=f"provider_http_{status_code}",
                    status_code=status_code,
                ) from exc
            raise AdapterError(
                f"OpenAI request failed: {type(exc).__name__}",
                code="provider_request_error",
            ) from exc

    # ``step`` is a migration-friendly alias for generic adapter discovery;
    # it still uses the tools contract and never calls the legacy structured
    # output implementation.
    step = respond


# Friendly names for callers that use the shorter provider label.
OpenAIToolCallingAdapter = OpenAIResponsesToolCallingAdapter
OpenAIToolsAdapter = OpenAIResponsesToolCallingAdapter
openai_tool_definitions = BaseFullReplayPolicy().tool_definitions


__all__ = [
    "OpenAIResponsesToolCallingAdapter",
    "OpenAIToolCallingAdapter",
    "OpenAIToolsAdapter",
    "openai_tool_definitions",
    "parse_responses_tool_calls",
    "responses_input",
]
