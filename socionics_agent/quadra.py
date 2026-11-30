"""Versioned Quadra language-signal mechanism.

The mechanism is deliberately separate from score application.  It turns
answer-grounded, model-produced language signals into a qualitative Quadra
ranking and a cross-layer consistency check.  It never writes candidate
scores or a final type label.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .constants import SOCIONICS_TYPES
from .errors import SchemaError, ValidationError


QUADRAS: tuple[str, ...] = ("Alpha", "Beta", "Gamma", "Delta")
_POLARITIES = frozenset({"positive", "negative", "mixed", "unknown"})
_STRENGTH_WEIGHTS = {"weak": 1, "moderate": 2, "strong": 3}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class QuadraSignal:
    """One answer-grounded signal on a registered Quadra axis."""

    axis_id: str
    polarity: str
    strength: str = "moderate"
    source_question_id: str | None = None
    source_answer_id: str | None = None
    signal_id: str | None = None
    feature_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.axis_id, str) or not self.axis_id.strip():
            raise SchemaError("quadra signal axis_id must not be empty")
        if self.polarity not in _POLARITIES:
            raise SchemaError("quadra signal polarity is invalid")
        if self.strength not in _STRENGTH_WEIGHTS:
            raise SchemaError("quadra signal strength is invalid")
        for name in ("source_question_id", "source_answer_id", "signal_id", "feature_id"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise SchemaError(f"quadra signal {name} must be a non-empty string")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "QuadraSignal":
        if not isinstance(value, Mapping):
            raise SchemaError("quadra signal must be an object")
        return cls(
            axis_id=value.get("axis_id"),
            polarity=value.get("polarity", value.get("effect", "unknown")),
            strength=value.get("strength", "moderate"),
            source_question_id=value.get("source_question_id", value.get("question_id")),
            source_answer_id=value.get("source_answer_id", value.get("answer_id")),
            signal_id=value.get("signal_id"),
            feature_id=value.get("feature_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "axis_id": self.axis_id,
            "polarity": self.polarity,
            "strength": self.strength,
            "source_question_id": self.source_question_id,
            "source_answer_id": self.source_answer_id,
            "signal_id": self.signal_id,
            "feature_id": self.feature_id,
        }


@dataclass(frozen=True, slots=True)
class QuadraAssessment:
    """Qualitative result of combining registered Quadra signals."""

    registry_version: str
    ranking: tuple[str, ...]
    confidence: str
    status: str
    top_quadra: str | None
    candidate_quadra: str | None
    consistent: bool | None
    used_signal_count: int
    used_axis_count: int
    source_question_count: int
    conflict_reasons: tuple[str, ...] = ()
    gate_eligible: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "registry_version": self.registry_version,
            "ranking": list(self.ranking),
            "confidence": self.confidence,
            "status": self.status,
            "top_quadra": self.top_quadra,
            "candidate_quadra": self.candidate_quadra,
            "consistent": self.consistent,
            "used_signal_count": self.used_signal_count,
            "used_axis_count": self.used_axis_count,
            "source_question_count": self.source_question_count,
            "gate_eligible": self.gate_eligible,
            "conflict_reasons": list(self.conflict_reasons),
        }


class QuadraRules:
    """Load and apply one immutable Quadra language registry."""

    def __init__(self, registry: Mapping[str, Any] | None = None, *, path: str | Path | None = None) -> None:
        if registry is not None and path is not None:
            raise ValueError("provide registry or path, not both")
        if registry is None:
            registry_path = Path(path) if path is not None else self.default_path()
            try:
                registry = json.loads(registry_path.read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise ValidationError("Quadra rules registry is missing") from exc
            except json.JSONDecodeError as exc:
                raise ValidationError("Quadra rules registry is invalid JSON") from exc
        if not isinstance(registry, Mapping):
            raise ValidationError("Quadra rules registry must be an object")
        self._registry = json.loads(_canonical_json(registry))
        self._validate_registry()

    @staticmethod
    def default_path() -> Path:
        return Path(__file__).resolve().parents[1] / "data" / "rules" / "quadra-language-rules.v0.1.json"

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
        if self._registry.get("registry_id") != "quadra-language-rules":
            raise ValidationError("unexpected Quadra registry id")
        if not isinstance(self._registry.get("version"), str):
            raise ValidationError("Quadra registry version is required")
        axes = self._registry.get("axes")
        if not isinstance(axes, Sequence) or isinstance(axes, (str, bytes)):
            raise ValidationError("Quadra registry axes are required")
        axis_ids = {item.get("axis_id") for item in axes if isinstance(item, Mapping)}
        if not axis_ids or any(not isinstance(axis_id, str) for axis_id in axis_ids):
            raise ValidationError("Quadra registry axes are invalid")
        features = self._registry.get("observable_features")
        if not isinstance(features, Sequence) or isinstance(features, (str, bytes)) or not features:
            raise ValidationError("Quadra registry observable features are required")
        feature_ids: set[str] = set()
        for feature in features:
            if not isinstance(feature, Mapping):
                raise ValidationError("Quadra registry observable features are invalid")
            feature_id = feature.get("feature_id")
            if not isinstance(feature_id, str) or not feature_id.strip() or feature_id in feature_ids:
                raise ValidationError("Quadra registry observable feature IDs are invalid")
            if feature.get("axis_id") not in axis_ids or feature.get("polarity") not in {"positive", "negative"}:
                raise ValidationError("Quadra registry observable feature mapping is invalid")
            feature_ids.add(feature_id)
        profiles = self._registry.get("quadras")
        if not isinstance(profiles, Mapping) or set(profiles) != set(QUADRAS):
            raise ValidationError("Quadra registry must define Alpha, Beta, Gamma, and Delta")
        membership = self._registry.get("type_membership")
        if not isinstance(membership, Mapping) or set(membership) != set(QUADRAS):
            raise ValidationError("Quadra registry type membership is incomplete")
        flattened: list[str] = []
        for quadra in QUADRAS:
            members = membership.get(quadra)
            if not isinstance(members, Sequence) or isinstance(members, (str, bytes)):
                raise ValidationError("Quadra registry type membership must be lists")
            flattened.extend(str(item) for item in members)
        if set(flattened) != set(SOCIONICS_TYPES) or len(flattened) != len(set(flattened)):
            raise ValidationError("Quadra registry must map each of the 16 types exactly once")

    def quadra_for_type(self, candidate_type: str) -> str | None:
        for quadra in QUADRAS:
            if candidate_type in self._registry["type_membership"][quadra]:
                return quadra
        return None

    def feature_definition(self, feature_id: str) -> Mapping[str, Any] | None:
        """Return the registered runtime mapping for one observable feature."""

        for feature in self._registry["observable_features"]:
            if feature.get("feature_id") == feature_id:
                return feature
        return None

    def signal_for_feature(
        self,
        feature_id: str,
        *,
        strength: str = "moderate",
        source_question_id: str | None = None,
        source_answer_id: str | None = None,
        signal_id: str | None = None,
    ) -> QuadraSignal:
        """Map a model-visible feature ID to an internal Quadra signal."""

        definition = self.feature_definition(feature_id)
        if definition is None:
            raise ValidationError(f"unknown observable Quadra feature: {feature_id}")
        return QuadraSignal(
            axis_id=str(definition["axis_id"]),
            polarity=str(definition["polarity"]),
            strength=strength,
            source_question_id=source_question_id,
            source_answer_id=source_answer_id,
            signal_id=signal_id,
            feature_id=feature_id,
        )

    def evaluate(
        self,
        signals: Iterable[QuadraSignal | Mapping[str, Any]],
        *,
        candidate_ranking: Sequence[str] = (),
    ) -> QuadraAssessment:
        normalized = tuple(
            signal if isinstance(signal, QuadraSignal) else QuadraSignal.from_dict(signal)
            for signal in signals
        )
        axis_profiles = {
            item["axis_id"]: (item["positive"], item["negative"])
            for item in self._registry["axes"]
        }
        votes = {quadra: 0 for quadra in QUADRAS}
        used: list[QuadraSignal] = []
        conflicts: list[str] = []
        axis_polarities: dict[str, set[str]] = {}
        for signal in normalized:
            profile = axis_profiles.get(signal.axis_id)
            if profile is None:
                conflicts.append(f"unregistered_axis:{signal.axis_id}")
                continue
            if signal.polarity == "mixed":
                conflicts.append(f"mixed_axis:{signal.axis_id}")
                continue
            if signal.polarity == "unknown":
                continue
            axis_polarities.setdefault(signal.axis_id, set()).add(signal.polarity)
            target = profile[0] if signal.polarity == "positive" else profile[1]
            weight = _STRENGTH_WEIGHTS[signal.strength]
            for quadra in QUADRAS:
                if self._registry["quadras"][quadra]["axis_profile"].get(signal.axis_id) == target:
                    votes[quadra] += weight
            used.append(signal)

        for axis_id, polarities in axis_polarities.items():
            if polarities == {"positive", "negative"}:
                conflicts.append(f"opposed_axis_evidence:{axis_id}")

        ranking = tuple(sorted(QUADRAS, key=lambda quadra: (-votes[quadra], QUADRAS.index(quadra))))
        top = None
        if used and votes[ranking[0]] > 0:
            if len(ranking) == 1 or votes[ranking[0]] > votes[ranking[1]]:
                top = ranking[0]
        used_axes = {signal.axis_id for signal in used}
        source_questions = {
            signal.source_question_id for signal in used if signal.source_question_id is not None
        }
        if not used:
            confidence = "low"
            status = "insufficient_evidence"
        elif len(used_axes) < 2 or len(source_questions) < 2:
            confidence = "low"
            status = "provisional"
        elif len(used_axes) >= 3 and len(source_questions) >= 3:
            confidence = "high"
            status = "provisional"
        else:
            confidence = "medium"
            status = "provisional"
        if conflicts and confidence == "high":
            confidence = "medium"
        if used and conflicts:
            status = "conflict"

        candidate_quadra = None
        consistent: bool | None = None
        if candidate_ranking:
            candidate = candidate_ranking[0]
            if candidate not in SOCIONICS_TYPES:
                raise ValidationError("candidate ranking contains an unknown type")
            candidate_quadra = self.quadra_for_type(candidate)
            if top is not None and confidence != "low":
                consistent = candidate_quadra == top
                if not consistent:
                    status = "conflict"
                    conflicts.append("top_type_quadra_disagrees_with_language_quadra")

        # Conflicting observations are diagnostic evidence, not an automatic
        # stop blocker.  Only a cross-layer mismatch (type Quadra != language
        # Quadra), insufficient evidence, or low confidence makes the gate
        # ineligible.  ``status`` remains ``conflict`` for auditability.
        gate_eligible = bool(
            top is not None
            and candidate_quadra is not None
            and consistent is True
            and confidence != "low"
            and len(used_axes) >= 3
            and len(source_questions) >= 3
        )
        if top is not None and confidence == "high" and consistent is True and not conflicts:
            status = "consistent"
        return QuadraAssessment(
            registry_version=self.version,
            ranking=ranking,
            confidence=confidence,
            status=status,
            top_quadra=top,
            candidate_quadra=candidate_quadra,
            consistent=consistent,
            used_signal_count=len(used),
            used_axis_count=len(used_axes),
            source_question_count=len(source_questions),
            gate_eligible=gate_eligible,
            conflict_reasons=tuple(dict.fromkeys(conflicts)),
        )


__all__ = ["QUADRAS", "QuadraAssessment", "QuadraRules", "QuadraSignal"]
