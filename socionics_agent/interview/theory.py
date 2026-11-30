"""Strict theory adapters for fact-gated inference.

The adapter is the only object passed to ``InferenceEngine.update``.  It
accepts the allowlisted ``ConfirmedFact.inference_dict()`` projection and
returns a validated inference mapping.  It never accepts a preset ranking
mapping as a theory object, and the registry-backed default intentionally does
not invent a type conclusion because the repository's type-function mapping is
not frozen.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import hashlib
import json
from pathlib import Path
from typing import Any, Protocol

from ..prompt_roles import data_only, system_text
from .. import config
from ..openai_structured import build_openai_client
from ..adapters import AdapterError
from ..constants import SOCIONICS_TYPES
from ..errors import SchemaError, ValidationError
from ..information_theory import InformationTheoryRules
from ..theory_metadata import load_theory_metadata


THEORY_ADAPTER_VERSION = "fact-gated-theory-adapter.v1"
INFERENCE_FACT_ALLOWLIST = frozenset(
    {
        "confirmation_id",
        "candidate_id",
        "event_id",
        "revision",
        "situation",
        "actual_action",
        "decision_factors",
        "outcome",
        "source_turns",
        "alternative_explanations",
        "counterevidence",
        "evidence_grade",
        "conversation_id",
        "verification_status",
        "action",
    }
)
_OUTPUT_KEYS = frozenset(
    {
        "candidate_ranking",
        "ranking",
        "candidate_scores",
        "supporting_evidence",
        "counterevidence",
        "alternative_explanations",
        "unresolved_questions",
        "coverage",
        "stability",
        "stop_conditions",
    }
)
_SENSITIVE_CONTEXT_KEYS = frozenset(
    {
        "emotion",
        "emotion_intensity",
        "emotional_intensity",
        "language_style",
        "preference",
        "pressure",
        "crisis",
        "satisfaction",
        "relationship",
        "raw_dialogue",
        "narrative",
        "text",
    }
)


class TheoryProvider(Protocol):
    """Provider seam for real theory calls."""

    model_version: str

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        """Return a strict inference object."""


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise SchemaError("theory value must be JSON-compatible") from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _identifier(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"{field_name} must be a non-empty string")
    return value.strip()


def _strings(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise SchemaError(f"{field_name} must be a list of strings")
    result = tuple(_identifier(item, field_name) for item in value)
    return result


def _mapping_of_strings(value: Any, field_name: str, allowed_refs: set[str]) -> dict[str, tuple[str, ...]]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SchemaError(f"{field_name} must be an object")
    result: dict[str, tuple[str, ...]] = {}
    for key, refs in value.items():
        key_text = _identifier(key, f"{field_name}.key")
        if key_text not in SOCIONICS_TYPES and key_text not in {"confirmed_facts", "facts"}:
            raise SchemaError(f"{field_name} contains an unknown candidate key")
        normalized = _strings(refs, f"{field_name}.{key_text}")
        if any(reference not in allowed_refs for reference in normalized):
            raise ValidationError(f"{field_name} contains an unknown confirmed fact reference")
        result[key_text] = normalized
    return result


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


def _validate_fact_projection(fact: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(fact, Mapping):
        raise SchemaError("theory facts must be objects")
    unknown = set(fact) - INFERENCE_FACT_ALLOWLIST
    if unknown:
        raise SchemaError("theory input contains fields outside inference_dict allowlist")
    required = {"confirmation_id", "candidate_id", "event_id", "situation", "actual_action", "outcome", "source_turns"}
    if not required <= set(fact):
        raise SchemaError("theory input fact is missing required inference fields")
    if fact.get("verification_status") not in {"user_confirmed", "user_corrected"}:
        raise ValidationError("theory input requires confirmed fact versions")
    if not isinstance(fact.get("source_turns"), Sequence) or isinstance(fact.get("source_turns"), (str, bytes)):
        raise SchemaError("theory input source_turns must be a list")
    return {key: fact[key] for key in INFERENCE_FACT_ALLOWLIST if key in fact}


def _validate_output(value: Any, *, fact_ids: set[str], default_stop: str | None = None) -> dict[str, Any]:
    output = _as_object(value, message="theory provider output must be a JSON object")
    unknown = set(output) - _OUTPUT_KEYS
    if unknown:
        raise SchemaError("theory provider output contains unsupported fields")
    if "candidate_ranking" in output and "ranking" in output and output["candidate_ranking"] != output["ranking"]:
        raise ValidationError("theory provider ranking aliases disagree")
    ranking_value = output.get("candidate_ranking", output.get("ranking", ()))
    if isinstance(ranking_value, Mapping) or isinstance(ranking_value, (str, bytes, bytearray)) or not isinstance(ranking_value, Sequence):
        raise SchemaError("theory candidate ranking must be an ordered list")
    ranking = tuple(ranking_value)
    if any(not isinstance(item, str) or item not in SOCIONICS_TYPES for item in ranking):
        raise SchemaError("theory candidate ranking contains an unknown type")
    if len(ranking) != len(set(ranking)):
        raise ValidationError("theory candidate ranking contains duplicate types")
    scores_value = output.get("candidate_scores", {})
    if not isinstance(scores_value, Mapping):
        raise SchemaError("theory candidate_scores must be an object")
    scores: dict[str, float] = {}
    for key, score in scores_value.items():
        if key not in SOCIONICS_TYPES:
            raise SchemaError("theory candidate_scores contains an unknown type")
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            raise SchemaError("theory candidate scores must be numeric")
        scores[str(key)] = float(score)
    supporting = _mapping_of_strings(output.get("supporting_evidence", {}), "supporting_evidence", fact_ids)
    counter = _mapping_of_strings(output.get("counterevidence", {}), "counterevidence", fact_ids)
    alternatives = _mapping_of_strings(output.get("alternative_explanations", {}), "alternative_explanations", fact_ids)
    unresolved = _strings(output.get("unresolved_questions", ()), "unresolved_questions")
    stop = _strings(output.get("stop_conditions", ()), "stop_conditions")
    if default_stop and not stop:
        stop = (default_stop,)
    result: dict[str, Any] = {
        "candidate_ranking": ranking,
        "candidate_scores": scores,
        "supporting_evidence": supporting,
        "counterevidence": counter,
        "alternative_explanations": alternatives,
        "unresolved_questions": unresolved,
        "coverage": output.get("coverage", 0.0),
        "stability": output.get("stability", 0.0),
        "stop_conditions": stop,
    }
    for name in ("coverage", "stability"):
        value_number = result[name]
        if not isinstance(value_number, (int, float)) or isinstance(value_number, bool) or not 0 <= value_number <= 1:
            raise SchemaError(f"theory {name} must be between 0 and 1")
        result[name] = float(value_number)
    if not fact_ids:
        result.update(
            candidate_ranking=(),
            candidate_scores={},
            supporting_evidence={},
            counterevidence={},
            alternative_explanations={},
        )
        if "no_confirmed_facts" not in result["stop_conditions"]:
            result["stop_conditions"] = tuple(result["stop_conditions"]) + ("no_confirmed_facts",)
    return result


def _forbid_relationship_fields(value: Any, path: str = "theory_request") -> None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            if str(key).strip().lower() in _SENSITIVE_CONTEXT_KEYS:
                raise SchemaError(f"theory request contains relationship-layer field at {path}")
            _forbid_relationship_fields(child, f"{path}.{key}")
    elif isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        for index, child in enumerate(value):
            _forbid_relationship_fields(child, f"{path}[{index}]")


def _call_provider(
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
            "input": [
                {"role": "system", "content": system_text(request.get("instruction"))},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "input_text",
                            "text": json.dumps(data_only(request), ensure_ascii=False, sort_keys=True),
                        }
                    ],
                }
            ],
            "store": False,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "socionics_theory_inference",
                    "strict": False,
                    "schema": THEORY_OUTPUT_JSON_SCHEMA,
                }
            },
        }
        if model:
            kwargs["model"] = model
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        return create(**kwargs)
    raise AdapterError("theory provider client is not callable", code="theory_provider_unavailable")


class RegistryTheoryAdapter:
    """Theory adapter backed by the repository's versioned registries.

    With no provider client it returns an explicit insufficient-evidence state.
    A client may supply a type ranking, but it must cite only the confirmed fact
    IDs in the current request and pass the strict output schema.
    """

    def __init__(
        self,
        client: Any | None = None,
        *,
        model: str = "theory-adapter",
        model_version: str | None = None,
        information_rules: InformationTheoryRules | None = None,
        theory_metadata: Any | None = None,
        model_a_registry: Mapping[str, Any] | None = None,
    ) -> None:
        if isinstance(client, Mapping):
            raise SchemaError("a preset ranking mapping is not a theory adapter")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.information_rules = information_rules or InformationTheoryRules()
        self.theory_metadata = theory_metadata or load_theory_metadata()
        self.model_a_registry = dict(model_a_registry or _load_model_a_registry())
        self.version = f"{THEORY_ADAPTER_VERSION}:{self.information_rules.version}:{self.theory_metadata.version}"
        self.digest = _digest(
            {
                "version": self.version,
                "information_rules": self.information_rules.digest,
                "theory_metadata": self.theory_metadata.digest,
                "model_a": self.model_a_registry,
            }
        )
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "RegistryTheoryAdapter":
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError("OpenAI SDK is required for the provider theory adapter", code="provider_sdk_missing") from exc
        api_key = config.api_key()
        if not api_key:
            raise AdapterError("OPENAI_API_KEY is required for the provider theory adapter", code="provider_credentials_missing")
        from .extractor import _bounded_retry_count, _bounded_timeout_seconds
        kwargs: dict[str, Any] = {"api_key": api_key, "max_retries": _bounded_retry_count(),
                                  "timeout": _bounded_timeout_seconds()}
        base_url = config.base_url()
        if base_url:
            kwargs["base_url"] = base_url
        selected_model = config.model(model)
        return cls(build_openai_client(**kwargs), model=selected_model, model_version=selected_model)

    def infer(self, facts: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        if isinstance(facts, (str, bytes, bytearray)) or not isinstance(facts, Sequence):
            raise SchemaError("theory adapter requires a sequence of inference_dict values")
        projections = tuple(_validate_fact_projection(fact) for fact in facts)
        fact_ids = {str(fact["confirmation_id"]) for fact in projections}
        if self.client is None:
            return _validate_output(
                {
                    "unresolved_questions": ["additional confirmed event evidence across another context"],
                    "stop_conditions": ["insufficient_confirmed_evidence"],
                },
                fact_ids=fact_ids,
            )
        request = {
            "contract": THEORY_ADAPTER_VERSION,
            "evidence_semantics": (
                "An empty decision_factors list means no confirmed motive is available. "
                "It is never evidence of absent motivation, avoidance, or personality. "
                "Unknown, declined and not-applicable collection statuses are not evidence."
            ),
            "candidate_labels": list(SOCIONICS_TYPES),
            "output_semantics": (
                "candidate_ranking items and candidate_scores keys must be socionics type codes "
                "from candidate_labels (never information elements or functions such as Fi/Te/Ni/Se). "
                "supporting_evidence, counterevidence, and alternative_explanations keys must also be "
                "those type codes; each key's value is a list of the confirmation_id values of the "
                "facts (from the facts field below) that support, contradict, or offer an alternative "
                "reading for that type. unresolved_questions are short Chinese questions the "
                "interviewer can ask the user next."
            ),
            "facts": [dict(fact) for fact in projections],
            "theory_context": {
                "information_theory": self.information_rules.model_reference(),
                "question_metadata": self.theory_metadata.to_dict(),
                "model_a_structure": self.model_a_registry,
            },
            "output_schema": THEORY_OUTPUT_JSON_SCHEMA,
        }
        _forbid_relationship_fields(request)
        self.requests.append(request)
        # SOCIONICS_THEORY_REASONING_EFFORT was removed (C4): the legacy
        # theory adapter now reads the general default. Resolved outside the
        # try block so an invalid value raises config.ConfigurationError
        # directly instead of being wrapped as a provider error.
        reasoning_effort = config.reasoning_effort()
        try:
            response = _call_provider(
                self.client,
                request,
                model=self.model,
                reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="theory_provider_error") from exc
        # Imported lazily like the other providers; also reads Chat Completions
        # responses (``choices[0].message.content``) produced in ``chat`` mode.
        from .extractor import _extract_response_text

        return _validate_output(_extract_response_text(response), fact_ids=fact_ids)


class DeterministicTheoryAdapter(RegistryTheoryAdapter):
    """Injectable fake theory adapter for deterministic tests and CLI smoke runs."""

    def __init__(
        self,
        responses: Sequence[Mapping[str, Any] | str] | None = None,
        *,
        function: Callable[[Sequence[Mapping[str, Any]]], Mapping[str, Any] | str] | None = None,
        **kwargs: Any,
    ) -> None:
        if kwargs.get("client") is not None:
            raise SchemaError("deterministic theory adapter accepts responses or function, not a provider client")
        super().__init__(client=None, model="fake-theory", model_version="fake-theory.v1", **kwargs)
        self.responses = list(responses or ())
        self.function = function

    def infer(self, facts: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        projections = tuple(_validate_fact_projection(fact) for fact in facts)
        fact_ids = {str(fact["confirmation_id"]) for fact in projections}
        if self.function is not None:
            response = self.function(tuple(dict(fact) for fact in projections))
        elif self.responses:
            response = self.responses.pop(0)
        else:
            response = {
                "unresolved_questions": ["fake adapter has no configured type conclusion"],
                "stop_conditions": ["fake_adapter_insufficient_evidence"],
            }
        return _validate_output(response, fact_ids=fact_ids)


def _load_model_a_registry() -> Mapping[str, Any]:
    path = Path(__file__).resolve().parents[2] / "data" / "rules" / "model-a-structure.v0.1.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError("Model A registry could not be loaded") from exc
    if not isinstance(value, Mapping):
        raise ValidationError("Model A registry must be an object")
    return value


THEORY_OUTPUT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "candidate_ranking": {
            "type": "array",
            "items": {"type": "string", "enum": list(SOCIONICS_TYPES)},
        },
        "candidate_scores": {"type": "object"},
        "supporting_evidence": {"type": "object"},
        "counterevidence": {"type": "object"},
        "alternative_explanations": {"type": "object"},
        "unresolved_questions": {"type": "array", "items": {"type": "string"}},
        "coverage": {"type": "number", "minimum": 0, "maximum": 1},
        "stability": {"type": "number", "minimum": 0, "maximum": 1},
        "stop_conditions": {"type": "array", "items": {"type": "string"}},
    },
    "required": [],
}


__all__ = [
    "DeterministicTheoryAdapter",
    "INFERENCE_FACT_ALLOWLIST",
    "RegistryTheoryAdapter",
    "THEORY_ADAPTER_VERSION",
    "THEORY_OUTPUT_JSON_SCHEMA",
    "TheoryProvider",
]
