"""Judge contract v2, its background runner, and the deterministic test double.

See ``.trellis/tasks/09-19-deferred-judge-planner/design.md`` §1-2 for the
frozen contract this module implements. Nothing here imports
``InterviewState``/``orchestrator``: ``build_request``/``_validate_judgement``
take plain, duck-typed values so this module stays unit-testable standalone
(mirrors ``theory.py``'s ``RegistryTheoryAdapter.infer`` shape).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import hashlib
import json
import threading
from typing import Any, Protocol

from ..prompt_roles import data_only, system_text
from .. import config, model_a
from ..openai_structured import build_openai_client
from ..adapters import AdapterError
from ..constants import SOCIONICS_TYPES
from ..errors import SchemaError, ValidationError
from ..theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS, POSITIONS, STRONG_POSITIONS, WEAK_POSITIONS
from .diagnostics import measured, observe
from .observations import ElementProfile, live_observations
from .trace import background_context

# ``extractor.py`` imports ``.models``, which imports this module for
# ``Judgement`` (the ``previous_judgement`` type on ``InterviewState``); a
# module-level import of ``extractor`` here would be circular. The provider
# call helpers below import it lazily instead (mirrors nothing else in this
# file needing it at import time).

__all__ = [
    "DeterministicJudge",
    "JUDGE_CONTRACT_VERSION",
    "JUDGE_OUTPUT_JSON_SCHEMA",
    "JudgeProvider",
    "JudgeRunner",
    "Judgement",
    "PairwiseNote",
    "ProviderJudge",
    "build_request",
    "prune_stale_citations",
]

_JUDGE_INSTRUCTION = (
    "You are the socionics type judge. Judge only from the element_profile and fact_summaries "
    "objects in the user message; theory_tables is a static reference (Model A positions, "
    "attitudes, dimension markers, and every type's frozen 8-element function stack), not "
    "evidence. Cite the observation_id of at least one live observation for every claim you "
    "make: every pairwise distinguishing claim and the overall verdict must trace to "
    "cited_observation_ids; list every pairwise entry's evidence_observation_ids inside "
    "cited_observation_ids too, in addition to any other overall citation. Use only the 16 "
    "type codes listed in theory_tables.stacks "
    "as top3/pairwise/undecided_between values; never use information element or function names "
    "(Ti, Te, Fi, Fe, Ni, Ne, Si, Se) as a type code. pairwise must have exactly two entries: the "
    "first entry must compare top3[0] and top3[1] (in either order); the second entry must compare "
    "either top3[1] and top3[2], or top3[0] and top3[2] (whichever pair is more informative). For "
    "each pairwise comparison, contrast.pos_a and contrast.pos_b must equal the distinguishing_"
    "element's position in each type's frozen function stack from theory_tables.stacks (position "
    "1=leading ... 8=demonstrative) exactly; never guess a contrast. Set undecided_between to two "
    "or more of the top3 types whenever the top-2 score margin is small or the pairwise "
    "distinguishing element for the top-2 pair has no live observation covering it; otherwise "
    "leave it null. notes_zh is a short Chinese rationale for internal audit only; it is never "
    "shown to the user."
)

JUDGE_CONTRACT_VERSION = "judge-contract.v2"


class JudgeProvider(Protocol):
    """Provider seam for real judge calls."""

    model_version: str

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        """Return a strict judge output object."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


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


