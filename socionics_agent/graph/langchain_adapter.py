"""LangChain model boundary for the provider-neutral A1 tool loop.

The graph and :class:`~socionics_agent.loop.ToolLoop` deal in small,
JSON-compatible request and response values.  This module is the only place
where those values are turned into LangChain messages or model tool bindings.
It deliberately does not use LangChain's generic agent executor: the
assessment policy and ``ToolExecutor`` remain the owners of action legality
and domain mutation.

``LangChainToolCallingAdapter`` accepts any LangChain ``Runnable``.  Chat
models that expose ``bind_tools`` (including ``ChatOpenAI``) receive the
phase-specific strict tool definitions supplied by ``ToolLoopRequest``.  A
pre-bound or deterministic ``Runnable`` may omit ``bind_tools``; it still
receives the same ``BaseMessage`` sequence and must return an ``AIMessage``
or an equivalent provider-neutral value.

LangChain messages, runnables, and provider clients are intentionally runtime
objects.  They are never returned from this module and therefore never enter
the LangGraph checkpoint state.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
import inspect
import json
from typing import Any, Callable, Protocol, cast

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import Runnable
from .. import config
from ..adapters import AdapterError
from ..loop import ToolAgentResponse, ToolCall, ToolLoopRequest


class ToolBindableRunnable(Protocol):
    """The optional LangChain extension used by chat models.

    ``Runnable`` itself intentionally does not prescribe ``bind_tools``.
    Keeping this protocol structural lets deterministic ``RunnableLambda``
    fixtures and already-bound runnables be used without a provider package.
    """

    def bind_tools(self, tools: Sequence[Mapping[str, Any]], **kwargs: Any) -> Runnable[Any, Any]:
        ...


def _json_value(value: Any, *, field_name: str) -> Any:
    """Return a JSON-compatible copy without retaining SDK objects.

    Model SDK objects must not cross into request messages by accident.  This
    helper is intentionally stricter than ``json.dumps(default=str)`` so a
    provider response cannot silently turn into an opaque string.
    """

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {
            str(key): _json_value(child, field_name=field_name)
            for key, child in value.items()
        }
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_json_value(child, field_name=field_name) for child in value]
    raise ValueError(f"{field_name} is not JSON-compatible")


def _json_text(value: Any, *, field_name: str) -> str:
    try:
        return json.dumps(
            _json_value(value, field_name=field_name),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} is not JSON-compatible") from exc


def _adapter_error(message: str, *, code: str = "invalid_provider_response") -> AdapterError:
    """Build a safe adapter error without including provider payloads."""

    return AdapterError(message, code=code)


def strict_tool_definitions(
    definitions: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], ...]:
    """Validate policy-owned strict tools without changing their wire shape.

    Policy definitions already use the Responses API function-tool shape:
    ``{"type": "function", "name": ..., "parameters": ...}``.  Passing
    that shape through LangChain's generic OpenAI converter can turn it into
    the Chat Completions shape with ``function.name`` nested under a
    ``function`` object.  That shape is invalid when ChatOpenAI selects the
    Responses API, so this boundary validates and copies the policy schema
    without converting it.  Non-strict schemas are rejected rather than
    silently upgraded: the policy's tool-schema digest must describe the
    exact schema the model receives.
    """

    if isinstance(definitions, (str, bytes)) or not isinstance(definitions, Sequence):
        raise _adapter_error("tool definitions must be a list", code="invalid_tool_schema")

    normalized: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for index, definition in enumerate(definitions):
        if not isinstance(definition, Mapping):
            raise _adapter_error(
                f"tool definition {index} is invalid",
                code="invalid_tool_schema",
            )
        raw = deepcopy(dict(definition))
        if raw.get("type") != "function":
            raise _adapter_error(
                f"tool definition {index} is not a function",
                code="invalid_tool_schema",
            )
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip() or name in seen_names:
            raise _adapter_error(
                "tool definitions contain an invalid or duplicate name",
                code="invalid_tool_schema",
            )
        if raw.get("strict") is not True:
            raise _adapter_error(
                "tool definitions must be strict",
                code="invalid_tool_schema",
            )
        parameters = raw.get("parameters")
        if not isinstance(parameters, Mapping):
            raise _adapter_error(
                f"tool definition {index} has invalid parameters",
                code="invalid_tool_schema",
            )
        # Keep the Responses API wire shape intact.  In particular, ``name``
        # must remain at ``tools[i]["name"]`` rather than becoming
        # ``tools[i]["function"]["name"]``.
        normalized.append(raw)
        seen_names.add(name)
    return tuple(normalized)


def _result_function_call(result: Mapping[str, Any], *, index: int) -> tuple[str, str, Mapping[str, Any]]:
    """Extract the preceding model call represented by a tool result."""

    call_id = result.get("call_id")
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError(f"tool result {index} is missing call_id")
    function_call = result.get("_function_call")
    if isinstance(function_call, Mapping):
        name = function_call.get("name", function_call.get("tool_name"))
        arguments = function_call.get("arguments", function_call.get("input", {}))
    else:
        name = result.get("name", result.get("tool_name"))
        arguments = {}
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"tool result {index} is missing tool name")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError as exc:
            raise ValueError(f"tool result {index} has invalid call arguments") from exc
    if not isinstance(arguments, Mapping):
        raise ValueError(f"tool result {index} call arguments must be an object")
    return call_id, name, cast(Mapping[str, Any], arguments)


def messages_for_request(request: ToolLoopRequest) -> tuple[BaseMessage, ...]:
    """Build the bounded LangChain message sequence for one model turn.

    Each prior result is represented by the normal ``AIMessage`` /
    ``ToolMessage`` pair expected by LangChain chat models.  The request's
    state summary is serialized as a single human message, preserving the
    existing answer-visibility boundary owned by ``ToolLoop``.
    """

    if not isinstance(request, ToolLoopRequest):
        raise _adapter_error("LangChain adapter request is invalid", code="invalid_tool_request")
    if not isinstance(request.protocol_text, str) or not request.protocol_text.strip():
        raise _adapter_error("LangChain adapter request is missing protocol text", code="invalid_tool_request")
    context = {
        "run_id": request.run_id,
        "respondent_id": request.respondent_id,
        "protocol_version": request.protocol_version,
        "state_summary": _json_value(request.state_summary, field_name="state_summary"),
    }
    messages: list[BaseMessage] = [
        SystemMessage(content=request.protocol_text),
        HumanMessage(content=_json_text(context, field_name="request context")),
    ]
    for index, raw_result in enumerate(request.tool_results):
        if not isinstance(raw_result, Mapping):
            raise _adapter_error(
                f"tool result {index} is invalid",
                code="invalid_tool_request",
            )
        try:
            call_id, name, arguments = _result_function_call(raw_result, index=index)
            safe_arguments = _json_value(arguments, field_name="tool call arguments")
            output = _json_text(raw_result, field_name="tool result")
        except (TypeError, ValueError) as exc:
            raise _adapter_error(
                f"tool result {index} is invalid",
                code="invalid_tool_request",
            ) from exc
        messages.append(
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": call_id,
                        "name": name,
                        "args": safe_arguments,
                    }
                ],
            )
        )
        messages.append(ToolMessage(content=output, tool_call_id=call_id, name=name))
    return tuple(messages)


def _message_text(message: BaseMessage) -> str | None:
    """Extract only ordinary text content from a LangChain message."""

    content = getattr(message, "content", None)
    if isinstance(content, str):
        return content.strip() or None
    if not isinstance(content, Sequence) or isinstance(content, (str, bytes)):
        return None
    parts: list[str] = []
    for item in content:
        if isinstance(item, str):
            parts.append(item)
        elif isinstance(item, Mapping):
            item_type = item.get("type")
            text = item.get("text")
            if item_type in {"text", "output_text", "input_text"} and isinstance(text, str):
                parts.append(text)
    value = "".join(parts).strip()
    return value or None


def _raw_tool_calls(message: Any) -> Sequence[Any]:
    calls = getattr(message, "tool_calls", None)
    if calls is None and isinstance(message, Mapping):
        calls = message.get("tool_calls")
    if calls is None:
        return ()
    if isinstance(calls, (str, bytes)) or not isinstance(calls, Sequence):
        raise ValueError("AIMessage tool_calls must be a list")
    return calls


def _response_message(value: Any) -> BaseMessage | None:
    """Find the final BaseMessage in common Runnable output containers."""

    if isinstance(value, BaseMessage):
        return value
    if isinstance(value, Mapping):
        # A mapping may expose both a human-readable ``message`` and
        # ``tool_calls``.  Prefer the message object when present, but do not
        # mistake a plain message string for the complete provider response.
        for key in ("messages", "message"):
            if key in value:
                found = _response_message(value.get(key))
                if found is not None:
                    return found
        return None
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for item in reversed(value):
            found = _response_message(item)
            if found is not None:
                return found
    return None


def _safe_counter(value: Any) -> int | None:
    """Normalize one usage counter without retaining arbitrary metadata."""

    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def _usage_from_mapping(value: Any) -> dict[str, int]:
    if not isinstance(value, Mapping):
        return {}
    usage: dict[str, int] = {}
    aliases = {
        "input_tokens": "input_tokens",
        "prompt_tokens": "input_tokens",
        "output_tokens": "output_tokens",
        "completion_tokens": "output_tokens",
        "total_tokens": "total_tokens",
    }
    for source, target in aliases.items():
        counter = _safe_counter(value.get(source))
        if counter is not None:
            usage[target] = counter
    return usage


def _safe_response_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:256] if value else None


def _langchain_telemetry(value: Any) -> tuple[dict[str, int] | None, str | None]:
    """Extract only token counters and a bounded provider response ID."""

    message = _response_message(value)
    candidates: list[Any] = []
    if message is not None:
        candidates.extend((getattr(message, "usage_metadata", None), getattr(message, "response_metadata", None)))
    if isinstance(value, Mapping):
        candidates.extend((value.get("usage_metadata"), value.get("response_metadata"), value.get("usage")))

    usage: dict[str, int] = {}
    request_id: str | None = None
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        usage.update(_usage_from_mapping(candidate))
        nested = candidate.get("token_usage", candidate.get("usage"))
        usage.update(_usage_from_mapping(nested))
        if request_id is None:
            for key in ("request_id", "response_id", "id"):
                request_id = _safe_response_id(candidate.get(key))
                if request_id is not None:
                    break
    if request_id is None and message is not None:
        request_id = _safe_response_id(getattr(message, "id", None))
    if "total_tokens" not in usage and {"input_tokens", "output_tokens"} <= usage.keys():
        usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]
    return (usage or None), request_id


def _parse_tool_call(raw_call: Any, *, index: int) -> ToolCall:
    if not isinstance(raw_call, Mapping):
        raise ValueError(f"AIMessage tool call {index} is invalid")
    call_id = raw_call.get("id", raw_call.get("call_id"))
    name = raw_call.get("name", raw_call.get("tool_name"))
    arguments = raw_call.get("args", raw_call.get("arguments", raw_call.get("input", {})))
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError(f"AIMessage tool call {index} is missing id")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"AIMessage tool call {index} is missing name")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError as exc:
            raise ValueError(f"AIMessage tool call {index} has invalid arguments") from exc
    if not isinstance(arguments, Mapping):
        raise ValueError(f"AIMessage tool call {index} arguments must be an object")
    # A ToolCall constructor performs its own contract validation.  Pass a
    # plain dictionary so no LangChain object can escape this boundary.
    return ToolCall(call_id=call_id, name=name, arguments=dict(_json_value(arguments, field_name="tool arguments")))


def parse_langchain_response(value: Any) -> ToolAgentResponse:
    """Translate an ``AIMessage`` (or an equivalent Runnable output).

    LangChain chat models return ``AIMessage``.  Supporting a final message
    in a mapping/sequence makes the adapter composable with common LangChain
    prompt pipelines while keeping the output strictly provider-neutral.
    """

    message: Any = value
    if isinstance(value, Mapping):
        if "messages" in value:
            message = value.get("messages")
        elif "message" in value and not "tool_calls" in value:
            message = value.get("message")
        elif "tool_calls" in value:
            # Allow a deterministic fake to return a mapping while preserving
            # LangChain's ``args`` spelling as well as the domain
            # ``arguments`` spelling.
            try:
                raw_calls = value.get("tool_calls")
                if raw_calls is None or isinstance(raw_calls, (str, bytes)) or not isinstance(raw_calls, Sequence):
                    raise ValueError("tool_calls must be a list")
                calls = tuple(_parse_tool_call(raw_call, index=index) for index, raw_call in enumerate(raw_calls))
                message_value = value.get("message")
                if isinstance(message_value, BaseMessage):
                    message_value = _message_text(message_value)
                return ToolAgentResponse(
                    tool_calls=calls,
                    message=message_value if isinstance(message_value, str) else None,
                )
            except Exception as exc:
                raise _adapter_error("invalid LangChain tool response") from exc
        elif "name" in value or "tool_name" in value:
            try:
                return ToolAgentResponse(tool_calls=(_parse_tool_call(value, index=0),))
            except Exception as exc:
                raise _adapter_error("invalid LangChain tool response") from exc
    if isinstance(message, Sequence) and not isinstance(message, (str, bytes, bytearray)):
        candidates = [item for item in message if isinstance(item, BaseMessage)]
        if not candidates:
            raise _adapter_error("LangChain response does not contain an AI message")
        message = candidates[-1]
    if not isinstance(message, BaseMessage):
        raise _adapter_error("LangChain response is not a message")
    try:
        calls = tuple(_parse_tool_call(raw_call, index=index) for index, raw_call in enumerate(_raw_tool_calls(message)))
    except (TypeError, ValueError) as exc:
        raise _adapter_error("invalid LangChain tool response") from exc
    invalid_calls = getattr(message, "invalid_tool_calls", ())
    if invalid_calls:
        raise _adapter_error("invalid LangChain tool response")
    return ToolAgentResponse(tool_calls=calls, message=_message_text(message))


def _supported_kwargs(function: Callable[..., Any], kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Pass optional bind arguments only when the Runnable supports them."""

    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):  # pragma: no cover - unusual extension callable
        return dict(kwargs)
    parameters = signature.parameters
    if any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()):
        return dict(kwargs)
    return {key: value for key, value in kwargs.items() if key in parameters}


