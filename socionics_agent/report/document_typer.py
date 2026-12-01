"""Document-typer contract v1: request/schema, validation, provider and
deterministic implementations (``09-26-report-generation`` PRD R1/R2).

Mirrors ``scripts/bayes_calibrate.py``'s ``ProviderDirectTyper``/
``DeterministicDirectTyper`` (themselves mirroring
``socionics_agent.interview.judge.ProviderJudge``): a thin, testable seam
around ``client.responses.create`` (or an injected ``infer``/callable
double), with strict-JSON-schema output and fail-closed validation. Unlike
the direct typer (which ranks types only), this contract also asks for
verbatim-quoted reasons, since the report card must ground its verdict in
the respondent's own words (PRD R4).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import threading
from typing import Any

from .. import locale
from ..prompt_roles import data_only, system_text
from .panel.schemas import max_quote_chars
from .. import config
from ..openai_structured import build_openai_client
from ..adapters import AdapterError
from ..constants import SOCIONICS_TYPES
from ..errors import SchemaError, ValidationError

__all__ = [
    "DOCUMENT_TYPER_CONTRACT_VERSION",
    "DOCUMENT_TYPER_JSON_SCHEMA",
    "DeterministicDocumentTyper",
    "DocumentTyperProvider",
    "ProviderDocumentTyper",
    "RawReason",
    "Sample",
    "build_request",
    "parse_document_typing",
]

DOCUMENT_TYPER_CONTRACT_VERSION = "report-document-typer.v1"

_MAX_REASONS = 6
_MAX_QUOTES_PER_REASON = 3
# Quote limit follows the report language (panel.schemas.MAX_QUOTE_CHARS_BY_LANGUAGE).

_TYPER_INSTRUCTION = (
    "You are given one respondent's document view: their questionnaire answers and/or interview "
    "turns, assembled and rendered by the product itself. Rank the three most likely socionics "
    "types using Model A reasoning, using only the 16 type codes: " + ", ".join(SOCIONICS_TYPES) + ". "
    "For your top-ranked reasoning, give 3-6 short reasons; every reason names one type it supports "
    "and one or more quotes copied VERBATIM (character-for-character) from document_text -- never "
    "paraphrase, translate, or invent a quote. A reason with no genuine verbatim quote is worthless "
    "and will be discarded; do not fabricate one. notes_zh is a short Chinese rationale for internal "
    "audit only; it is never shown to the user."
)
# ``claim_zh`` / ``notes_zh`` are historical names; under en they carry English.
_TYPER_INSTRUCTION_EN = _TYPER_INSTRUCTION.replace(
    "notes_zh is a short Chinese rationale", "Write every claim_zh in English. notes_zh is a short English rationale"
)


def typer_instruction() -> str:
    return _TYPER_INSTRUCTION_EN if locale.language() == "en" else _TYPER_INSTRUCTION


def _document_typer_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "top3": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "type": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                        "score": {"type": "number"},
                    },
                    "required": ["type", "score"],
                },
            },
            "reasons": {
                "type": "array",
                "minItems": 0,
                "maxItems": _MAX_REASONS,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "type": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                        "claim_zh": {"type": "string"},
                        "quotes": {
                            "type": "array",
                            "minItems": 0,
                            "maxItems": _MAX_QUOTES_PER_REASON,
                            "items": {"type": "string"},
                        },
                    },
                    "required": ["type", "claim_zh", "quotes"],
                },
            },
            "notes_zh": {"type": "string"},
        },
        "required": ["top3", "reasons", "notes_zh"],
    }


DOCUMENT_TYPER_JSON_SCHEMA: dict[str, Any] = _document_typer_json_schema()


def build_request(document_text: str) -> dict[str, Any]:
    """Build one document-typing request (PRD R2): contract + schema + the
    already-rendered (masked) document text -- nothing else. No
    ``respondent_id``/profile fields: the document itself is the only
    context, unlike the judge's element-profile request."""

    return {
        "contract": DOCUMENT_TYPER_CONTRACT_VERSION,
        "output_schema": DOCUMENT_TYPER_JSON_SCHEMA,
        "document_text": document_text,
    }


