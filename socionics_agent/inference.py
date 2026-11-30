"""Confirmed-fact-only inference and structured question planning.

This module owns the boundary between verified facts and future personality
inference.  It intentionally has no access to dialogue text, relationship
state, auxiliary signals, or :class:`~socionics_agent.facts.FactCandidate`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
import hashlib
import json
from types import MappingProxyType
from typing import Any, Protocol

from .constants import SOCIONICS_TYPES
from .errors import FactGateError, SchemaError, ValidationError
from .facts import ConfirmedFacts, QuestionIntent


INFERENCE_SCHEMA_VERSION = "inference.v1"
_INFERENCE_OUTPUT_KEYS = frozenset(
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


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise SchemaError("inference value must be JSON-compatible") from exc


def _identifier(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"{field_name} must be a non-empty string")
    return value.strip()


def _strings(value: Any, field_name: str) -> tuple[str, ...]:
    if value is None or isinstance(value, (str, bytes, bytearray)):
        raise SchemaError(f"{field_name} must be a list of strings")
    try:
        values = tuple(value)
    except TypeError as exc:
        raise SchemaError(f"{field_name} must be a list of strings") from exc
    if any(not isinstance(item, str) or not item.strip() for item in values):
        raise SchemaError(f"{field_name} must contain non-empty strings")
    return tuple(item.strip() for item in values)


def _mapping_of_strings(value: Any, field_name: str) -> Mapping[str, tuple[str, ...]]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SchemaError(f"{field_name} must be an object")
    result: dict[str, tuple[str, ...]] = {}
    for key, child in value.items():
        result[_identifier(key, f"{field_name}.key")] = _strings(child, f"{field_name}.{key}")
    return MappingProxyType(result)


_EVIDENCE_GROUP_KEYS = frozenset({"confirmed_facts", "facts"})


def _validate_supporting_evidence(
    value: Any,
    field_name: str,
    fact_ids: set[str],
) -> Mapping[str, tuple[str, ...]]:
    """Validate claim-to-fact references used to support a ranking or score."""

    mapping = _mapping_of_strings(value, field_name)
    for key, references in mapping.items():
        if key not in SOCIONICS_TYPES and key not in _EVIDENCE_GROUP_KEYS:
            raise SchemaError(f"{field_name} contains an unknown candidate key")
        if any(reference not in fact_ids for reference in references):
            raise ValidationError(f"{field_name} contains an unknown confirmed fact reference")
    return mapping


def _validate_fact_evidence(
    value: Any,
    field_name: str,
    fact_ids: set[str],
) -> Mapping[str, tuple[str, ...]]:
    """Validate fact- or claim-keyed counterevidence annotations.

    Fact-keyed entries retain descriptive text from the confirmed fact.  A
    theory-produced claim-keyed entry must instead contain current fact IDs.
    """

    mapping = _mapping_of_strings(value, field_name)
    for key, references in mapping.items():
        if key in fact_ids:
            continue
        if key not in SOCIONICS_TYPES and key not in _EVIDENCE_GROUP_KEYS:
            raise SchemaError(f"{field_name} contains an unknown evidence key")
        if any(reference not in fact_ids for reference in references):
            raise ValidationError(f"{field_name} contains an unknown confirmed fact reference")
    return mapping


def _require_claim_support(
    ranking: Sequence[str],
    scores: Mapping[str, float],
    supporting: Mapping[str, tuple[str, ...]],
) -> None:
    for candidate_type in set(ranking) | set(scores):
        references = supporting.get(candidate_type, ())
        if not references:
            raise FactGateError(
                f"inference claim {candidate_type} requires supporting current confirmation_id"
            )


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _freeze_json_value(value: Any, path: str = "rules.config") -> Any:
    """Freeze a JSON-compatible rule configuration before it is retained."""

    if isinstance(value, Mapping):
        frozen: dict[str, Any] = {}
        for key, child in value.items():
            if not isinstance(key, str) or not key.strip():
                raise SchemaError(f"{path} keys must be non-empty strings")
            frozen[key] = _freeze_json_value(child, f"{path}.{key}")
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json_value(child, f"{path}[]") for child in value)
    if isinstance(value, (set, frozenset)):
        raise SchemaError(f"{path} must be JSON-compatible")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise SchemaError(f"{path} must be JSON-compatible")


def _thaw_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json_value(child) for key, child in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json_value(child) for child in value]
    return value


@dataclass(frozen=True, slots=True)
class TheoryRulesIdentity:
    """Immutable, content-addressed identity for a theory rule configuration."""

    version: str
    config: Mapping[str, Any] = field(default_factory=dict)
    digest: str = field(init=False)
    _canonical_config: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        version = _identifier(self.version, "theory_rules_identity.version")
        if not isinstance(self.config, Mapping):
            raise SchemaError("theory_rules_identity.config must be an object")
        canonical = _canonical_json(self.config)
        frozen = _freeze_json_value(self.config)
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "config", frozen)
        object.__setattr__(self, "_canonical_config", canonical)
        object.__setattr__(
            self,
            "digest",
            _digest({"version": version, "config": json.loads(canonical)}),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "config": _thaw_json_value(self.config),
            "digest": self.digest,
        }


@dataclass(frozen=True, slots=True)
class InferenceState:
    """Reproducible inference snapshot with fact provenance only."""

    snapshot_id: str
    confirmed_fact_ids: tuple[str, ...]
    confirmed_fact_versions: Mapping[str, int]
    fact_ledger_version: int
    theory_rules_version: str
    theory_rules_digest: str
    fact_ledger_digest: str = ""
    candidate_ranking: tuple[str, ...] = ()
    candidate_scores: Mapping[str, float] = field(default_factory=dict)
    supporting_evidence: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    counterevidence: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    alternative_explanations: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    unresolved_questions: tuple[str, ...] = ()
    coverage: float = 0.0
    stability: float = 0.0
    stop_conditions: tuple[str, ...] = ()
    recomputed_from_snapshot_id: str | None = None

    def __post_init__(self) -> None:
        _identifier(self.snapshot_id, "inference_state.snapshot_id")
        object.__setattr__(self, "confirmed_fact_ids", _unique_strings(self.confirmed_fact_ids, "confirmed_fact_ids"))
        if not isinstance(self.confirmed_fact_versions, Mapping):
            raise SchemaError("inference_state.confirmed_fact_versions must be an object")
        versions: dict[str, int] = {}
        for key, value in self.confirmed_fact_versions.items():
            fact_id = _identifier(key, "confirmed_fact_versions.key")
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise SchemaError("confirmed fact versions must be positive integers")
            versions[fact_id] = value
        object.__setattr__(self, "confirmed_fact_versions", MappingProxyType(versions))
        if set(versions) != set(self.confirmed_fact_ids):
            raise ValidationError("confirmed fact IDs and versions must align")
        if not isinstance(self.fact_ledger_version, int) or isinstance(self.fact_ledger_version, bool) or self.fact_ledger_version < 0:
            raise SchemaError("inference_state.fact_ledger_version must be non-negative")
        _identifier(self.theory_rules_version, "theory_rules_version")
        _identifier(self.theory_rules_digest, "theory_rules_digest")
        if self.fact_ledger_digest:
            _identifier(self.fact_ledger_digest, "fact_ledger_digest")
        else:
            object.__setattr__(
                self,
                "fact_ledger_digest",
                _digest(
                    {
                        "confirmed_fact_ids": self.confirmed_fact_ids,
                        "confirmed_fact_versions": dict(self.confirmed_fact_versions),
                    }
                ),
            )
        ranking = tuple(self.candidate_ranking)
        if any(not isinstance(item, str) or item not in SOCIONICS_TYPES for item in ranking):
            raise SchemaError("inference_state.candidate_ranking contains an unknown type")
        if len(ranking) != len(set(ranking)):
            raise ValidationError("inference_state.candidate_ranking contains duplicates")
        object.__setattr__(self, "candidate_ranking", ranking)
        if not isinstance(self.candidate_scores, Mapping):
            raise SchemaError("inference_state.candidate_scores must be an object")
        scores: dict[str, float] = {}
        for key, value in self.candidate_scores.items():
            if key not in SOCIONICS_TYPES:
                raise SchemaError("inference_state.candidate_scores contains an unknown type")
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise SchemaError("inference candidate scores must be numeric")
            scores[_identifier(key, "candidate_scores.key")] = float(value)
        object.__setattr__(self, "candidate_scores", MappingProxyType(scores))
        fact_ids = set(self.confirmed_fact_ids)
        object.__setattr__(
            self,
            "supporting_evidence",
            _validate_supporting_evidence(self.supporting_evidence, "supporting_evidence", fact_ids),
        )
        for name in ("counterevidence", "alternative_explanations"):
            object.__setattr__(
                self,
                name,
                _validate_fact_evidence(getattr(self, name), name, fact_ids),
            )
        _require_claim_support(self.candidate_ranking, self.candidate_scores, self.supporting_evidence)
        object.__setattr__(self, "unresolved_questions", _strings(self.unresolved_questions, "unresolved_questions"))
        for name in ("coverage", "stability"):
            value = getattr(self, name)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 <= value <= 1:
                raise SchemaError(f"inference_state.{name} must be between 0 and 1")
        object.__setattr__(self, "stop_conditions", _strings(self.stop_conditions, "stop_conditions"))
        if self.recomputed_from_snapshot_id is not None:
            _identifier(self.recomputed_from_snapshot_id, "recomputed_from_snapshot_id")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "InferenceState":
        if not isinstance(value, Mapping):
            raise SchemaError("inference_state must be an object")
        if value.get("schema_version") != INFERENCE_SCHEMA_VERSION:
            raise SchemaError("unsupported inference_state schema_version")
        return cls(
            snapshot_id=value.get("snapshot_id"),
            confirmed_fact_ids=tuple(value.get("confirmed_fact_ids", ())),
            confirmed_fact_versions=dict(value.get("confirmed_fact_versions", {})),
            fact_ledger_version=value.get("fact_ledger_version", 0),
            theory_rules_version=value.get("theory_rules_version"),
            theory_rules_digest=value.get("theory_rules_digest"),
            fact_ledger_digest=value.get("fact_ledger_digest", ""),
            candidate_ranking=tuple(value.get("candidate_ranking", ())),
            candidate_scores=dict(value.get("candidate_scores", {})),
            supporting_evidence=dict(value.get("supporting_evidence", {})),
            counterevidence=dict(value.get("counterevidence", {})),
            alternative_explanations=dict(value.get("alternative_explanations", {})),
            unresolved_questions=tuple(value.get("unresolved_questions", ())),
            coverage=value.get("coverage", 0.0),
            stability=value.get("stability", 0.0),
            stop_conditions=tuple(value.get("stop_conditions", ())),
            recomputed_from_snapshot_id=value.get("recomputed_from_snapshot_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": INFERENCE_SCHEMA_VERSION,
            "snapshot_id": self.snapshot_id,
            "confirmed_fact_ids": list(self.confirmed_fact_ids),
            "confirmed_fact_versions": dict(self.confirmed_fact_versions),
            "fact_ledger_version": self.fact_ledger_version,
            "theory_rules_version": self.theory_rules_version,
            "theory_rules_digest": self.theory_rules_digest,
            "fact_ledger_digest": self.fact_ledger_digest,
            "candidate_ranking": list(self.candidate_ranking),
            "candidate_scores": dict(self.candidate_scores),
            "supporting_evidence": {
                key: list(value) for key, value in self.supporting_evidence.items()
            },
            "counterevidence": {key: list(value) for key, value in self.counterevidence.items()},
            "alternative_explanations": {
                key: list(value) for key, value in self.alternative_explanations.items()
            },
            "unresolved_questions": list(self.unresolved_questions),
            "coverage": self.coverage,
            "stability": self.stability,
            "stop_conditions": list(self.stop_conditions),
            "recomputed_from_snapshot_id": self.recomputed_from_snapshot_id,
        }


class TheoryRules(Protocol):
    """Theory boundary receiving only inference-safe fact maps.

    Implementations should expose an immutable :class:`TheoryRulesIdentity`
    as ``identity`` or a JSON-compatible ``config`` alongside ``version``.
    Version-only callbacks remain callable for compatibility, but their
    results are never served from the engine cache.
    """

    version: str
    identity: TheoryRulesIdentity

    def infer(self, facts: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
        """Return bounded inference fields from structured confirmed facts."""


class InferenceEngine:
    """Build inference snapshots only from active, confirmed fact versions."""

    def __init__(self) -> None:
        self._last_input_digest: str | None = None
        self._last_state: InferenceState | None = None
        self._history: list[InferenceState] = []
        self._volatile_rules_call = 0

    @property
    def current_state(self) -> InferenceState | None:
        return self._last_state

    @property
    def history(self) -> tuple[InferenceState, ...]:
        return tuple(self._history)

    def update(
        self,
        confirmed_facts: ConfirmedFacts,
        theory_rules: TheoryRules | None = None,
    ) -> InferenceState:
        """Recompute a snapshot after a confirmed-fact ledger change.

        ``ConfirmedFacts`` is the hard gate.  Candidates, raw event facts,
        auxiliary signals, and arbitrary mappings are rejected before any
        theory hook can run.
        """

        if not isinstance(confirmed_facts, ConfirmedFacts):
            raise FactGateError("inference requires ConfirmedFacts")
        if isinstance(theory_rules, Mapping):
            raise FactGateError(
                "theory rules must implement infer(); precomputed ranking mappings are not accepted"
            )
        active = confirmed_facts.active_facts()
        if any(item.fact.verification_status not in {"user_confirmed", "user_corrected"} for item in active):
            raise FactGateError("inference requires user-confirmed fact versions")
        projections = tuple(item.inference_dict() for item in active)
        fact_ledger_digest = _digest({"facts": projections})
        rules_version, rules_digest, cacheable_rules = _rules_identity(theory_rules)
        input_payload = {
            "fact_ledger_digest": fact_ledger_digest,
            "theory_rules_version": rules_version,
            "theory_rules_digest": rules_digest,
        }
        if not cacheable_rules:
            # A mutable callback with no declared content identity cannot be
            # safely reused, even when its type and version look unchanged.
            self._volatile_rules_call += 1
            input_payload["uncacheable_rules_call"] = self._volatile_rules_call
        input_digest = _digest(input_payload)
        if cacheable_rules and self._last_state is not None and input_digest == self._last_input_digest:
            return self._last_state

        derived = _derive_rule_output(theory_rules, projections)
        fact_ids = tuple(item.confirmation_id for item in active)
        fact_versions = {item.confirmation_id: item.revision for item in active}
        previous_snapshot = None if self._last_state is None else self._last_state.snapshot_id
        state = InferenceState(
            snapshot_id=f"inf_{input_digest[:24]}",
            confirmed_fact_ids=fact_ids,
            confirmed_fact_versions=fact_versions,
            fact_ledger_version=confirmed_facts.ledger_version,
            theory_rules_version=rules_version,
            theory_rules_digest=rules_digest,
            fact_ledger_digest=fact_ledger_digest,
            candidate_ranking=derived["candidate_ranking"],
            candidate_scores=derived["candidate_scores"],
            supporting_evidence=derived["supporting_evidence"],
            counterevidence=derived["counterevidence"],
            alternative_explanations=derived["alternative_explanations"],
            unresolved_questions=derived["unresolved_questions"],
            coverage=derived["coverage"],
            stability=derived["stability"],
            stop_conditions=derived["stop_conditions"],
            recomputed_from_snapshot_id=previous_snapshot,
        )
        self._last_input_digest = input_digest
        self._last_state = state
        self._history.append(state)
        return state


class QuestionPlanner:
    """Create evidence-seeking intents without generating natural language."""

    def plan(self, inference_state: InferenceState) -> QuestionIntent:
        if not isinstance(inference_state, InferenceState):
            raise SchemaError("question planner requires InferenceState")
        missing = (
            inference_state.unresolved_questions[0]
            if inference_state.unresolved_questions
            else "an additional concrete event with its decision factors and outcome"
        )
        intent_id = "qi_" + hashlib.sha256(
            _canonical_json(inference_state.to_dict()).encode("utf-8")
        ).hexdigest()[:24]
        return QuestionIntent(
            goal="obtain a user-confirmed event fact",
            missing_fact=missing,
            preferred_context="a recent comparable situation",
            question_mode="clarify",
            avoid=("personality labels", "leading assumptions", "abstract self-evaluation"),
            intent_id=intent_id,
            source_inference_snapshot_id=inference_state.snapshot_id,
        )


def _unique_strings(value: Any, field_name: str) -> tuple[str, ...]:
    result = _strings(value, field_name)
    if len(result) != len(set(result)):
        raise ValidationError(f"{field_name} must contain unique strings")
    return result


def _rules_identity(
    rules: TheoryRules | None,
) -> tuple[str, str, bool]:
    if rules is None:
        return "unconfigured", _digest({"version": "unconfigured"}), True
    identity = getattr(rules, "identity", None)
    if identity is not None:
        if not isinstance(identity, TheoryRulesIdentity):
            raise FactGateError("theory rules identity must be TheoryRulesIdentity")
        return identity.version, identity.digest, True
    version = getattr(rules, "version", None)
    if not isinstance(version, str) or not version.strip():
        version = type(rules).__name__
    config = getattr(rules, "config", None)
    if config is not None:
        if not isinstance(config, Mapping):
            raise FactGateError("theory rules config must be a mapping")
        identity = TheoryRulesIdentity(version.strip(), config)
        return identity.version, identity.digest, True

    # A caller-supplied ``digest`` is not sufficient evidence of immutable
    # rule contents.  Keep the compatibility path callable, but force a
    # fresh engine input identity on every update so mutable callbacks cannot
    # reuse a stale inference snapshot.
    digest = _digest(
        {
            "type": type(rules).__qualname__,
            "version": version.strip(),
            "uncacheable": True,
        }
    )
    return version.strip(), digest, False


def _derive_rule_output(
    rules: TheoryRules | None,
    projections: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    derived: Mapping[str, Any] = {}
    infer = getattr(rules, "infer", None) if rules is not None else None
    if rules is not None and not callable(infer):
        raise FactGateError("theory rules must implement infer()")
    if callable(infer):
        # The projection intentionally has no raw_narrative, auxiliary
        # signals, relationship state, or user satisfaction fields.
        result = infer(tuple(deepcopy(item) for item in projections))
        if not isinstance(result, Mapping):
            raise SchemaError("theory rules infer() must return an object")
        derived = result
    unknown = set(derived) - _INFERENCE_OUTPUT_KEYS - {"version", "digest"}
    if unknown:
        raise SchemaError("theory rules returned unsupported inference fields")

    ranking_value = derived.get("candidate_ranking", derived.get("ranking", ()))
    if isinstance(ranking_value, (str, bytes, bytearray, Mapping)):
        raise SchemaError("theory candidate ranking must be an ordered list")
    try:
        ranking = tuple(ranking_value)
    except TypeError as exc:
        raise SchemaError("theory candidate ranking must be an ordered list") from exc
    if any(item not in SOCIONICS_TYPES for item in ranking):
        raise SchemaError("theory rules candidate ranking contains an unknown type")
    if len(ranking) != len(set(ranking)):
        raise ValidationError("theory rules candidate ranking contains duplicates")
    scores_value = derived.get("candidate_scores", {})
    if not isinstance(scores_value, Mapping):
        raise SchemaError("theory candidate_scores must be an object")
    scores: dict[str, float] = {}
    for key, score in scores_value.items():
        if key not in SOCIONICS_TYPES:
            raise SchemaError("theory candidate_scores contains an unknown type")
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            raise SchemaError("theory candidate scores must be numeric")
        scores[str(key)] = float(score)

    fact_ids = {str(item["confirmation_id"]) for item in projections}
    if not projections and (ranking or scores):
        raise FactGateError(
            "theory rules cannot rank or score personality types without confirmed facts"
        )
    supporting_value = derived.get("supporting_evidence")
    if supporting_value is None:
        supporting_value = (
            {}
            if ranking or scores
            else {"confirmed_facts": sorted(fact_ids)}
        )
    supporting = _validate_supporting_evidence(
        supporting_value,
        "supporting_evidence",
        fact_ids,
    )
    _require_claim_support(ranking, scores, supporting)

    counter = _validate_fact_evidence(
        derived.get(
            "counterevidence",
            {
                item["confirmation_id"]: item["counterevidence"]
                for item in projections
                if item["counterevidence"]
            },
        ),
        "counterevidence",
        fact_ids,
    )
    alternatives = _validate_fact_evidence(
        derived.get(
            "alternative_explanations",
            {
                item["confirmation_id"]: item["alternative_explanations"]
                for item in projections
                if item["alternative_explanations"]
            },
        ),
        "alternative_explanations",
        fact_ids,
    )
    unresolved = _strings(derived.get("unresolved_questions", ()), "unresolved_questions")
    stop_conditions = _strings(
        derived.get("stop_conditions", ())
        if projections or derived
        else ("no_confirmed_facts",),
        "stop_conditions",
    )
    if not projections and not stop_conditions:
        stop_conditions = ("no_confirmed_facts",)
    return {
        "candidate_ranking": ranking,
        "candidate_scores": scores,
        "supporting_evidence": supporting,
        "counterevidence": counter,
        "alternative_explanations": alternatives,
        "unresolved_questions": unresolved,
        "coverage": derived.get("coverage", 0.0),
        "stability": derived.get("stability", 0.0),
        "stop_conditions": stop_conditions,
    }


__all__ = [
    "INFERENCE_SCHEMA_VERSION",
    "InferenceEngine",
    "InferenceState",
    "QuestionPlanner",
    "TheoryRules",
    "TheoryRulesIdentity",
]