def _coalesce_chunks(chunks: Iterable[Any]) -> Any:
    """Combine streamed LangChain message chunks into one final value."""

    accumulated: Any = None
    for chunk in chunks:
        if accumulated is None:
            accumulated = chunk
            continue
        try:
            accumulated = accumulated + chunk
        except (TypeError, ValueError):
            # Some Runnable pipelines yield a final AIMessage after metadata
            # chunks.  The last actual message is the safest representation.
            if isinstance(chunk, BaseMessage):
                accumulated = chunk
    return accumulated


async def _acoalesce_chunks(chunks: AsyncIterator[Any]) -> Any:
    accumulated: Any = None
    async for chunk in chunks:
        if accumulated is None:
            accumulated = chunk
            continue
        try:
            accumulated = accumulated + chunk
        except (TypeError, ValueError):
            if isinstance(chunk, BaseMessage):
                accumulated = chunk
    return accumulated


@dataclass
class LangChainToolCallingAdapter:
    """Use a LangChain ``Runnable`` behind the A1 ``ToolCallingAdapter`` seam.

    ``runnable`` is injected and remains process-local.  The adapter never
    stores a LangChain message, provider client, or response in a value that
    the graph can checkpoint.  ``model_version`` is the only model identity
    exposed to the surrounding runtime.
    """

    runnable: Runnable[Any, Any]
    model_version: str = "langchain-runnable"
    progress_callback: Callable[[str, Mapping[str, Any]], None] | None = None
    requests: list[ToolLoopRequest] = field(default_factory=list, init=False, repr=False)
    last_usage: dict[str, int] | None = field(default=None, init=False)
    last_request_id: str | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if not hasattr(self.runnable, "invoke") or not callable(self.runnable.invoke):
            raise TypeError("runnable must provide LangChain invoke()")
        if not isinstance(self.model_version, str) or not self.model_version.strip():
            raise ValueError("model_version must not be empty")

    def _bind(self, definitions: Sequence[Mapping[str, Any]]) -> Runnable[Any, Any]:
        bind_tools = getattr(self.runnable, "bind_tools", None)
        if not callable(bind_tools):
            # RunnableLambda and already-bound test/model runnables do not
            # expose bind_tools.  Their contract is to honor the tool schema
            # they were constructed with; the request remains message-only.
            return self.runnable
        kwargs = _supported_kwargs(
            bind_tools,
            {
                "strict": True,
                "tool_choice": "required",
                "parallel_tool_calls": False,
            },
        )
        try:
            bound = bind_tools(list(definitions), **kwargs)
        except Exception as exc:
            raise _adapter_error("LangChain tool binding failed", code="invalid_tool_schema") from exc
        if not hasattr(bound, "invoke") or not callable(bound.invoke):
            raise _adapter_error("LangChain tool binding returned an invalid runnable", code="invalid_tool_schema")
        return cast(Runnable[Any, Any], bound)

    def _invoke(self, request: ToolLoopRequest, messages: Sequence[BaseMessage], definitions: Sequence[Mapping[str, Any]]) -> Any:
        bound = self._bind(definitions)
        try:
            return bound.invoke(list(messages))
        except AdapterError:
            raise
        except Exception as exc:
            status_code = getattr(exc, "status_code", None)
            if isinstance(status_code, int) and 100 <= status_code <= 599:
                raise AdapterError(
                    f"LangChain model request failed: HTTP {status_code}",
                    code=f"provider_http_{status_code}",
                    status_code=status_code,
                ) from exc
            raise AdapterError(
                f"LangChain model request failed: {type(exc).__name__}",
                code="provider_request_error",
            ) from exc

    def respond(self, request: ToolLoopRequest) -> ToolAgentResponse:
        """Invoke one model turn and normalize its ``AIMessage`` output."""

        self.requests.append(request)
        self.last_usage = None
        self.last_request_id = None
        try:
            definitions = strict_tool_definitions(request.tools)
            messages = messages_for_request(request)
        except AdapterError:
            raise
        except Exception as exc:
            raise _adapter_error("LangChain adapter request is invalid", code="invalid_tool_request") from exc
        raw = self._invoke(request, messages, definitions)
        self.last_usage, self.last_request_id = _langchain_telemetry(raw)
        try:
            return parse_langchain_response(raw)
        except AdapterError:
            raise
        except Exception as exc:  # pragma: no cover - parser is defensive
            raise _adapter_error("invalid LangChain tool response") from exc

    step = respond

    def stream(self, request: ToolLoopRequest) -> Iterable[ToolAgentResponse]:
        """Consume a Runnable stream and yield one normalized final response.

        Tool-call argument chunks are accumulated by LangChain's message
        chunk implementation.  The adapter emits only the final normalized
        response; callers that need progress can use ``progress_callback``
        and receive tool name/id metadata without raw argument text.
        """

        self.requests.append(request)
        self.last_usage = None
        self.last_request_id = None
        try:
            definitions = strict_tool_definitions(request.tools)
            messages = messages_for_request(request)
            bound = self._bind(definitions)
            stream_method = getattr(bound, "stream", None)
            if not callable(stream_method):
                raise _adapter_error("LangChain runnable does not support streaming", code="provider_stream_error")
            chunks = stream_method(list(messages))
            raw = _coalesce_chunks(chunks)
            if raw is None:
                raise _adapter_error("LangChain stream ended without a response", code="provider_stream_incomplete")
            self.last_usage, self.last_request_id = _langchain_telemetry(raw)
            yield parse_langchain_response(raw)
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(
                f"LangChain streaming request failed: {type(exc).__name__}",
                code="provider_stream_error",
            ) from exc

    async def arespond(self, request: ToolLoopRequest) -> ToolAgentResponse:
        """Async equivalent of :meth:`respond` for async graph nodes."""

        self.requests.append(request)
        self.last_usage = None
        self.last_request_id = None
        try:
            definitions = strict_tool_definitions(request.tools)
            messages = messages_for_request(request)
            bound = self._bind(definitions)
            ainvoke = getattr(bound, "ainvoke", None)
            if not callable(ainvoke):
                raise _adapter_error("LangChain runnable does not support async invoke", code="provider_request_error")
            raw = await ainvoke(list(messages))
            self.last_usage, self.last_request_id = _langchain_telemetry(raw)
            return parse_langchain_response(raw)
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(
                f"LangChain async request failed: {type(exc).__name__}",
                code="provider_request_error",
            ) from exc

    async def astream(self, request: ToolLoopRequest) -> AsyncIterator[ToolAgentResponse]:
        """Consume an async Runnable stream and yield one normalized response."""

        self.requests.append(request)
        self.last_usage = None
        self.last_request_id = None
        try:
            definitions = strict_tool_definitions(request.tools)
            messages = messages_for_request(request)
            bound = self._bind(definitions)
            astream_method = getattr(bound, "astream", None)
            if not callable(astream_method):
                raise _adapter_error("LangChain runnable does not support async streaming", code="provider_stream_error")
            raw = await _acoalesce_chunks(astream_method(list(messages)))
            if raw is None:
                raise _adapter_error("LangChain stream ended without a response", code="provider_stream_incomplete")
            self.last_usage, self.last_request_id = _langchain_telemetry(raw)
            yield parse_langchain_response(raw)
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(
                f"LangChain async streaming request failed: {type(exc).__name__}",
                code="provider_stream_error",
            ) from exc

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        reasoning_effort: str | None = None,
        max_output_tokens: int | None = None,
    ) -> "LangChainToolCallingAdapter":
        """Construct a ``ChatOpenAI``-backed adapter from local environment.

        Importing ``langchain_openai`` is lazy so deterministic tests and
        deployments using another LangChain provider do not need the OpenAI
        integration installed.  The returned adapter is still provider
        neutral to the graph; only this factory knows about ChatOpenAI.
        """

        try:
            from dotenv import load_dotenv
        except ImportError:  # pragma: no cover - optional convenience
            load_dotenv = None
        if load_dotenv is not None:
            load_dotenv(override=False)
        api_key = config.api_key()
        if not api_key:
            raise AdapterError("OPENAI_API_KEY is not set", code="provider_configuration_error")
        try:
            from langchain_openai import ChatOpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "langchain-openai is not installed; install the 'openai' project extra",
                code="provider_configuration_error",
            ) from exc

        resolved_model = config.model(model)
        resolved_effort = config.legacy_reasoning_effort(reasoning_effort)
        token_value = max_output_tokens
        if token_value is None:
            try:
                token_value = config.max_output_tokens()
            except config.ConfigurationError as exc:
                raise AdapterError(str(exc), code="provider_configuration_error") from exc
        if token_value < 1:
            raise AdapterError(
                "max_output_tokens must be positive",
                code="provider_configuration_error",
            )
        try:
            timeout = config.timeout_seconds()
        except config.ConfigurationError as exc:
            raise AdapterError(str(exc), code="provider_configuration_error") from exc
        options: dict[str, Any] = {
            "api_key": api_key,
            "model": resolved_model,
            "timeout": timeout,
            # The ToolLoop owns retry accounting and telemetry.
            "max_retries": 0,
            "max_tokens": token_value,
            # A1 policy tools use the Responses API wire shape, where a
            # function tool has ``name`` at the top level.  Do not let
            # ChatOpenAI infer Chat Completions from an unfamiliar model name
            # or a proxy-specific endpoint.
            "use_responses_api": True,
        }
        if resolved_effort:
            options["reasoning_effort"] = resolved_effort
        base_url = config.base_url()
        if base_url is not None:
            options["base_url"] = base_url
        try:
            runnable = ChatOpenAI(**options)
        except Exception as exc:
            # Constructor errors may contain API key or endpoint details.
            raise AdapterError(
                f"LangChain ChatOpenAI configuration failed: {type(exc).__name__}",
                code="provider_configuration_error",
            ) from exc
        return cls(runnable=runnable, model_version=str(resolved_model))


# Explicit names make the provider seam easy to discover without making the
# graph depend on a provider-specific class.  ``from_env`` is the only path
# that instantiates ChatOpenAI; deterministic callers inject a Runnable.
LangChainAdapter = LangChainToolCallingAdapter
LangChainOpenAIToolCallingAdapter = LangChainToolCallingAdapter


__all__ = [
    "LangChainAdapter",
    "LangChainOpenAIToolCallingAdapter",
    "LangChainToolCallingAdapter",
    "ToolBindableRunnable",
    "messages_for_request",
    "parse_langchain_response",
    "strict_tool_definitions",
]
