"""Optional LangSmith tracing helpers.

Tracing is deliberately opt-in.  When it is enabled for a real evaluation,
LangSmith receives the actual inputs and outputs for every Runnable/Graph
boundary so the run can be debugged in the UI.  The only transformation made
to those payloads is credential redaction (API keys and authentication
headers).  The redaction happens in the callback tracer *before* a
``langchain`` ``Run`` is created, and is repeated at the LangSmith client
boundary as defence in depth.

Pass ``--langsmith-hide-io`` (a script-only CLI option, e.g. on
``scripts/run_frozen_pilot.py``; never an environment variable, C4) for the
old all-hidden behaviour.  This is useful for environments where even
ordinary evaluation payloads must not leave the machine, while keeping the
normal opt-in experience inspectable.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import re
from typing import Any, Iterator, Mapping

from . import config


try:  # LangChain is a required project dependency; keep import errors clear.
    from langchain_core.outputs import LLMResult
    from langchain_core.tracers import LangChainTracer
except ImportError:  # pragma: no cover - only relevant to a partial install
    LLMResult = Any  # type: ignore[assignment,misc]
    LangChainTracer = object  # type: ignore[assignment,misc]


ALLOWED_TRACE_METADATA_KEYS = frozenset(
    {"arm", "pair_id", "split", "model_identity", "experiment", "run_id", "attempt"}
)
DEFAULT_LANGSMITH_API_URL = "https://api.smith.langchain.com"
DEFAULT_LANGSMITH_PROJECT = "socionics-agent-evaluation"
DEFAULT_LANGSMITH_RUN_NAME_PREFIX = "socionics-evaluation"


# Keys which carry authentication material.  Keep this list intentionally
# narrow enough that ordinary model fields named ``token_count`` or
# ``submission_id`` remain visible in traces.  Matching is case-insensitive
# and ignores separators so ``api-key`` and ``api_key`` are equivalent.
_AUTH_KEY_MARKERS = frozenset(
    {
        "api_key",
        "apikey",
        "api_token",
        "access_token",
        "refresh_token",
        "id_token",
        "client_secret",
        "secret_key",
        "authorization",
        "proxy_authorization",
        "proxy_auth",
        "www_authenticate",
        "cookie",
        "set_cookie",
    }
)
_AUTH_KEY_RE = re.compile(r"[^a-z0-9]+")
_BEARER_RE = re.compile(r"(?i)(\b(?:bearer|basic)\s+)[^\s,;]+")
_KEY_ASSIGNMENT_RE = re.compile(
    r"(?i)(\b(?:api[_-]?key|api[_-]?token|access[_-]?token|refresh[_-]?token|"
    r"client[_-]?secret|authorization|x[_-]?api[_-]?key|authentication)\s*[:=]\s*)(['\"]?)([^\s,'\"}]+)"
)
_COOKIE_ASSIGNMENT_RE = re.compile(
    r"(?i)(\b(?:cookie|set-cookie)\s*[:=]\s*)(['\"]?)([^\r\n,'\"}]+)"
)
_KNOWN_KEY_RE = re.compile(
    r"(?i)\b(?:sk|pk|rk|lsv2)(?:[-_][A-Za-z0-9]+){1,}\b"
)
_REDACTED = "[REDACTED]"


class LangSmithConfigurationError(RuntimeError):
    """Raised when explicitly requested tracing cannot be configured safely."""


@contextmanager
def suppress_ambient_tracing() -> Iterator[None]:
    """Disable process-wide LangChain tracing for a local-only code block.

    ``LANGCHAIN_TRACING_V2`` is evaluated by LangChain at Runnable invocation
    time, so resolving this project's explicit settings is not enough to keep
    preflight and fake runs local.  Keep the import lazy because LangSmith is
    an optional dependency; when it is unavailable, the surrounding code is
    already unable to create a LangSmith client.
    """

    try:
        from langsmith.run_helpers import tracing_context
    except ImportError:  # pragma: no cover - exercised without the optional extra
        with nullcontext():
            yield
        return
    with tracing_context(enabled=False):
        yield


def _normalized_key(value: Any) -> str:
    """Normalize a mapping key for authentication-field matching."""

    return _AUTH_KEY_RE.sub("_", str(value).strip().lower()).strip("_")


def _is_auth_key(value: Any) -> bool:
    normalized = _normalized_key(value)
    if normalized in _AUTH_KEY_MARKERS:
        return True
    # Header spelling often includes an ``x-`` prefix; match the meaningful
    # suffix while avoiding generic fields such as ``token_count``.
    return normalized in {
        "x_api_key",
        "x_auth_token",
        "x_access_token",
        "x_authorization",
        "authentication",
        "auth_header",
        "request_auth",
        "response_auth",
    }


def _redact_text(value: str) -> str:
    """Redact credential-shaped substrings while retaining ordinary text."""

    # Header-style values must be scrubbed even when they are embedded in a
    # provider exception or a serialized request representation.
    value = _BEARER_RE.sub(r"\1" + _REDACTED, value)
    value = _KEY_ASSIGNMENT_RE.sub(r"\1\2" + _REDACTED, value)
    value = _COOKIE_ASSIGNMENT_RE.sub(r"\1\2" + _REDACTED, value)
    # OpenAI/LangSmith key prefixes are useful enough to recognize without
    # attempting to enumerate every provider's exact key alphabet.
    value = _KNOWN_KEY_RE.sub(_REDACTED, value)
    return value


def redact_trace_value(value: Any, *, _key: Any = None) -> Any:
    """Return a JSON-shaped copy with only credentials removed.

    This is deliberately *not* a privacy projection: answer text, complete
    requests, tool arguments, model output, rankings, and errors remain
    visible.  The copy is made before LangChain's tracer constructs its
    in-memory ``Run`` object, which prevents a credential-bearing object from
    entering the tracer and relying on a later client-side filter.
    """

    if _is_auth_key(_key):
        return _REDACTED
    if isinstance(value, str):
        return _redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, Mapping):
        return {
            str(key): redact_trace_value(child, _key=key)
            for key, child in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_trace_value(child) for child in value]
    if isinstance(value, (bytes, bytearray, memoryview)):
        try:
            return _redact_text(bytes(value).decode("utf-8"))
        except UnicodeDecodeError:
            return f"<{type(value).__name__} len={len(value)}>"

    # Pydantic models (including LangChain messages and generations) are
    # converted to ordinary mappings without invoking their repr, which may
    # include request headers.
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            dumped = model_dump(mode="json")
        except TypeError:
            try:
                dumped = model_dump()
            except Exception:
                dumped = None
        except Exception:
            dumped = None
        if dumped is not None:
            return redact_trace_value(dumped, _key=_key)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        try:
            dumped = to_dict()
        except Exception:
            dumped = None
        if dumped is not None:
            return redact_trace_value(dumped, _key=_key)

    # Last-resort objects are represented as text, but still pass through the
    # credential-pattern scrubber.  This keeps tracing best-effort even for a
    # provider SDK type unknown to this project.
    return _redact_text(str(value))


def redact_trace_payload(value: Any) -> dict[str, Any]:
    """LangSmith ``hide_inputs``/``hide_outputs`` callable.

    The client callbacks type these payloads as dictionaries.  Preserve a
    mapping when possible and wrap scalar values in ``{"value": ...}`` so
    the callable remains valid for every LangChain boundary.
    """

    projected = redact_trace_value(value)
    return dict(projected) if isinstance(projected, Mapping) else {"value": projected}


def _redact_error(error: BaseException) -> BaseException:
    """Create an exception whose message cannot contain credentials."""

    message = _redact_text(str(error))
    return RuntimeError(message or type(error).__name__)


def _safe_llm_result(response: Any) -> Any:
    """Clone an LLM result after credential redaction.

    ``LangChainTracer`` expects an ``LLMResult`` rather than a plain mapping
    when it completes an LLM run.  Re-validating the redacted JSON keeps all
    ordinary generations/tool calls visible while ensuring the original
    response object is never passed to the base tracer.
    """

    if not isinstance(response, LLMResult):
        # The base tracer's LLM hook requires ``model_dump`` and
        # ``generations``.  Do not pass an arbitrary provider object through;
        # use the independent fallback below instead.
        response = None
    if response is not None:
        try:
            from langchain_core.outputs import ChatGeneration, Generation

            safe_generations: list[list[Any]] = []
            for batch in response.generations:
                safe_batch: list[Any] = []
                for generation in batch:
                    generation_info = redact_trace_value(
                        getattr(generation, "generation_info", None)
                    )
                    message = getattr(generation, "message", None)
                    if message is not None:
                        # Rebuild the message separately.  Validating an
                        # entire ChatGeneration through LLMResult can drop
                        # the ``tool_calls`` extension field, which would make
                        # the LangSmith trace misleading even though it is
                        # safe.  Message validation preserves complete raw
                        # model output/tool arguments after redaction.
                        message_value = redact_trace_value(message)
                        message_type = type(message)
                        safe_message = None
                        validator = getattr(message_type, "model_validate", None)
                        if callable(validator) and isinstance(message_value, Mapping):
                            try:
                                safe_message = validator(message_value)
                            except Exception:
                                safe_message = None
                        if safe_message is None:
                            from langchain_core.messages import AIMessage

                            safe_message = AIMessage(
                                content=message_value.get("content", _REDACTED)
                                if isinstance(message_value, Mapping)
                                else _REDACTED,
                                additional_kwargs=(
                                    message_value.get("additional_kwargs", {})
                                    if isinstance(message_value, Mapping)
                                    else {}
                                ),
                                response_metadata=(
                                    message_value.get("response_metadata", {})
                                    if isinstance(message_value, Mapping)
                                    else {}
                                ),
                                tool_calls=(
                                    message_value.get("tool_calls", [])
                                    if isinstance(message_value, Mapping)
                                    and isinstance(message_value.get("tool_calls", []), list)
                                    else []
                                ),
                                invalid_tool_calls=(
                                    message_value.get("invalid_tool_calls", [])
                                    if isinstance(message_value, Mapping)
                                    and isinstance(message_value.get("invalid_tool_calls", []), list)
                                    else []
                                ),
                            )
                        try:
                            safe_batch.append(
                                ChatGeneration(
                                    message=safe_message,
                                    generation_info=generation_info,
                                )
                            )
                        except Exception:
                            safe_batch.append(Generation(text=_REDACTED))
                    else:
                        safe_batch.append(
                            Generation(
                                text=_redact_text(str(getattr(generation, "text", _REDACTED))),
                                generation_info=generation_info,
                            )
                        )
                safe_generations.append(safe_batch)
            return LLMResult(
                generations=safe_generations,
                llm_output=redact_trace_value(getattr(response, "llm_output", None)),
                run=redact_trace_value(getattr(response, "run", None)),
            )
        except Exception:
            # A provider may add an SDK-specific generation type that this
            # version of langchain-core cannot rebuild.  Fall through to a
            # minimal valid result so tracing never reintroduces the raw
            # object.
            pass
    try:
        from langchain_core.outputs import Generation

        # This fallback is intentionally independent of ``response``.  A
        # malformed/provider-specific result must never be passed through to
        # the base tracer merely because validation failed.
        return LLMResult(
            generations=[[Generation(text=_REDACTED)]],
            llm_output={"trace_redaction": True},
        )
    except Exception:  # pragma: no cover - defensive for old core versions
        # ``langchain-core`` is a required dependency of this project, so the
        # branch above is expected to work.  Keep a tiny object with the
        # methods/attributes BaseTracer needs as a final no-raw fallback for a
        # partial installation; never return ``response`` here.
        class _FallbackLLMResult:
            generations: list[list[Any]] = []

            @staticmethod
            def model_dump() -> dict[str, Any]:
                return {
                    "generations": [],
                    "llm_output": {"trace_redaction": True},
                    "type": "LLMResult",
                }

        return _FallbackLLMResult()


def _redact_run_before_base_tracer(run: Any) -> Any:
    """Scrub a newly-created Run before BaseTracer sees it."""

    for field in ("serialized", "inputs", "outputs", "extra", "events"):
        if hasattr(run, field):
            setattr(run, field, redact_trace_value(getattr(run, field)))
    if hasattr(run, "error") and getattr(run, "error", None):
        setattr(run, "error", _redact_text(str(getattr(run, "error"))))
    return run


class CredentialRedactingLangChainTracer(LangChainTracer):
    """LangChain tracer that exposes raw IO except for credentials.

    The public callback methods in ``LangChainTracer`` delegate to the
    ``_create_*``/``_complete_*`` hooks below.  Intercepting at those hooks
    keeps the implementation compatible across supported langchain-core
    releases while ensuring the base tracer only ever receives redacted
    values.  ``on_chat_model_start`` creates its Run inline, so
    ``_start_trace`` is also guarded.
    """

    def _start_trace(self, run: Any) -> Any:
        return super()._start_trace(_redact_run_before_base_tracer(run))

    def _create_chain_run(self, serialized: Any, inputs: Any, *args: Any, **kwargs: Any) -> Any:
        return super()._create_chain_run(
            redact_trace_value(serialized),
            redact_trace_value(inputs),
            *args,
            **redact_trace_value(kwargs),
        )

    def _complete_chain_run(self, outputs: Any, run_id: Any, inputs: Any = None) -> Any:
        return super()._complete_chain_run(
            redact_trace_value(outputs),
            run_id,
            None if inputs is None else redact_trace_value(inputs),
        )

    def _create_tool_run(self, serialized: Any, input_str: Any, *args: Any, **kwargs: Any) -> Any:
        return super()._create_tool_run(
            redact_trace_value(serialized),
            _redact_text(str(input_str)),
            *args,
            **redact_trace_value(kwargs),
        )

    def _complete_tool_run(self, output: Any, run_id: Any) -> Any:
        return super()._complete_tool_run(redact_trace_value(output), run_id)

    def _create_llm_run(self, serialized: Any, prompts: Any, *args: Any, **kwargs: Any) -> Any:
        return super()._create_llm_run(
            redact_trace_value(serialized),
            redact_trace_value(prompts),
            *args,
            **redact_trace_value(kwargs),
        )

    def _complete_llm_run(self, response: Any, run_id: Any) -> Any:
        return super()._complete_llm_run(_safe_llm_result(response), run_id)

    def _create_retrieval_run(self, serialized: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
        return super()._create_retrieval_run(
            redact_trace_value(serialized),
            _redact_text(str(query)),
            *args,
            **redact_trace_value(kwargs),
        )

    def _complete_retrieval_run(self, documents: Any, run_id: Any) -> Any:
        return super()._complete_retrieval_run(redact_trace_value(documents), run_id)

    def _errored_chain_run(self, error: BaseException, inputs: Any, run_id: Any) -> Any:
        return super()._errored_chain_run(
            _redact_error(error),
            None if inputs is None else redact_trace_value(inputs),
            run_id,
        )

    def _errored_tool_run(self, error: BaseException, run_id: Any) -> Any:
        return super()._errored_tool_run(_redact_error(error), run_id)

    def _errored_llm_run(self, error: BaseException, run_id: Any, response: Any = None) -> Any:
        return super()._errored_llm_run(
            _redact_error(error),
            run_id,
            None if response is None else _safe_llm_result(response),
        )

    def _errored_retrieval_run(self, error: BaseException, run_id: Any) -> Any:
        return super()._errored_retrieval_run(_redact_error(error), run_id)

    def on_llm_new_token(self, token: Any, *, chunk: Any = None, **kwargs: Any) -> Any:
        # BaseTracer appends token/chunk objects directly to Run.events.
        return super().on_llm_new_token(
            redact_trace_value(token),
            chunk=redact_trace_value(chunk) if chunk is not None else None,
            **kwargs,
        )

    def on_custom_event(self, name: str, data: Any, **kwargs: Any) -> Any:
        return super().on_custom_event(
            _redact_text(str(name)),
            redact_trace_value(data),
            **redact_trace_value(kwargs),
        )

    def on_stream_event(self, event: Any, **kwargs: Any) -> Any:
        return super().on_stream_event(
            redact_trace_value(event),
            **redact_trace_value(kwargs),
        )


def _clean_value(value: Any) -> str | None:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        value = str(value)
    else:
        return None
    value = value.strip().replace("\n", " ").replace("\r", " ")
    return value[:256] if value else None


def allowlisted_trace_metadata(value: Mapping[str, Any] | None) -> dict[str, str]:
    """Keep only safe, scalar tracing metadata."""

    if not isinstance(value, Mapping):
        return {}
    result: dict[str, str] = {}
    for key, raw in value.items():
        name = str(key)
        if name not in ALLOWED_TRACE_METADATA_KEYS:
            continue
        cleaned = _clean_value(raw)
        if cleaned is not None:
            result[name] = cleaned
    return result


@dataclass(frozen=True, slots=True)
class LangSmithTracingSettings:
    """Explicit runner settings resolved from flags/environment."""

    enabled: bool = False
    project: str = DEFAULT_LANGSMITH_PROJECT
    experiment: str | None = None
    run_name_prefix: str = DEFAULT_LANGSMITH_RUN_NAME_PREFIX
    api_url: str | None = None
    hide_io: bool = False

    @classmethod
    def from_env(
        cls,
        *,
        enabled: bool | None = None,
        project: str | None = None,
        experiment: str | None = None,
        run_name_prefix: str | None = None,
        api_url: str | None = None,
        hide_io: bool | None = None,
        force_disabled: bool = False,
    ) -> "LangSmithTracingSettings":
        """Resolve tracing settings.

        Only ``enabled``/``project`` fall back to an environment variable
        (``SOCIONICS_LANGSMITH_ENABLED``/``SOCIONICS_LANGSMITH_PROJECT``, C4);
        ``experiment``/``run_name_prefix``/``api_url``/``hide_io`` are
        script-only CLI options now (e.g. ``scripts/run_frozen_pilot.py``'s
        ``--langsmith-experiment``/``--langsmith-run-name``/
        ``--langsmith-endpoint``/``--langsmith-hide-io``): an explicit
        argument or this dataclass's own default, never an environment read.
        """

        env_enabled = config.langsmith_enabled_raw()
        # Do not inherit LANGCHAIN_TRACING_V2 here.  It is a process-wide
        # LangChain switch and would make a normal evaluator launch trace by
        # accident.  This project requires an explicit project flag (or the
        # project-scoped SOCIONICS_LANGSMITH_ENABLED variable).
        resolved_enabled = bool(env_enabled) if enabled is None else bool(enabled)
        if force_disabled:
            resolved_enabled = False
        # Project names are scoped to this evaluator.  Do not inherit
        # LANGCHAIN_PROJECT/LANGSMITH_PROJECT: those variables are commonly
        # set process-wide by another application and could route an
        # evaluation into an unrelated workspace.
        resolved_project = project or config.langsmith_project() or DEFAULT_LANGSMITH_PROJECT
        resolved_experiment = experiment
        resolved_prefix = run_name_prefix or DEFAULT_LANGSMITH_RUN_NAME_PREFIX
        resolved_hide_io = bool(hide_io) if hide_io is not None else False
        return cls(
            enabled=resolved_enabled,
            project=str(resolved_project).strip() or DEFAULT_LANGSMITH_PROJECT,
            experiment=(str(resolved_experiment).strip() or None) if resolved_experiment else None,
            run_name_prefix=str(resolved_prefix).strip() or DEFAULT_LANGSMITH_RUN_NAME_PREFIX,
            api_url=api_url.rstrip("/") if isinstance(api_url, str) and api_url.strip() else None,
            hide_io=resolved_hide_io,
        )


class LangSmithTraceManager:
    """Build standard LangGraph/LangChain configs for one evaluation run."""

    def __init__(self, settings: LangSmithTracingSettings) -> None:
        self.settings = settings
        self._client: Any = None
        self._tracer: Any = None
        if settings.enabled:
            try:
                from langsmith import Client
            except ImportError as exc:  # pragma: no cover - optional extra
                raise LangSmithConfigurationError(
                    "LangSmith tracing was requested; install the 'langsmith' extra"
                ) from exc
            # C4: the bare LANGSMITH_API_KEY/LANGCHAIN_API_KEY fallbacks were
            # removed; only the project-scoped variable is read now, so this
            # project never silently inherits another application's key.
            api_key = config.langsmith_api_key()
            if not api_key:
                raise LangSmithConfigurationError(
                    "LangSmith tracing was requested but SOCIONICS_LANGSMITH_API_KEY is not set"
                )
            options: dict[str, Any] = {
                "api_key": api_key,
                # Do not inherit LANGCHAIN_ENDPOINT/LANGSMITH_ENDPOINT from
                # another application in the same shell.  A custom endpoint
                # must use this project's explicit setting.
                "api_url": settings.api_url or DEFAULT_LANGSMITH_API_URL,
                # The default is raw IO visibility after credential
                # redaction.  The explicit hide switch remains available for
                # environments that do not permit evaluation payloads to
                # leave the machine.
                "hide_inputs": True if settings.hide_io else redact_trace_payload,
                "hide_outputs": True if settings.hide_io else redact_trace_payload,
                "hide_metadata": allowlisted_trace_metadata,
                # This second client-side boundary also scrubs errors and
                # any fields added by a future LangChain callback.
                "anonymizer": redact_trace_value,
                "omit_traced_runtime_info": True,
            }
            self._client = Client(**options)
            self._tracer = CredentialRedactingLangChainTracer(
                project_name=settings.project,
                client=self._client,
            )

    @property
    def enabled(self) -> bool:
        return bool(self.settings.enabled and self._tracer is not None)

    def config(
        self,
        *,
        arm: str,
        pair_id: str,
        split: str,
        model_identity: str,
        attempt: int | None = None,
    ) -> dict[str, Any]:
        """Return a normal ``RunnableConfig``-compatible tracing config."""

        if arm not in {"B0", "A1"}:
            raise ValueError("trace arm must be B0 or A1")
        metadata: dict[str, Any] = {
            "arm": arm,
            "pair_id": pair_id,
            "split": split,
            "model_identity": model_identity,
            "run_id": pair_id,
        }
        if self.settings.experiment:
            metadata["experiment"] = self.settings.experiment
        if attempt is not None:
            metadata["attempt"] = attempt
        metadata = allowlisted_trace_metadata(metadata)
        result: dict[str, Any] = {
            "callbacks": [self._tracer] if self.enabled else [],
            "metadata": metadata,
            "tags": ["socionics-evaluation", f"arm:{arm}", f"split:{split}"],
            "run_name": f"{self.settings.run_name_prefix}:{arm}:{pair_id}",
        }
        return result

    @contextmanager
    def context(self, config: Mapping[str, Any] | None = None) -> Iterator[None]:
        """Prevent ambient env tracing when this manager is off.

        Explicit callbacks remain the source of enabled traces.  The context
        is a standard LangSmith context manager and is only imported lazily.
        """

        try:
            from langsmith.run_helpers import tracing_context
        except ImportError:  # pragma: no cover - langchain-core normally brings it
            with nullcontext():
                yield
            return
        if self.enabled:
            metadata = config.get("metadata", {}) if isinstance(config, Mapping) else {}
            tags = config.get("tags", []) if isinstance(config, Mapping) else []
            with tracing_context(
                project_name=self.settings.project,
                metadata=allowlisted_trace_metadata(metadata),
                tags=[str(tag) for tag in tags if isinstance(tag, str)],
                client=self._client,
                enabled=True,
            ):
                yield
        else:
            with tracing_context(enabled=False):
                yield

    def flush(self) -> None:
        """Wait for the standard tracer callback queue, if one exists."""

        if self._tracer is not None:
            wait = getattr(self._tracer, "wait_for_futures", None)
            if callable(wait):
                # Tracing is an observability side-channel.  A transient
                # LangSmith transport failure must not turn an otherwise
                # valid measured pair into an evaluator failure.
                try:
                    wait()
                except Exception:
                    return


def invoke_baseline_with_config(function: Any, config: Mapping[str, Any]) -> Any:
    """Invoke B0 through a traceable Runnable and return its real result.

    The optional ``trace_input`` keyword in ``config`` is consumed locally and
    passed to the Runnable as its input.  It is intentionally not included in
    the Runnable config metadata.  The result is converted through
    ``to_dict(include_reasoning=True)`` when available so the LangSmith UI
    shows the complete model response, while the function still returns the
    original domain object to the evaluator.
    """

    from langchain_core.runnables import RunnableLambda

    captured: list[Any] = []
    trace_input = config.get("trace_input") if isinstance(config, Mapping) else None

    def _invoke(_input: Any) -> Any:
        result = function()
        captured.append(result)
        to_dict = getattr(result, "to_dict", None)
        if callable(to_dict):
            try:
                return to_dict(include_reasoning=True)
            except TypeError:
                return to_dict()
        return result

    runnable_config = dict(config)
    runnable_config.pop("trace_input", None)
    RunnableLambda(_invoke).invoke(trace_input, config=runnable_config)
    return captured[0]


__all__ = [
    "ALLOWED_TRACE_METADATA_KEYS",
    "CredentialRedactingLangChainTracer",
    "DEFAULT_LANGSMITH_API_URL",
    "DEFAULT_LANGSMITH_PROJECT",
    "DEFAULT_LANGSMITH_RUN_NAME_PREFIX",
    "LangSmithConfigurationError",
    "LangSmithTraceManager",
    "LangSmithTracingSettings",
    "allowlisted_trace_metadata",
    "invoke_baseline_with_config",
    "redact_trace_payload",
    "redact_trace_value",
    "suppress_ambient_tracing",
]
