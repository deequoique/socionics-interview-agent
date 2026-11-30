"""Bayesian shadow posterior over the 16 Socionics types.

See ``.trellis/tasks/09-20-bayes-shadow-posterior/design.md`` SS1-SS3 for the
frozen contract this module implements. This is a **shadow-only** layer:
``sufficiency.gate``, ``convergence.decide``/``select_probe``, and
``orchestrator._plan_and_render`` never import this module (see the
import-graph test in ``tests/test_shadow_posterior.py``); nothing here
changes what is asked or when the interview concludes.

Pure and deterministic given its inputs: no I/O beyond ``ConfusionModel.load``
(a one-time JSON read cached at the module level, mirroring
``socionics_agent.model_a.load_registry``), no randomness.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from .. import model_a
from ..constants import SOCIONICS_TYPES
from ..errors import SchemaError, ValidationError
from ..theory_vocab import ATTITUDES, DIMENSION_MARKERS, POSITIONS
from .observations import ElementObservation, SubstitutionHint

__all__ = [
    "BayesParams",
    "ConfusionModel",
    "Posterior",
    "SHADOW_POSTERIOR_HISTORY_LIMIT",
    "position_block_and_level",
    "posterior",
]

# Cap on ``InterviewState.shadow_posterior_history`` (design SS3): only the
# most recent snapshots are kept, oldest dropped first. Lives here (rather
# than duplicated in ``models.py``/``orchestrator.py``) since it is purely a
# shadow-layer concern.
SHADOW_POSTERIOR_HISTORY_LIMIT = 20

_DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "rules" / "bayes-confusion.v0.1.json"

_BLOCKS: tuple[str, ...] = ("ego", "super_ego", "super_id", "id")
_LEVELS: tuple[str, ...] = ("1D", "2D", "3D", "4D")

# Position (Model A leading..demonstrative) -> Model A block. Positions 1-2
# are Ego, 3-4 Super-Ego, 5-6 Super-Id, 7-8 Id (design SS1).
_BLOCK_BY_POSITION: Mapping[str, str] = {
    "leading": "ego",
    "creative": "ego",
    "role": "super_ego",
    "vulnerable": "super_ego",
    "suggestive": "super_id",
    "mobilising": "super_id",
    "ignoring": "id",
    "demonstrative": "id",
}

_CACHE_BY_PATH: dict[Path, "ConfusionModel"] = {}


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _positive_number(raw: Any, *, label: str) -> float:
    if not isinstance(raw, (int, float)) or isinstance(raw, bool) or raw <= 0:
        raise SchemaError(f"{label} must be a positive number")
    return float(raw)


def _normalize_row(raw: Any, keys: Sequence[str], *, label: str) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        raise SchemaError(f"{label} must be an object")
    counts = {key: _positive_number(raw.get(key), label=f"{label}.{key}") for key in keys}
    total = sum(counts.values())
    return {key: value / total for key, value in counts.items()}


@dataclass(frozen=True, slots=True)
class ConfusionModel:
    """A loaded, validated Dirichlet-mean confusion model (design SS1)."""

    version: str
    status: str
    tau: float
    reflective_weight: float
    questionnaire_weight: float
    substitution_weight: float
    attitude_given_block: Mapping[str, Mapping[str, float]]
    dimension_given_level: Mapping[str, Mapping[str, float]]
    hint_given_block: Mapping[str, float]
    digest: str

    @classmethod
    def load(cls, path: str | Path | None = None) -> "ConfusionModel":
        resolved = Path(path) if path is not None else _DEFAULT_PATH
        if path is None and resolved in _CACHE_BY_PATH:
            return _CACHE_BY_PATH[resolved]
        try:
            raw_text = resolved.read_text(encoding="utf-8")
            raw = json.loads(raw_text)
        except (OSError, json.JSONDecodeError) as exc:
            raise ValidationError("Bayes confusion model could not be loaded") from exc
        if not isinstance(raw, Mapping):
            raise SchemaError("bayes confusion model must be an object")

        attitude_raw = raw.get("attitude_given_block")
        dimension_raw = raw.get("dimension_given_level")
        hint_raw = raw.get("hint_given_block")
        if not isinstance(attitude_raw, Mapping) or set(attitude_raw) != set(_BLOCKS):
            raise SchemaError("attitude_given_block must define exactly the 4 Model A blocks")
        if not isinstance(dimension_raw, Mapping) or set(dimension_raw) != set(_LEVELS):
            raise SchemaError("dimension_given_level must define exactly the 4 dimension levels")
        if not isinstance(hint_raw, Mapping) or (set(hint_raw) - {"rationale"}) != set(_BLOCKS):
            raise SchemaError("hint_given_block must define exactly the 4 Model A blocks")

        attitude_given_block = {
            block: _normalize_row(row, ATTITUDES, label=f"attitude_given_block.{block}")
            for block, row in attitude_raw.items()
        }
        dimension_given_level = {
            level: _normalize_row(row, DIMENSION_MARKERS, label=f"dimension_given_level.{level}")
            for level, row in dimension_raw.items()
        }
        hint_given_block = _normalize_row(hint_raw, _BLOCKS, label="hint_given_block")

        model = cls(
            version=str(raw.get("version", "0")),
            status=str(raw.get("status", "unknown")),
            tau=_positive_number(raw.get("tau"), label="tau"),
            reflective_weight=_positive_number(raw.get("reflective_weight"), label="reflective_weight"),
            questionnaire_weight=_positive_number(raw.get("questionnaire_weight"), label="questionnaire_weight"),
            substitution_weight=_positive_number(raw.get("substitution_weight"), label="substitution_weight"),
            attitude_given_block=attitude_given_block,
            dimension_given_level=dimension_given_level,
            hint_given_block=hint_given_block,
            digest=hashlib.sha256(
                json.dumps(raw, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            ).hexdigest(),
        )
        if path is None:
            _CACHE_BY_PATH[resolved] = model
        return model


@dataclass(frozen=True, slots=True)
class BayesParams:
    """Tuning knobs for :func:`posterior`; ``None`` fields fall back to ``confusion``'s own value.

    ``enabled`` is the orchestrator-level kill switch (design SS5): when
    ``False`` the coordinator skips recomputation entirely rather than
    calling :func:`posterior` at all -- this dataclass never inspects it
    itself.
    """

    confusion: ConfusionModel = field(default_factory=ConfusionModel.load)
    tau: float | None = None
    reflective_weight: float | None = None
    questionnaire_weight: float | None = None
    substitution_weight: float | None = None
    enabled: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.confusion, ConfusionModel):
            raise SchemaError("BayesParams.confusion must be a ConfusionModel")
        for name in ("tau", "reflective_weight", "questionnaire_weight", "substitution_weight"):
            value = getattr(self, name)
            if value is not None:
                _positive_number(value, label=f"BayesParams.{name}")

    @property
    def effective_tau(self) -> float:
        return self.confusion.tau if self.tau is None else self.tau

    @property
    def effective_reflective_weight(self) -> float:
        return self.confusion.reflective_weight if self.reflective_weight is None else self.reflective_weight

    @property
    def effective_questionnaire_weight(self) -> float:
        return (
            self.confusion.questionnaire_weight
            if self.questionnaire_weight is None
            else self.questionnaire_weight
        )

    @property
    def effective_substitution_weight(self) -> float:
        return self.confusion.substitution_weight if self.substitution_weight is None else self.substitution_weight

    def digest(self) -> str:
        """Stable digest of the effective params, for the shadow snapshot's ``params_digest``."""

        payload = {
            "confusion_digest": self.confusion.digest,
            "tau": self.effective_tau,
            "reflective_weight": self.effective_reflective_weight,
            "questionnaire_weight": self.effective_questionnaire_weight,
            "substitution_weight": self.effective_substitution_weight,
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class Posterior:
    """One computed shadow posterior. Never stored as-is (design SS3 keeps the state snapshot lean)."""

    probabilities: Mapping[str, float]
    entropy: float
    top3: tuple[tuple[str, float], ...]
    margin: float
    per_observation_log_likelihoods: tuple[Mapping[str, Any], ...]
    params_digest: str
    n_observations: int

    def to_dict(self, *, round_digits: int = 4) -> dict[str, Any]:
        return {
            "probabilities": {t: round(p, round_digits) for t, p in self.probabilities.items()},
            "entropy": round(self.entropy, round_digits),
            "top3": [{"type": t, "probability": round(p, round_digits)} for t, p in self.top3],
            "margin": round(self.margin, round_digits),
            "n_observations": self.n_observations,
            "params_digest": self.params_digest,
        }


def _position_index(position: str) -> int:
    return POSITIONS.index(position) + 1


def position_block_and_level(type_code: str, element: str, registry: Any = model_a) -> tuple[str, str]:
    """The confusion-model ``(block, level)`` a given (type, element) pair maps to.

    Shared by :func:`posterior` and offline calibration tooling
    (``scripts/bayes_calibrate.py``, PRD R6) so the position->block/level
    mapping is defined in exactly one place.
    """

    position = registry.position_of(type_code, element)
    block = _BLOCK_BY_POSITION[position]
    level = registry.load_registry().position_dimensions[str(_position_index(position))]["dimension"]
    return block, level


def posterior(
    observations: Sequence[ElementObservation],
    hints: Sequence[SubstitutionHint],
    params: BayesParams,
    registry: Any = model_a,
) -> Posterior:
    """Compute the tempered posterior over the 16 types (design SS1).

    ``observations``/``hints`` are duck-typed (only ``.element``,
    ``.attitude``, ``.dimension_marker``, ``.confidence``, ``.source_kind``,
    ``.observation_id`` on observations; ``.element`` on hints), so this
    stays unit-testable with plain fixtures. ``registry`` defaults to the
    frozen ``socionics_agent.model_a`` module.
    """

    if not isinstance(params, BayesParams):
        raise SchemaError("bayes.posterior params must be a BayesParams")
    confusion = params.confusion
    types = SOCIONICS_TYPES
    dims_by_index = registry.load_registry().position_dimensions

    log_scores: dict[str, float] = dict.fromkeys(types, 0.0)  # uniform prior; a shared additive constant
    per_observation: list[dict[str, Any]] = []

    for observation in observations:
        source_weight = (
            params.effective_reflective_weight
            if observation.source_kind == "reflective_probe"
            else params.effective_questionnaire_weight
        )
        weight = params.effective_tau * source_weight * _clamp(observation.confidence, 0.3, 1.0)
        row: dict[str, float] = {}
        for type_code in types:
            position = registry.position_of(type_code, observation.element)
            block = _BLOCK_BY_POSITION[position]
            level = dims_by_index[str(_position_index(position))]["dimension"]
            p_attitude = confusion.attitude_given_block[block][observation.attitude]
            p_dimension = confusion.dimension_given_level[level][observation.dimension_marker]
            log_likelihood = math.log(p_attitude) + math.log(p_dimension)
            log_scores[type_code] += weight * log_likelihood
            row[type_code] = round(log_likelihood, 4)
        per_observation.append({"observation_id": observation.observation_id, "log_likelihoods": row})

    for hint in hints:
        for type_code in types:
            position = registry.position_of(type_code, hint.element)
            block = _BLOCK_BY_POSITION[position]
            p_hint = confusion.hint_given_block[block]
            log_scores[type_code] += params.effective_substitution_weight * math.log(p_hint)

    max_log = max(log_scores.values())
    exp_scores = {t: math.exp(v - max_log) for t, v in log_scores.items()}
    total = sum(exp_scores.values())
    probabilities = {t: v / total for t, v in exp_scores.items()}

    ranked = sorted(probabilities.items(), key=lambda kv: (-kv[1], kv[0]))
    top3 = tuple(ranked[:3])
    margin = ranked[0][1] - ranked[1][1]
    entropy = -sum(p * math.log2(p) for p in probabilities.values() if p > 0)

    return Posterior(
        probabilities=probabilities,
        entropy=entropy,
        top3=top3,
        margin=margin,
        per_observation_log_likelihoods=tuple(per_observation),
        params_digest=params.digest(),
        n_observations=len(observations),
    )