@dataclass(frozen=True, slots=True)
class PairwiseNote:
    """One adjacent top-3 comparison, citing the position contrast that separates it."""

    a: str
    b: str
    distinguishing_element: str
    contrast: tuple[str, str]
    evidence_observation_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.a not in SOCIONICS_TYPES or self.b not in SOCIONICS_TYPES or self.a == self.b:
            raise SchemaError("pairwise_note.a/b must be distinct socionics types")
        if self.distinguishing_element not in ELEMENTS:
            raise SchemaError("pairwise_note.distinguishing_element is invalid")
        if (
            not isinstance(self.contrast, tuple)
            or len(self.contrast) != 2
            or any(position not in POSITIONS for position in self.contrast)
        ):
            raise SchemaError("pairwise_note.contrast must be two Model A position names")
        if not self.evidence_observation_ids or any(
            not isinstance(item, str) or not item for item in self.evidence_observation_ids
        ):
            raise SchemaError("pairwise_note.evidence_observation_ids must be non-empty identifiers")

    def to_dict(self) -> dict[str, Any]:
        return {
            "a": self.a,
            "b": self.b,
            "distinguishing_element": self.distinguishing_element,
            "contrast": {"pos_a": self.contrast[0], "pos_b": self.contrast[1]},
            "evidence_observation_ids": list(self.evidence_observation_ids),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "PairwiseNote":
        contrast = value.get("contrast", {})
        return cls(
            a=value.get("a"),
            b=value.get("b"),
            distinguishing_element=value.get("distinguishing_element"),
            contrast=(contrast.get("pos_a"), contrast.get("pos_b")),
            evidence_observation_ids=tuple(value.get("evidence_observation_ids", ())),
        )


@dataclass(frozen=True, slots=True)
class Judgement:
    """One validated judge verdict; ``top1``/``top2`` satisfy ``sufficiency.PreviousJudgementLike``."""

    judgement_id: str
    top3: tuple[tuple[str, float], ...]
    pairwise: tuple[PairwiseNote, ...]
    confidence: float
    undecided_between: tuple[str, ...] | None
    cited_observation_ids: tuple[str, ...]
    notes_zh: str
    source_profile_digest: str
    created_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        if not isinstance(self.judgement_id, str) or not self.judgement_id:
            raise SchemaError("judgement.judgement_id is required")
        if len(self.top3) != 3:
            raise SchemaError("judgement.top3 must have exactly 3 entries")
        types = tuple(item[0] for item in self.top3)
        scores = tuple(item[1] for item in self.top3)
        if len(set(types)) != 3 or any(item not in SOCIONICS_TYPES for item in types):
            raise SchemaError("judgement.top3 must name 3 distinct socionics types")
        if any(not isinstance(s, (int, float)) or isinstance(s, bool) or not 0 <= s <= 1 for s in scores):
            raise SchemaError("judgement.top3 scores must be between 0 and 1")
        if any(scores[i] < scores[i + 1] for i in range(len(scores) - 1)):
            raise ValidationError("judgement.top3 scores must be non-increasing")
        if len(self.pairwise) != 2 or any(not isinstance(item, PairwiseNote) for item in self.pairwise):
            raise SchemaError("judgement.pairwise must have exactly 2 PairwiseNote entries")
        # The first entry must always compare top1/top2; the second may cover
        # either top2/top3 or top1/top3 (a live judge sometimes finds the
        # top1/top3 contrast more informative than the adjacent top2/top3
        # one). Both entries must be distinct pairs drawn from top3's types.
        expected_first = frozenset((types[0], types[1]))
        allowed_second = (frozenset((types[1], types[2])), frozenset((types[0], types[2])))
        actual_pairs = tuple(frozenset((note.a, note.b)) for note in self.pairwise)
        if actual_pairs[0] != expected_first:
            raise ValidationError(
                f"judgement.pairwise[0] must compare top1/top2 ({types[0]}/{types[1]}); "
                f"got {self.pairwise[0].a}/{self.pairwise[0].b}"
            )
        if actual_pairs[1] not in allowed_second:
            raise ValidationError(
                f"judgement.pairwise[1] must compare top2/top3 ({types[1]}/{types[2]}) or "
                f"top1/top3 ({types[0]}/{types[2]}); got {self.pairwise[1].a}/{self.pairwise[1].b}"
            )
        if (
            not isinstance(self.confidence, (int, float))
            or isinstance(self.confidence, bool)
            or not 0 <= self.confidence <= 1
        ):
            raise SchemaError("judgement.confidence must be between 0 and 1")
        if self.undecided_between is not None:
            if len(self.undecided_between) < 2 or len(set(self.undecided_between)) != len(self.undecided_between):
                raise SchemaError("judgement.undecided_between must name >=2 distinct types")
            if not set(self.undecided_between) <= set(types):
                raise ValidationError("judgement.undecided_between must be a subset of top3's types")
        if any(not isinstance(item, str) or not item for item in self.cited_observation_ids):
            raise SchemaError("judgement.cited_observation_ids must be non-empty identifiers")
        # A judge sometimes lists a pairwise note's evidence only inside that
        # note's own ``evidence_observation_ids`` and omits it from the
        # top-level list (live finding: ~20 of 72 24Q calibration judgements
        # were rejected for exactly this shape, on otherwise-sound
        # judgements). Normalise instead of rejecting: the effective overall
        # citation set is the union of what was reported plus everything any
        # pairwise note already cites. This can only add citations, never
        # remove one, so every other invariant below (non-empty, live at
        # request time) is checked against the normalised set.
        pairwise_cited = {
            observation_id
            for note in self.pairwise
            for observation_id in note.evidence_observation_ids
        }
        normalized_cited = tuple(sorted(set(self.cited_observation_ids) | pairwise_cited))
        if not normalized_cited:
            raise SchemaError("judgement.cited_observation_ids must be non-empty identifiers")
        if normalized_cited != self.cited_observation_ids:
            object.__setattr__(self, "cited_observation_ids", normalized_cited)
        if not isinstance(self.notes_zh, str) or not 1 <= len(self.notes_zh) <= 500:
            raise SchemaError("judgement.notes_zh must be 1..500 characters")
        if not isinstance(self.source_profile_digest, str) or not self.source_profile_digest:
            raise SchemaError("judgement.source_profile_digest is required")
        if not isinstance(self.created_at, str) or not self.created_at:
            raise SchemaError("judgement.created_at is required")

    @property
    def top1(self) -> str:
        return self.top3[0][0]

    @property
    def top2(self) -> str:
        return self.top3[1][0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "judgement_id": self.judgement_id,
            "top3": [{"type": t, "score": s} for t, s in self.top3],
            "pairwise": [note.to_dict() for note in self.pairwise],
            "confidence": self.confidence,
            "undecided_between": list(self.undecided_between) if self.undecided_between is not None else None,
            "cited_observation_ids": list(self.cited_observation_ids),
            "notes_zh": self.notes_zh,
            "source_profile_digest": self.source_profile_digest,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Judgement":
        if not isinstance(value, Mapping):
            raise SchemaError("judgement must be an object")
        top3_raw = value.get("top3", ())
        return cls(
            judgement_id=value.get("judgement_id"),
            top3=tuple((item["type"], item["score"]) for item in top3_raw),
            pairwise=tuple(PairwiseNote.from_dict(item) for item in value.get("pairwise", ())),
            confidence=value.get("confidence"),
            undecided_between=(
                tuple(value["undecided_between"]) if value.get("undecided_between") is not None else None
            ),
            cited_observation_ids=tuple(value.get("cited_observation_ids", ())),
            notes_zh=value.get("notes_zh"),
            source_profile_digest=value.get("source_profile_digest"),
            created_at=value.get("created_at", _now()),
        )


_OUTPUT_KEYS = frozenset(
    {"top3", "pairwise", "confidence", "undecided_between", "cited_observation_ids", "notes_zh"}
)

JUDGE_OUTPUT_JSON_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "top3": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "type": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                    "score": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": ["type", "score"],
            },
        },
        "pairwise": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "a": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                    "b": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                    "distinguishing_element": {"type": "string", "enum": list(ELEMENTS)},
                    "contrast": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "pos_a": {"type": "string", "enum": list(POSITIONS)},
                            "pos_b": {"type": "string", "enum": list(POSITIONS)},
                        },
                        "required": ["pos_a", "pos_b"],
                    },
                    "evidence_observation_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["a", "b", "distinguishing_element", "contrast", "evidence_observation_ids"],
            },
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "undecided_between": {
            "anyOf": [
                {"type": "null"},
                {"type": "array", "items": {"type": "string", "enum": list(SOCIONICS_TYPES)}},
            ]
        },
        "cited_observation_ids": {"type": "array", "items": {"type": "string"}},
        "notes_zh": {"type": "string", "minLength": 1, "maxLength": 500},
    },
    "required": ["top3", "pairwise", "confidence", "undecided_between", "cited_observation_ids", "notes_zh"],
}


