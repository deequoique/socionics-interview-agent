"""Per-answer element-signal labeling contract (``10-06-element-signal-labeler``,
PRD R1-R2, design.md "Labeling contract").

One provider call rates how a single 24Q answer handles its question's
element: strength (strong/weak/unclear), value (valued/unvalued/unclear), and
presence of the four parameters EX/NR/ST/TM. The request carries only the
question text, its element, the rubric-rendered system prompt (built by
``signal_rubric.render_system_prompt``), and the answer text -- never a type,
a label, a respondent id, or another answer. Dimension is derived from the
validated parameters in code (``derive_dimension``), never asked of the
model. The answer paraphraser used by perturbation V3 lives in
``signal_paraphrase.py`` (kept out of this module so the core label contract
does not grow past the size of ``questionnaire_observations.py``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import hashlib
import json
from typing import Any

from .. import config
from ..adapters import AdapterError
from ..errors import SchemaError
from ..interview.observations import locate_verbatim_span
from ..theory_vocab import ELEMENTS

__all__ = [
    "SIGNAL_LABELING_CONTRACT_VERSION",
    "SIGNAL_LABEL_JSON_SCHEMA",
    "DeterministicSignalLabeler",
    "ProviderSignalLabeler",
    "SignalLabel",
    "build_labeling_request",
    "derive_dimension",
    "request_id_for",
    "usage_from_result",
    "validate_labeling_response",
]

SIGNAL_LABELING_CONTRACT_VERSION = "24q-element-signal-labeling.v1"

_STRENGTH_JUDGEMENTS = ("strong", "weak", "unclear")
_VALUE_JUDGEMENTS = ("valued", "unvalued", "unclear")
_PARAMETER_NAMES = ("EX", "NR", "ST", "TM")
_DIMENSION_LEVELS = {"TM": 4, "ST": 3, "NR": 2, "EX": 1}
# Highest-first: the order ``derive_dimension`` walks to find the highest
# present parameter (TM=4D down to EX=1D).
_DIMENSION_ORDER = ("TM", "ST", "NR", "EX")


def _judgement_field_schema(choices: Sequence[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "judgement": {"type": "string", "enum": list(choices)},
            "evidence": {"type": ["string", "null"]},
        },
        "required": ["judgement", "evidence"],
    }


def _parameter_field_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "present": {"type": "boolean"},
            "evidence": {"type": ["string", "null"]},
        },
        "required": ["present", "evidence"],
    }


SIGNAL_LABEL_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "strength": _judgement_field_schema(_STRENGTH_JUDGEMENTS),
        "value": _judgement_field_schema(_VALUE_JUDGEMENTS),
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": {name: _parameter_field_schema() for name in _PARAMETER_NAMES},
            "required": list(_PARAMETER_NAMES),
        },
    },
    "required": ["strength", "value", "parameters"],
}


def _opaque_id(*parts: Any) -> str:
    payload = "|".join(str(part) for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def request_id_for(respondent_id: str, question_id: str, variant: str, repeat: int) -> str:
    """Opaque request id: the raw ``respondent_id`` never reaches a request,
    only this sha256 prefix does."""

    return _opaque_id(respondent_id, question_id, variant, repeat)


def build_labeling_request(request_id: str, question_text: str, element: str, answer_text: str) -> dict[str, Any]:
    if element not in ELEMENTS:
        raise SchemaError(f"invalid labeling request element: {element!r}")
    return {
        "contract": SIGNAL_LABELING_CONTRACT_VERSION,
        "request_id": request_id,
        "question": {"text": question_text, "element": element},
        "answer_text": answer_text,
    }


class SignalLabel:
    """One validated per-answer label.

    ``strength``/``value`` are one of their three judgement choices or
    ``"missing"`` (a non-``unclear`` judgement whose evidence did not locate
    verbatim). ``parameters`` maps each of EX/NR/ST/TM to ``"present"``,
    ``"absent"``, or ``"missing"``. ``evidence`` holds only the *kept*
    located spans, keyed by field name (``"strength"``, ``"value"``, or a
    parameter name); an ``unclear`` judgement or an absent parameter is never
    a key here, matching the rubric's own "evidence is null" rule.
    """

    __slots__ = ("strength", "value", "parameters", "evidence", "non_verbatim")

    def __init__(
        self,
        *,
        strength: str,
        value: str,
        parameters: Mapping[str, str],
        evidence: Mapping[str, str],
        non_verbatim: int,
    ) -> None:
        self.strength = strength
        self.value = value
        self.parameters = dict(parameters)
        self.evidence = dict(evidence)
        self.non_verbatim = non_verbatim

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SignalLabel):
            return NotImplemented
        return self.to_dict() == other.to_dict()

    def __repr__(self) -> str:  # pragma: no cover - debugging aid only
        return f"SignalLabel({self.to_dict()!r})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "strength": self.strength,
            "value": self.value,
            "parameters": dict(self.parameters),
            "evidence": dict(self.evidence),
            "non_verbatim": self.non_verbatim,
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


def _require_object(value: Any, keys: Sequence[str], error: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != set(keys):
        raise SchemaError(error)
    return value


def _resolve_evidence(
    *,
    field_name: str,
    kept_value: str,
    evidence_raw: Any,
    labeled_text: str,
    evidence_out: dict[str, str],
) -> tuple[str, int]:
    """Shared verbatim-or-missing resolution for a judgement/parameter field.

    Returns ``(resolved_value, non_verbatim_increment)``. ``kept_value`` is
    what to report when the evidence locates verbatim (the judgement string,
    or ``"present"``); the "nothing to verify" case (``unclear``/``False``)
    is handled by the caller before this is reached.
    """

    if not isinstance(evidence_raw, str) or not evidence_raw.strip():
        return "missing", 1
    located = locate_verbatim_span(evidence_raw, labeled_text)
    if located is None:
        return "missing", 1
    evidence_out[field_name] = located
    return kept_value, 0


def validate_labeling_response(payload: Any, labeled_text: str) -> SignalLabel:
    """Validate one provider payload against ``SIGNAL_LABEL_JSON_SCHEMA``.

    Any shape violation (missing/extra key, choice outside the enum, a
    non-boolean ``present``) raises :class:`~socionics_agent.errors.SchemaError`
    -- fail closed for that call. A judgement other than ``unclear`` (or a
    ``present`` parameter) whose evidence does not locate verbatim in
    ``labeled_text`` (via ``locate_verbatim_span``) becomes ``"missing"``
    rather than raising, and increments ``non_verbatim``. ``labeled_text`` is
    the text actually handed to the model for this call -- the answer text,
    or its V3 paraphrase.
    """

    body = _as_mapping(payload, error="signal label payload must be a JSON object")
    _require_object(body, ("strength", "value", "parameters"), "signal label payload has missing or extra fields")

    strength_raw = _require_object(body["strength"], ("judgement", "evidence"), "signal label strength is malformed")
    if strength_raw["judgement"] not in _STRENGTH_JUDGEMENTS:
        raise SchemaError("signal label strength.judgement is outside the allowed set")
    value_raw = _require_object(body["value"], ("judgement", "evidence"), "signal label value is malformed")
    if value_raw["judgement"] not in _VALUE_JUDGEMENTS:
        raise SchemaError("signal label value.judgement is outside the allowed set")
    parameters_raw = _require_object(body["parameters"], _PARAMETER_NAMES, "signal label parameters are malformed")
    parsed_parameters: dict[str, Mapping[str, Any]] = {}
    for name in _PARAMETER_NAMES:
        entry = _require_object(parameters_raw[name], ("present", "evidence"), f"signal label parameters.{name} is malformed")
        if not isinstance(entry["present"], bool):
            raise SchemaError(f"signal label parameters.{name}.present must be a boolean")
        parsed_parameters[name] = entry

    evidence: dict[str, str] = {}
    non_verbatim = 0

    strength_judgement = strength_raw["judgement"]
    if strength_judgement == "unclear":
        strength_result = "unclear"
    else:
        strength_result, increment = _resolve_evidence(
            field_name="strength",
            kept_value=strength_judgement,
            evidence_raw=strength_raw["evidence"],
            labeled_text=labeled_text,
            evidence_out=evidence,
        )
        non_verbatim += increment

    value_judgement = value_raw["judgement"]
    if value_judgement == "unclear":
        value_result = "unclear"
    else:
        value_result, increment = _resolve_evidence(
            field_name="value",
            kept_value=value_judgement,
            evidence_raw=value_raw["evidence"],
            labeled_text=labeled_text,
            evidence_out=evidence,
        )
        non_verbatim += increment

    parameters_result: dict[str, str] = {}
    for name in _PARAMETER_NAMES:
        entry = parsed_parameters[name]
        if not entry["present"]:
            parameters_result[name] = "absent"
            continue
        resolved, increment = _resolve_evidence(
            field_name=name,
            kept_value="present",
            evidence_raw=entry["evidence"],
            labeled_text=labeled_text,
            evidence_out=evidence,
        )
        parameters_result[name] = resolved
        non_verbatim += increment

    return SignalLabel(
        strength=strength_result,
        value=value_result,
        parameters=parameters_result,
        evidence=evidence,
        non_verbatim=non_verbatim,
    )


def derive_dimension(parameters: Mapping[str, str], ignore: Sequence[str] = ()) -> int | None:
    """Derive dimension (4/3/2/1) from validated parameter states.

    ``None`` when any of the four parameters is ``"missing"`` (an
    evidence-verification failure -- we cannot safely tell present from
    absent) -- checked *before* ``ignore`` is applied, so a demanded
    parameter that failed verification still makes the whole answer
    undimensioned. Otherwise, parameters named in ``ignore`` (the question's
    own ``explicit_demands`` for the ``strict`` variant) are dropped, and the
    highest remaining ``"present"`` parameter in the order TM(4) > ST(3) >
    NR(2) > EX(1) is returned; ``None`` when none remain present.
    """

    if any(parameters.get(name) == "missing" for name in _PARAMETER_NAMES):
        return None
    ignored = set(ignore)
    for name in _DIMENSION_ORDER:
        if name in ignored:
            continue
        if parameters.get(name) == "present":
            return _DIMENSION_LEVELS[name]
    return None


def usage_from_result(result: Any) -> dict[str, int | None] | None:
    """Best-effort token-usage extraction from a Responses-API result (AC7 cost
    measurement, design.md "Configuration").

    Read defensively with ``getattr`` -- the shape varies across SDK
    versions and a fake test double may supply only some of it.
    ``None`` when the result carries no recognizable usage at all (e.g. a
    bare string/mapping payload, or a fake with no ``usage`` attribute);
    otherwise every one of the four fields is present, individually
    ``None`` when that specific piece is unavailable.
    """

    usage = getattr(result, "usage", None)
    if usage is None:
        return None
    input_tokens = getattr(usage, "input_tokens", None)
    output_tokens = getattr(usage, "output_tokens", None)
    input_details = getattr(usage, "input_tokens_details", None)
    cached_input_tokens = getattr(input_details, "cached_tokens", None) if input_details is not None else None
    output_details = getattr(usage, "output_tokens_details", None)
    reasoning_tokens = getattr(output_details, "reasoning_tokens", None) if output_details is not None else None
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_input_tokens": cached_input_tokens,
        "reasoning_tokens": reasoning_tokens,
    }


def _call_signal_provider(
    client: Any,
    request: Mapping[str, Any],
    *,
    system_prompt: str,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> Any:
    label = getattr(client, "label", None)
    if callable(label):
        return label(request)
    if callable(client):
        return client(request)
    responses = getattr(client, "responses", None)
    create = getattr(responses, "create", None)
    if callable(create):
        kwargs: dict[str, Any] = {
            "input": [
                {"role": "system", "content": system_prompt},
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
                "name": "socionics_element_signal_label",
                "strict": True,
                "schema": SIGNAL_LABEL_JSON_SCHEMA,
            }
        }
        return create(**kwargs)
    raise AdapterError("signal label provider client is not callable", code="signal_provider_unavailable")


class ProviderSignalLabeler:
    """Provider-backed per-answer labeler, mirroring ``ProviderCorpusObservationExtractor``."""

    def __init__(
        self,
        client: Any,
        *,
        system_prompt: str,
        model: str = "element-signal-labeler",
        model_version: str | None = None,
        reasoning_effort: str | None = None,
    ) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("signal labeler client must be an injectable provider client")
        self.client = client
        self.system_prompt = system_prompt
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.reasoning_effort = reasoning_effort
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, system_prompt: str, model: str | None = None) -> "ProviderSignalLabeler":
        from ..openai_adapter import _load_local_env
        from ..interview.extractor import _bounded_retry_count, _bounded_timeout_seconds

        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "OpenAI SDK is required for the provider signal labeler", code="provider_sdk_missing",
            ) from exc

        api_key = config.api_key()
        if not api_key:
            raise AdapterError(
                "OPENAI_API_KEY is required for the provider signal labeler",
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
        return cls(OpenAI(**kwargs), system_prompt=system_prompt, model=selected_model, model_version=selected_model)

    def _invoke(self, request: Mapping[str, Any]) -> Any:
        self.requests.append(request)
        reasoning_effort = (
            self.reasoning_effort if self.reasoning_effort is not None else config.reasoning_effort("signal")
        )
        try:
            return _call_signal_provider(
                self.client,
                request,
                system_prompt=self.system_prompt,
                model=self.model,
                reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="signal_label_provider_error") from exc

    def label(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        from ..interview.extractor import _extract_response_text

        result = self._invoke(request)
        return _extract_response_text(result)

    def label_with_usage(self, request: Mapping[str, Any]) -> tuple[Mapping[str, Any] | str, dict[str, Any] | None]:
        """Like :meth:`label`, plus best-effort token usage for cost
        measurement (AC7); ``None`` usage when the result carries none."""

        from ..interview.extractor import _extract_response_text

        result = self._invoke(request)
        return _extract_response_text(result), usage_from_result(result)


class DeterministicSignalLabeler:
    """Injectable fake labeler for deterministic tests.

    Thread-safe (a lock guards ``requests``/``fixtures`` mutation), mirroring
    ``DeterministicCorpusObservationExtractor`` so the same instance can be
    shared across a worker pool.
    """

    model_version = "fake-element-signal-labeler.v1"

    def __init__(self, fixtures: Sequence[Mapping[str, Any] | str] | None = None, *, function: Any = None) -> None:
        import threading

        self._fixtures = list(fixtures or ())
        self._function = function
        self.requests: list[Mapping[str, Any]] = []
        self._lock = threading.Lock()

    def label(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        with self._lock:
            self.requests.append(request)
            if self._function is not None:
                function = self._function
            elif self._fixtures:
                return self._fixtures.pop(0)
            else:
                return {
                    "strength": {"judgement": "unclear", "evidence": None},
                    "value": {"judgement": "unclear", "evidence": None},
                    "parameters": {name: {"present": False, "evidence": None} for name in _PARAMETER_NAMES},
                }
        return function(request)

    def label_with_usage(self, request: Mapping[str, Any]) -> tuple[Mapping[str, Any] | str, dict[str, Any] | None]:
        """Like :meth:`label`; usage is always ``None`` -- a fake call has no
        token cost to report."""

        return self.label(request), None
