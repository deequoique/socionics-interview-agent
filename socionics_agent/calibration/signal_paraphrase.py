"""Answer paraphraser for the element-signal labeler's V3 perturbation
(``10-06-element-signal-labeler``, PRD R7, design.md "Labeling contract").

Split out of ``signal_labeling.py`` (design.md "Module boundaries": "if the
paraphraser pushes it well past that [~400 lines], move the paraphraser into
``signal_paraphrase.py``") so the core per-answer label contract stays small.
A paraphrase is meaning-preserving and cached per ``(respondent_id,
question_id)`` so V3 always labels against a fixed text, independent of the
rubric version.
"""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from typing import Any

from .. import config
from ..adapters import AdapterError
from ..errors import SchemaError

__all__ = [
    "ANSWER_PARAPHRASE_CONTRACT_VERSION",
    "ANSWER_PARAPHRASE_JSON_SCHEMA",
    "DeterministicAnswerParaphraser",
    "ProviderAnswerParaphraser",
    "build_paraphrase_request",
    "paraphrase_request_id_for",
    "validate_paraphrase",
]

ANSWER_PARAPHRASE_CONTRACT_VERSION = "24q-answer-paraphrase.v1"

ANSWER_PARAPHRASE_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"paraphrase": {"type": "string", "minLength": 1}},
    "required": ["paraphrase"],
}

_PARAPHRASE_INSTRUCTION = (
    "你要把一条问卷回答改写成意思完全相同但措辞不同的版本，供后续标注使用。"
    "只能换词换句式，语言不变，长度大致相当；不得增加、删除或改变任何主张、例子、条件或立场；"
    "不要添加任何评论、标签或解释，只输出改写后的正文。"
)


def _opaque_id(*parts: Any) -> str:
    payload = "|".join(str(part) for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def paraphrase_request_id_for(respondent_id: str, question_id: str) -> str:
    """Opaque request id: the raw ``respondent_id`` never reaches a request."""

    return _opaque_id(respondent_id, question_id, "paraphrase")


def build_paraphrase_request(request_id: str, answer_text: str) -> dict[str, Any]:
    return {
        "contract": ANSWER_PARAPHRASE_CONTRACT_VERSION,
        "request_id": request_id,
        "answer_text": answer_text,
    }


def _as_mapping(value: Any, *, error: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise SchemaError(error) from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise SchemaError(error)


def validate_paraphrase(payload: Any) -> str:
    body = _as_mapping(payload, error="answer paraphrase payload must be a JSON object")
    if set(body) != {"paraphrase"}:
        raise SchemaError("answer paraphrase payload has missing or extra fields")
    paraphrase = body["paraphrase"]
    if not isinstance(paraphrase, str) or not paraphrase.strip():
        raise SchemaError("answer paraphrase must be a non-empty string")
    return paraphrase


def _call_paraphrase_provider(
    client: Any,
    request: Mapping[str, Any],
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> Any:
    paraphrase = getattr(client, "paraphrase", None)
    if callable(paraphrase):
        return paraphrase(request)
    if callable(client):
        return client(request)
    responses = getattr(client, "responses", None)
    create = getattr(responses, "create", None)
    if callable(create):
        kwargs: dict[str, Any] = {
            "input": [
                {"role": "system", "content": _PARAPHRASE_INSTRUCTION},
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": json.dumps(request, ensure_ascii=False, sort_keys=True)}
                    ],
                },
            ],
            "store": False,
        }
        if model:
            kwargs["model"] = model
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        kwargs["text"] = {
            "format": {
                "type": "json_schema",
                "name": "socionics_answer_paraphrase",
                "strict": True,
                "schema": ANSWER_PARAPHRASE_JSON_SCHEMA,
            }
        }
        return create(**kwargs)
    raise AdapterError("answer paraphrase provider client is not callable", code="paraphrase_provider_unavailable")


class ProviderAnswerParaphraser:
    """Provider-backed answer paraphraser, mirroring ``ProviderSignalLabeler``."""

    def __init__(
        self,
        client: Any,
        *,
        model: str = "answer-paraphraser",
        model_version: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("answer paraphraser client must be an injectable provider client")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.reasoning_effort = reasoning_effort
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "ProviderAnswerParaphraser":
        from ..openai_adapter import _load_local_env
        from ..interview.extractor import _bounded_retry_count, _bounded_timeout_seconds

        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "OpenAI SDK is required for the provider answer paraphraser", code="provider_sdk_missing",
            ) from exc

        api_key = config.api_key()
        if not api_key:
            raise AdapterError(
                "OPENAI_API_KEY is required for the provider answer paraphraser",
                code="provider_credentials_missing",
            )
        kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": _bounded_timeout_seconds(),
            "max_retries": _bounded_retry_count(),
        }
        base_url = config.base_url()
        if base_url is not None:
            kwargs["base_url"] = base_url
        selected_model = config.model(model)
        return cls(OpenAI(**kwargs), model=selected_model, model_version=selected_model)

    def _invoke(self, request: Mapping[str, Any]) -> Any:
        self.requests.append(request)
        reasoning_effort = (
            self.reasoning_effort if self.reasoning_effort is not None else config.reasoning_effort("signal")
        )
        try:
            return _call_paraphrase_provider(
                self.client, request, model=self.model, reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="paraphrase_provider_error") from exc

    def paraphrase(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        from ..interview.extractor import _extract_response_text

        result = self._invoke(request)
        return _extract_response_text(result)

    def paraphrase_with_usage(
        self, request: Mapping[str, Any]
    ) -> tuple[Mapping[str, Any] | str, dict[str, Any] | None]:
        """Like :meth:`paraphrase`, plus best-effort token usage (AC7)."""

        from ..interview.extractor import _extract_response_text
        from .signal_labeling import usage_from_result

        result = self._invoke(request)
        return _extract_response_text(result), usage_from_result(result)


class DeterministicAnswerParaphraser:
    """Injectable fake paraphraser for deterministic tests.

    Thread-safe, mirroring ``DeterministicSignalLabeler``. The default
    function (no fixtures, no injected function) returns the answer text
    unchanged with a fixed marker prefix -- deterministic and clearly not a
    real paraphrase, so a test never mistakes it for provider output.
    """

    model_version = "fake-answer-paraphraser.v1"

    def __init__(self, fixtures: list[Mapping[str, Any] | str] | None = None, *, function: Any = None) -> None:
        import threading

        self._fixtures = list(fixtures or ())
        self._function = function
        self.requests: list[Mapping[str, Any]] = []
        self._lock = threading.Lock()

    def paraphrase(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        with self._lock:
            self.requests.append(request)
            if self._function is not None:
                function = self._function
            elif self._fixtures:
                return self._fixtures.pop(0)
            else:
                return {"paraphrase": f"[paraphrase] {request['answer_text']}"}
        return function(request)

    def paraphrase_with_usage(
        self, request: Mapping[str, Any]
    ) -> tuple[Mapping[str, Any] | str, dict[str, Any] | None]:
        """Like :meth:`paraphrase`; usage is always ``None`` for a fake call."""

        return self.paraphrase(request), None