def build_request(state: Any, profile: ElementProfile, last_judgement: Judgement | None) -> dict[str, Any]:
    """Build one judge request. Key order is fixed for prefix caching (design §5).

    ``state`` is duck-typed (``element_observations``, ``confirmed_facts``):
    any object with those attributes works, so this stays testable without
    ``InterviewState``.
    """

    live = live_observations(state.element_observations, state.confirmed_facts)
    observations_by_element: dict[str, list[dict[str, Any]]] = {element: [] for element in ELEMENTS}
    for observation in live:
        observations_by_element[observation.element].append(
            {
                "observation_id": observation.observation_id,
                "attitude": observation.attitude,
                "dimension_marker": observation.dimension_marker,
                "source_kind": observation.source_kind,
                "evidence_span": observation.evidence_span[:40],
            }
        )
    registry = model_a.load_registry()
    theory_tables = {
        "positions": list(POSITIONS),
        "attitudes": list(ATTITUDES),
        "dimension_markers": list(DIMENSION_MARKERS),
        "strong_positions": sorted(STRONG_POSITIONS),
        "weak_positions": sorted(WEAK_POSITIONS),
        "stacks": {type_code: list(model_a.stack(type_code)) for type_code in SOCIONICS_TYPES},
        "position_dimensions": {key: dict(value) for key, value in registry.position_dimensions.items()},
        "model_a_digest": registry.digest,
    }
    element_profile = {
        element: {
            "attitude_counts": dict(stats.attitude_counts),
            "dimension_counts": dict(stats.dimension_counts),
            "observations": observations_by_element[element],
        }
        for element, stats in profile.by_element.items()
    }
    fact_summaries = [
        {
            "confirmation_id": fact.confirmation_id,
            "situation": (fact.fact.situation or "")[:40],
            "actual_action": (fact.fact.actual_action or "")[:40],
            "outcome": (fact.fact.outcome or "")[:40],
        }
        for fact in state.confirmed_facts.active_facts()
    ]
    previous_judgement = (
        None
        if last_judgement is None
        else {
            "top3": [{"type": t, "score": s} for t, s in last_judgement.top3],
            "pairwise": [note.to_dict() for note in last_judgement.pairwise],
            "confidence": last_judgement.confidence,
            "undecided_between": (
                list(last_judgement.undecided_between) if last_judgement.undecided_between is not None else None
            ),
        }
    )
    return {
        "contract": JUDGE_CONTRACT_VERSION,
        "theory_tables": theory_tables,
        "output_schema": JUDGE_OUTPUT_JSON_SCHEMA,
        "element_profile": element_profile,
        "fact_summaries": fact_summaries,
        "previous_judgement": previous_judgement,
    }


