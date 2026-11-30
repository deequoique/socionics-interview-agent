"""Decoupled information-element and dimensional evidence registry.

This module owns theory interpretation only.  It does not know candidate
types, Quadra, provider tools, or question-loop state.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .errors import SchemaError, ValidationError

ELEMENTS = ("Ti", "Te", "Fi", "Fe", "Ni", "Ne", "Si", "Se")
DIMENSIONS = ("1D", "2D", "3D", "4D")
STRENGTH_WEIGHTS = {"weak": 1, "moderate": 2, "strong": 3}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class InformationSignal:
    feature_id: str
    strength: str = "moderate"
    source_question_id: str | None = None
    source_answer_id: str | None = None
    signal_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.feature_id, str) or not self.feature_id.strip():
            raise SchemaError("information signal feature_id must not be empty")
        if self.strength not in STRENGTH_WEIGHTS:
            raise SchemaError("information signal strength is invalid")
        for name in ("source_question_id", "source_answer_id", "signal_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise SchemaError(f"information signal {name} must be a non-empty string")

    def to_dict(self) -> dict[str, Any]:
        return {
            "feature_id": self.feature_id,
            "strength": self.strength,
            "source_question_id": self.source_question_id,
            "source_answer_id": self.source_answer_id,
            "signal_id": self.signal_id,
        }


@dataclass(frozen=True, slots=True)
class InformationAssessment:
    registry_version: str
    element_scores: Mapping[str, int]
    dimension_evidence: Mapping[str, Mapping[str, Any]]
    answered_route_count: int
    meaningful_signal_count: int
    low_information_streak: int
    low_information: bool
    recommended_route: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "registry_version": self.registry_version,
            "element_scores": dict(self.element_scores),
            "dimension_evidence": {
                key: dict(value) for key, value in self.dimension_evidence.items()
            },
            "answered_route_count": self.answered_route_count,
            "meaningful_signal_count": self.meaningful_signal_count,
            "low_information_streak": self.low_information_streak,
            "low_information": self.low_information,
            "recommended_route": self.recommended_route,
        }


class InformationTheoryRules:
    """Immutable loader and evaluator for the theory registry."""

    def __init__(self, registry: Mapping[str, Any] | None = None, *, path: str | Path | None = None) -> None:
        if registry is not None and path is not None:
            raise ValueError("provide registry or path, not both")
        if registry is None:
            registry_path = Path(path) if path is not None else self.default_path()
            try:
                registry = json.loads(registry_path.read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise ValidationError("information theory registry is missing") from exc
            except json.JSONDecodeError as exc:
                raise ValidationError("information theory registry is invalid JSON") from exc
        if not isinstance(registry, Mapping):
            raise ValidationError("information theory registry must be an object")
        self._registry = json.loads(_canonical_json(registry))
        self._validate_registry()

    @staticmethod
    def default_path() -> Path:
        return Path(__file__).resolve().parents[1] / "data" / "rules" / "information-theory-rules.v0.1.json"

    @property
    def registry(self) -> Mapping[str, Any]:
        return self._registry

    @property
    def version(self) -> str:
        return str(self._registry["version"])

    @property
    def digest(self) -> str:
        return hashlib.sha256(_canonical_json(self._registry).encode("utf-8")).hexdigest()

    def _validate_registry(self) -> None:
        if self._registry.get("registry_id") != "information-theory-rules":
            raise ValidationError("unexpected information theory registry id")
        if set(self._registry.get("elements", {})) != set(ELEMENTS):
            raise ValidationError("information theory elements are incomplete")
        if set(self._registry.get("dimensions", {})) != set(DIMENSIONS):
            raise ValidationError("information theory dimensions are incomplete")
        features = self._registry.get("observable_features")
        if not isinstance(features, Sequence) or isinstance(features, (str, bytes)) or not features:
            raise ValidationError("information theory observable features are required")
        seen: set[str] = set()
        for feature in features:
            if not isinstance(feature, Mapping) or not isinstance(feature.get("feature_id"), str):
                raise ValidationError("information theory feature is invalid")
            if feature["feature_id"] in seen or not set(feature.get("elements", ())) <= set(ELEMENTS):
                raise ValidationError("information theory feature mapping is invalid")
            if feature.get("dimension_observation") != "requires_question_context_and_followup":
                raise ValidationError("information theory dimension observation policy is invalid")
            seen.add(feature["feature_id"])

    def feature_definition(self, feature_id: str) -> Mapping[str, Any] | None:
        return next((item for item in self._registry["observable_features"] if item.get("feature_id") == feature_id), None)

    def model_reference(self) -> dict[str, Any]:
        """Return the bounded theory reference safe to include in a model request."""

        return {
            "elements": {
                element: self._registry["elements"][element]["description"]
                for element in ELEMENTS
            },
            "dimensions": {
                dimension: self._registry["dimensions"][dimension]["description"]
                for dimension in DIMENSIONS
            },
            "observable_features": [
                {
                    "feature_id": feature["feature_id"],
                    "description": feature["description"],
                }
                for feature in self._registry["observable_features"]
            ],
            "constraints": list(self._registry["constraints"]),
        }

    def signal(self, feature_id: str, *, strength: str = "moderate", source_question_id: str | None = None, source_answer_id: str | None = None, signal_id: str | None = None) -> InformationSignal:
        if self.feature_definition(feature_id) is None:
            raise ValidationError(f"unknown information feature: {feature_id}")
        return InformationSignal(feature_id, strength, source_question_id, source_answer_id, signal_id)

    def assess(self, signals: Iterable[InformationSignal | Mapping[str, Any]], *, answered_routes: Iterable[str] = (), low_information_streak: int = 0) -> InformationAssessment:
        normalized = tuple(signal if isinstance(signal, InformationSignal) else InformationSignal(**{k: signal.get(k) for k in ("feature_id", "strength", "source_question_id", "source_answer_id", "signal_id")}) for signal in signals)
        scores = {element: 0 for element in ELEMENTS}
        dimension_evidence: dict[str, dict[str, Any]] = {}
        meaningful = 0
        for signal in normalized:
            definition = self.feature_definition(signal.feature_id)
            if definition is None:
                continue
            weight = STRENGTH_WEIGHTS[signal.strength]
            meaningful += 1
            for element in definition["elements"]:
                scores[element] += weight
                dimension_evidence.setdefault(element, {
                    "status": "unassessed",
                    "reason": "requires_question_context_and_followup",
                })
        routes = tuple(dict.fromkeys(str(route) for route in answered_routes))
        threshold = int(self._registry["adaptive_routing"]["low_information_after_consecutive_answers"])
        low = low_information_streak >= threshold
        recommended = None
        if low:
            for route in self._registry["adaptive_routing"]["switch_order"]:
                if route not in routes:
                    recommended = route
                    break
        return InformationAssessment(self.version, scores, dimension_evidence, len(routes), meaningful, low_information_streak, low, recommended)


__all__ = ["DIMENSIONS", "ELEMENTS", "InformationAssessment", "InformationSignal", "InformationTheoryRules"]