@dataclass(frozen=True, slots=True)
class RawReason:
    """One raw, not-yet-verbatim-checked reason from a document-typer sample."""

    type_code: str
    claim_zh: str
    quotes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class DocumentTypingResult:
    top3: tuple[tuple[str, float], ...]
    reasons: tuple[RawReason, ...]
    notes_zh: str


@dataclass(frozen=True, slots=True)
class Sample:
    """One sampled document-typer call's outcome (PRD R3).

    ``top3``/``reasons``/``notes_zh`` are empty/blank when ``valid`` is
    ``False`` -- a failed sample is still counted (for the vote/validity
    denominator) but contributes nothing to ``sampling.decide``/
    ``reasons.select`` beyond that.
    """

    index: int
    valid: bool
    top3: tuple[tuple[str, float], ...] = ()
    reasons: tuple[RawReason, ...] = ()
    notes_zh: str = ""
    error_code: str | None = None
    elapsed_ms: float = 0.0


class DocumentTyperProvider:
    """Duck-typed contract for a raw-document typer (mirrors ``JudgeProvider``)."""

    model_version: str

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str: ...


def _as_object(value: Any, *, message: str) -> Mapping[str, Any]:
    if isinstance(value, Mapping):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise SchemaError(message) from exc
        if isinstance(parsed, Mapping):
            return parsed
    raise SchemaError(message)


def _validate_top3(top3_raw: Any) -> tuple[tuple[str, float], ...]:
    if not isinstance(top3_raw, list) or len(top3_raw) != 3:
        raise SchemaError("document typing output top3 must be a list of 3 entries")
    top3: list[tuple[str, float]] = []
    seen: set[str] = set()
    previous_score: float | None = None
    for item in top3_raw:
        if not isinstance(item, Mapping):
            raise SchemaError("document typing top3 entry must be an object")
        type_code = item.get("type")
        score = item.get("score")
        if type_code not in SOCIONICS_TYPES:
            raise ValidationError("document typing top3 type must be one of the 16 frozen codes")
        if type_code in seen:
            raise ValidationError("document typing top3 types must be distinct")
        seen.add(type_code)
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            raise SchemaError("document typing top3 score must be a number")
        score = float(score)
        if previous_score is not None and score > previous_score:
            raise ValidationError("document typing top3 scores must be non-increasing")
        previous_score = score
        top3.append((type_code, score))
    return tuple(top3)


def _validate_reasons(reasons_raw: Any) -> tuple[RawReason, ...]:
    if not isinstance(reasons_raw, list) or len(reasons_raw) > _MAX_REASONS:
        raise SchemaError(f"document typing output reasons must be a list of at most {_MAX_REASONS}")
    reasons: list[RawReason] = []
    for item in reasons_raw:
        if not isinstance(item, Mapping):
            raise SchemaError("document typing reason must be an object")
        type_code = item.get("type")
        if type_code not in SOCIONICS_TYPES:
            raise ValidationError("document typing reason type must be one of the 16 frozen codes")
        claim_zh = item.get("claim_zh")
        if not isinstance(claim_zh, str) or not claim_zh.strip():
            raise SchemaError("document typing reason claim_zh must be a non-empty string")
        quotes_raw = item.get("quotes")
        if not isinstance(quotes_raw, list) or len(quotes_raw) > _MAX_QUOTES_PER_REASON:
            raise SchemaError(f"document typing reason quotes must be a list of at most {_MAX_QUOTES_PER_REASON}")
        quotes: list[str] = []
        quote_limit = max_quote_chars()
        for quote in quotes_raw:
            if not isinstance(quote, str) or not quote or len(quote) > quote_limit:
                raise SchemaError(f"document typing quote must be a non-empty string of at most {quote_limit} chars")
            quotes.append(quote)
        reasons.append(RawReason(type_code=type_code, claim_zh=claim_zh, quotes=tuple(quotes)))
    return tuple(reasons)