def _call_judge_provider(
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
                {"role": "system", "content": system_text(_JUDGE_INSTRUCTION)},
                {"role": "user", "content": json.dumps(data_only(request), ensure_ascii=False)},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "socionics_type_judgement",
                    "strict": True,
                    "schema": JUDGE_OUTPUT_JSON_SCHEMA,
                }
            },
        }
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        return create(**kwargs)
    raise AdapterError("judge provider client is not callable", code="judge_provider_unavailable")


class ProviderJudge:
    """Provider-backed judge with injectable client and strict parsing.

    Mirrors ``theory.RegistryTheoryAdapter``/``extractor.ProviderFactExtractor``:
    a thin, testable seam around ``client.responses.create`` (or an injected
    ``infer``/callable double). It never validates the response itself —
    ``JudgeRunner``/``_validate_judgement`` do that on the turn path, exactly
    like every other raw provider result in this codebase.
    """

    def __init__(self, client: Any, *, model: str = "socionics-judge", model_version: str | None = None) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("judge client must be an injectable provider client")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "ProviderJudge":
        from ..openai_adapter import _load_local_env

        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "OpenAI SDK is required for the provider judge", code="provider_sdk_missing"
            ) from exc
        api_key = config.api_key()
        if not api_key:
            raise AdapterError(
                "OPENAI_API_KEY is required for the provider judge", code="provider_credentials_missing"
            )
        from .extractor import _bounded_retry_count, _bounded_timeout_seconds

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
        from .extractor import _extract_response_text

        self.requests.append(request)
        # Resolved outside the try block so an invalid value raises
        # config.ConfigurationError directly instead of being wrapped as a
        # provider error.
        reasoning_effort = config.reasoning_effort("judge")
        try:
            response = _call_judge_provider(
                self.client,
                request,
                model=self.model,
                reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="judge_provider_error") from exc
        return _extract_response_text(response)


def _validate_judgement(
    value: Mapping[str, Any] | str,
    *,
    live_observation_ids: Sequence[str] | Any,
    source_profile_digest: str,
) -> Judgement:
    """Parse and validate one raw judge response into a :class:`Judgement`.

    Raises :class:`SchemaError`/:class:`ValidationError` (never a bare
    exception) on any violation; the caller treats that identically to an
    exception from ``judge.infer(...)``.
    """

    payload = _as_object(value, message="judge output must be a JSON object")
    unknown = set(payload) - _OUTPUT_KEYS
    if unknown:
        raise SchemaError("judge output contains unsupported fields")
    top3_raw = payload.get("top3")
    if not isinstance(top3_raw, list) or len(top3_raw) != 3:
        raise SchemaError("judge output top3 must be a list of 3 entries")
    top3 = tuple((item.get("type") if isinstance(item, Mapping) else None,
                  item.get("score") if isinstance(item, Mapping) else None) for item in top3_raw)
    pairwise_raw = payload.get("pairwise")
    if not isinstance(pairwise_raw, list) or len(pairwise_raw) != 2:
        raise SchemaError("judge output pairwise must be a list of 2 entries")
    pairwise = tuple(_parse_pairwise_note(item) for item in pairwise_raw)
    undecided_raw = payload.get("undecided_between")
    cited_raw = payload.get("cited_observation_ids")
    if not isinstance(cited_raw, list):
        raise SchemaError("judge output cited_observation_ids must be a list")

    judgement = Judgement(
        judgement_id=_stable_id("judgement", source_profile_digest, top3, [n.to_dict() for n in pairwise]),
        top3=top3,
        pairwise=pairwise,
        confidence=payload.get("confidence"),
        undecided_between=tuple(undecided_raw) if undecided_raw is not None else None,
        cited_observation_ids=tuple(cited_raw),
        notes_zh=payload.get("notes_zh"),
        source_profile_digest=source_profile_digest,
        created_at=_now(),
    )

    live_ids = frozenset(live_observation_ids)
    corrected_pairwise: list[PairwiseNote] = []
    contrast_corrected = False
    for note in judgement.pairwise:
        if not set(note.evidence_observation_ids) <= live_ids:
            raise ValidationError("pairwise evidence_observation_ids must reference live observations")
        expected = (
            model_a.position_of(note.a, note.distinguishing_element),
            model_a.position_of(note.b, note.distinguishing_element),
        )
        if expected != note.contrast:
            # The frozen Model A stacks are the source of truth for a
            # position contrast, not the model's own report of it (live
            # finding: a handful of 24Q calibration judgements misreported
            # a stack position on an otherwise-sound comparison). ``note.a``/
            # ``note.b`` are already validated as a top3 pair and
            # ``distinguishing_element`` as a real element by
            # ``PairwiseNote``/``Judgement`` construction above, so the only
            # thing to fix here is the reported positions themselves.
            note = replace(note, contrast=expected)
            contrast_corrected = True
        corrected_pairwise.append(note)
    if not set(judgement.cited_observation_ids) <= live_ids:
        raise ValidationError("cited_observation_ids must reference live observations")
    if contrast_corrected:
        observe("judge", "contrast_corrected")
        judgement = replace(judgement, pairwise=tuple(corrected_pairwise))
    return judgement