def parse_document_typing(value: Mapping[str, Any] | str) -> DocumentTypingResult:
    """Parse and validate one raw document-typer response (PRD R2).

    Fail-closed like ``judge._validate_judgement``/``bayes_calibrate.
    _validate_direct_typing``: 3 distinct top3 codes with non-increasing
    scores, at most 6 reasons each with at most 3 quotes of at most 200
    chars. Raises :class:`SchemaError`/:class:`ValidationError`, never a
    bare exception -- the caller (``report/runner.py``) treats any
    exception from this function identically to a provider-call failure.
    """

    payload = _as_object(value, message="document typing output must be a JSON object")
    unknown = set(payload) - {"top3", "reasons", "notes_zh"}
    if unknown:
        raise SchemaError("document typing output contains unsupported fields")
    top3 = _validate_top3(payload.get("top3"))
    reasons = _validate_reasons(payload.get("reasons"))
    notes_zh = payload.get("notes_zh")
    if not isinstance(notes_zh, str):
        raise SchemaError("document typing output notes_zh must be a string")
    return DocumentTypingResult(top3=top3, reasons=reasons, notes_zh=notes_zh)


def _call_document_typer_provider(
    client: Any,
    request: Mapping[str, Any],
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> Any:
    infer = getattr(client, "infer", None)
    if callable(infer):
        return infer(request)
    if callable(client):
        return client(request)
    responses = getattr(client, "responses", None)
    create = getattr(responses, "create", None)
    if callable(create):
        kwargs: dict[str, Any] = {
            "model": model,
            "store": False,
            "input": [
                {"role": "system", "content": system_text(typer_instruction())},
                {"role": "user", "content": json.dumps(data_only(request), ensure_ascii=False)},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "socionics_document_typing",
                    "strict": True,
                    "schema": DOCUMENT_TYPER_JSON_SCHEMA,
                }
            },
        }
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        return create(**kwargs)
    raise AdapterError("document typer provider client is not callable", code="document_typer_provider_unavailable")


class ProviderDocumentTyper:
    """Provider-backed document typer, mirroring ``ProviderJudge``/``ProviderDirectTyper``.

    Reads the whole rendered document as plain text and asks for a ranked
    top3 plus verbatim-quoted reasons; never caches or logs the document
    text itself.
    """

    def __init__(self, client: Any, *, model: str = "socionics-document-typer", model_version: str | None = None) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("document typer client must be an injectable provider client")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "ProviderDocumentTyper":
        from ..openai_adapter import _load_local_env

        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "OpenAI SDK is required for the provider document typer", code="provider_sdk_missing",
            ) from exc
        api_key = config.api_key()
        if not api_key:
            raise AdapterError(
                "OPENAI_API_KEY is required for the provider document typer",
                code="provider_credentials_missing",
            )
        from ..interview.extractor import _bounded_retry_count, _bounded_timeout_seconds

        kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": _bounded_timeout_seconds(),
            "max_retries": _bounded_retry_count(),
        }
        base_url = config.base_url()
        if base_url is not None:
            kwargs["base_url"] = base_url
        selected_model = config.model(model)
        return cls(build_openai_client(**kwargs), model=selected_model, model_version=selected_model)

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        from ..interview.extractor import _extract_response_text

        self.requests.append(request)
        reasoning_effort = config.reasoning_effort("report")
        try:
            response = _call_document_typer_provider(
                self.client, request, model=self.model, reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="document_typer_provider_error") from exc
        return _extract_response_text(response)


class DeterministicDocumentTyper:
    """Injectable fake document typer for deterministic tests (mirrors
    ``DeterministicJudge``/``DeterministicDirectTyper``).

    Thread-safe: ``report/runner.py`` calls ``infer`` ``SOCIONICS_REPORT_
    SAMPLES`` times per report, all from the same worker thread in 0.1, but
    the lock keeps this safe even if that ever changes.
    """

    model_version = "fake-document-typer.v1"

    def __init__(
        self,
        responses: Sequence[Mapping[str, Any] | str] | None = None,
        *,
        function: Any = None,
    ) -> None:
        self.responses = list(responses or ())
        self.function = function
        self.requests: list[Mapping[str, Any]] = []
        self._lock = threading.Lock()

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        with self._lock:
            self.requests.append(request)
            if self.function is not None:
                function = self.function
            elif self.responses:
                return self.responses.pop(0)
            else:
                raise SchemaError("deterministic document typer has no configured response")
        return function(request)