def _parse_pairwise_note(value: Any) -> PairwiseNote:
    if not isinstance(value, Mapping):
        raise SchemaError("judge output pairwise entry must be an object")
    contrast_raw = value.get("contrast")
    if not isinstance(contrast_raw, Mapping) or set(contrast_raw) != {"pos_a", "pos_b"}:
        raise SchemaError("judge output pairwise contrast must have exactly pos_a, pos_b")
    evidence = value.get("evidence_observation_ids")
    if not isinstance(evidence, list):
        raise SchemaError("judge output pairwise evidence_observation_ids must be a list")
    return PairwiseNote(
        a=value.get("a"),
        b=value.get("b"),
        distinguishing_element=value.get("distinguishing_element"),
        contrast=(contrast_raw.get("pos_a"), contrast_raw.get("pos_b")),
        evidence_observation_ids=tuple(evidence),
    )


def prune_stale_citations(judgement: Judgement, live_observation_ids: Sequence[str] | Any) -> Judgement:
    """Drop citations that were live at request time but not at drain time.

    ``_validate_judgement`` validates every citation against the live set
    captured *at request time*, so a fact withdrawn/superseded (or a
    reflective row superseded by an event row on the same element) between
    submit and drain never invalidates an otherwise valid judgement. This
    second pass keeps the persisted ``Judgement`` honest about what is
    *still* live at drain time: a stale citation is pruned from
    ``cited_observation_ids`` and every ``pairwise`` note's
    ``evidence_observation_ids``, provided at least one live citation
    remains overall and for every pairwise note. If pruning would leave
    ``cited_observation_ids`` or any pairwise note's evidence empty, the
    judgement is rejected outright (raises :class:`ValidationError`) rather
    than surfaced with no live evidence.
    """

    live = frozenset(live_observation_ids)
    pruned_cited = tuple(oid for oid in judgement.cited_observation_ids if oid in live)
    if not pruned_cited:
        raise ValidationError(
            "judgement.cited_observation_ids has no citation still live at drain time"
        )
    pruned_pairwise: list[PairwiseNote] = []
    changed = pruned_cited != judgement.cited_observation_ids
    for note in judgement.pairwise:
        pruned_evidence = tuple(oid for oid in note.evidence_observation_ids if oid in live)
        if not pruned_evidence:
            raise ValidationError(
                f"judgement.pairwise {note.a}/{note.b} has no evidence_observation_ids "
                "still live at drain time"
            )
        if pruned_evidence == note.evidence_observation_ids:
            pruned_pairwise.append(note)
        else:
            pruned_pairwise.append(replace(note, evidence_observation_ids=pruned_evidence))
            changed = True
    if not changed:
        return judgement
    return replace(judgement, cited_observation_ids=pruned_cited, pairwise=tuple(pruned_pairwise))


class DeterministicJudge:
    """Injectable fake judge for deterministic tests (mirrors ``DeterministicTheoryAdapter``)."""

    model_version = "fake-judge.v1"

    def __init__(
        self,
        responses: Sequence[Mapping[str, Any] | str] | None = None,
        *,
        function: Callable[[Mapping[str, Any]], Mapping[str, Any] | str] | None = None,
    ) -> None:
        self.responses = list(responses or ())
        self.function = function
        self.requests: list[Mapping[str, Any]] = []

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        self.requests.append(request)
        if self.function is not None:
            return self.function(request)
        if self.responses:
            return self.responses.pop(0)
        raise SchemaError("deterministic judge has no configured response")


class JudgeRunner:
    """Run the judge off the turn path with a single-worker thread pool.

    ``submit`` never blocks the caller and never abandons a running
    computation (live defect: under frequent profile changes, cancelling a
    not-yet-started future or orphaning a running one meant the judge could
    be starved forever -- a submission could queue behind an abandoned
    future that nothing ever polled). Semantics: at most one future is ever
    in flight. If nothing is in flight, ``submit`` starts it immediately. If
    a future is already in flight (running, or finished but not yet
    delivered via ``poll``), the newest ``(trigger, request,
    live_observation_ids)`` is stashed as ``_wanted`` -- replacing any
    previously stashed one -- and returned to the caller unstarted; no
    request is ever silently dropped once stashed. ``poll`` is non-blocking,
    returns a completed result at most once, and -- when it delivers a
    result whose trigger differs from the currently wanted one --
    immediately starts the wanted submission so the freshest profile is
    judged next.

    ``live_observation_ids`` is the set of observation ids that were live
    *at request-build time*; it travels alongside the trigger/request and is
    handed back unchanged by ``poll`` so a caller validating the response
    (``_validate_judgement``) checks citations against the set that was live
    when the judge was actually asked, not whatever is live by the time the
    result is drained one or more turns later (live defect: an observation
    withdrawn/superseded between submit and drain otherwise invalidated an
    otherwise-valid judgement that cited it).
    """

    def __init__(self, judge: JudgeProvider, *, max_workers: int = 1) -> None:
        self._judge = judge
        self._executor = ThreadPoolExecutor(max_workers=max_workers)
        self._lock = threading.Lock()
        self._future: Any = None
        self._trigger: str | None = None
        self._live_ids: tuple[str, ...] = ()
        self._polled = True
        self._wanted: tuple[str, Mapping[str, Any], tuple[str, ...]] | None = None
        self._closed = False

    def _start_locked(
        self, trigger: str, request: Mapping[str, Any], live_observation_ids: tuple[str, ...] = ()
    ) -> None:
        # Context propagation (design R2): the worker thread's own call to
        # ``self._judge.infer`` runs inside whatever ``TurnTrace``/turn_seq is
        # active on *this* (submitting) thread right now, tagged
        # ``thread_role="judge"``, so its timing is attributed to the turn
        # that triggered this judge submission -- never whatever turn
        # happens to be running in the foreground when the call completes.
        ctx = background_context("judge")
        self._future = self._executor.submit(ctx.run, self._timed_infer, request)
        self._trigger = trigger
        self._live_ids = tuple(live_observation_ids)
        self._polled = False

    def _timed_infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        with measured("judge_infer"):
            return self._judge.infer(request)

    def submit(
        self, trigger: str, request: Mapping[str, Any], live_observation_ids: Sequence[str] = ()
    ) -> None:
        live_ids = tuple(live_observation_ids)
        with self._lock:
            if self._closed:
                return
            if self._future is not None and not self._polled:
                # Something is in flight (running, or finished but not yet
                # delivered to a caller via ``poll``): never abandon it.
                # Stash the newest request instead; ``poll`` starts it once
                # the in-flight one is delivered.
                self._wanted = (trigger, request, live_ids)
                return
            self._start_locked(trigger, request, live_ids)

    def poll(self) -> tuple[str, Any, tuple[str, ...]] | None:
        with self._lock:
            future, trigger, live_ids = self._future, self._trigger, self._live_ids
            if future is None or self._polled or not future.done():
                return None
            self._polled = True
            wanted = self._wanted
            if wanted is not None:
                self._wanted = None
                if wanted[0] != trigger:
                    self._start_locked(*wanted)
        try:
            result = future.result()
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller, not raised here
            return trigger, exc, live_ids
        return trigger, result, live_ids

    @property
    def in_flight(self) -> bool:
        """Whether a submitted judge call's result has not yet been delivered.

        True from ``submit`` until the matching ``poll()`` call returns it
        (running or finished-but-unpolled both count): the coordinator uses
        this, together with ``wanted_trigger``, to decide whether a
        judgement is still outstanding.
        """

        with self._lock:
            return self._future is not None and not self._polled

    @property
    def wanted_trigger(self) -> str | None:
        with self._lock:
            return self._wanted[0] if self._wanted is not None else None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._wanted = None
            if self._future is not None:
                self._future.cancel()
        self._executor.shutdown(wait=False, cancel_futures=True)
