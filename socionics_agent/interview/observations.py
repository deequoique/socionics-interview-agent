"""Element observation ledger: accepted-side types, aggregation, rebasing.

See ``.trellis/tasks/09-19-element-observation-ledger/design.md`` §2.4-§4 for
the frozen contract this module implements. This module never touches the
``EventFact`` ledger or acceptance semantics; it only reads
:class:`~socionics_agent.facts.ConfirmedFacts` to derive liveness (design §3).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
from typing import Any

from ..errors import SchemaError
from ..facts import ConfirmedFacts, RawElementObservation
from ..theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_SOURCE_KINDS = ("event_fact", "reflective_probe", "questionnaire")


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:24]}"


# Whitespace and punctuation ignored when matching a paraphrase-free but
# lightly re-punctuated evidence span back onto its source turn text (fix
# for live defect: non-verbatim spans previously sank the whole turn at
# store-restore time). ASCII and common Chinese punctuation/whitespace only
# -- never letters/digits/CJK characters, so this can never bridge an actual
# paraphrase or translation.
_IGNORED_SPAN_CHARS = set(
    " \t\n\r　"
    "，。！？；：、…—～·「」『』（）【】《》〈〉“”‘’\"'"
    ",.!?;:()[]{}<>-_/\\"
)


def _normalize_with_index_map(text: str) -> tuple[str, list[int]]:
    kept_chars: list[str] = []
    index_map: list[int] = []
    for index, char in enumerate(text):
        if char in _IGNORED_SPAN_CHARS:
            continue
        kept_chars.append(char)
        index_map.append(index)
    return "".join(kept_chars), index_map


def locate_verbatim_span(span: str, text: str) -> str | None:
    """Find ``span`` in ``text``, tolerating whitespace/punctuation drift.

    Returns the exact substring of ``text`` that matches once whitespace and
    punctuation are ignored on both sides, or ``None`` if no such substring
    exists. An exact substring match is returned unchanged. This never
    matches across a paraphrase or a language change: only whitespace and
    punctuation characters are ignored, every other character must match
    identically and in order.
    """

    if not span or not text:
        return None
    if span in text:
        return span
    normalized_span, _ = _normalize_with_index_map(span)
    if not normalized_span:
        return None
    normalized_text, index_map = _normalize_with_index_map(text)
    position = normalized_text.find(normalized_span)
    if position == -1:
        return None
    start = index_map[position]
    end = index_map[position + len(normalized_span) - 1] + 1
    return text[start:end]


@dataclass(frozen=True, slots=True)
class ElementObservation:
    """One accepted, ledger-side element observation.

    Carries no ``withdrawn`` flag: liveness is derived from
    :class:`~socionics_agent.facts.ConfirmedFacts` by :func:`build_profile`
    (design.md §3), never stored redundantly here. The tuple this lives in
    (``InterviewState.element_observations``) only ever grows.
    """

    observation_id: str
    confirmation_id: str | None
    element: str
    attitude: str
    dimension_marker: str
    evidence_span: str
    confidence: float
    source_kind: str
    probe_item_id: str | None
    extraction_version: str
    anchor_turn_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.observation_id, str) or not self.observation_id:
            raise SchemaError("element_observation.observation_id is required")
        if self.source_kind not in _SOURCE_KINDS:
            raise SchemaError("invalid element_observation.source_kind")
        if self.source_kind == "event_fact":
            if not isinstance(self.confirmation_id, str) or not self.confirmation_id:
                raise SchemaError("element_observation.confirmation_id is required")
            if self.anchor_turn_id is not None:
                raise SchemaError("event_fact observations must not carry anchor_turn_id")
            if self.probe_item_id is not None:
                raise SchemaError("event_fact observations must not carry probe_item_id")
        elif self.source_kind == "reflective_probe":
            # reflective_probe: no owning fact -- see design.md's Amendment.
            if self.confirmation_id is not None:
                raise SchemaError("reflective_probe observations must not carry confirmation_id")
            if not isinstance(self.anchor_turn_id, str) or not self.anchor_turn_id:
                raise SchemaError("reflective_probe observations require anchor_turn_id")
            if not self.probe_item_id:
                raise SchemaError("reflective_probe observations require probe_item_id")
        else:
            # questionnaire: 24Q calibration-corpus rows (09-20-bayes-24q-calibration).
            # Same shape as reflective_probe (no owning fact, confirmation_id=None) but
            # anchor_turn_id names a question_id, not a turn, and there is no probe item.
            # These rows never enter an interview state / ledger.
            if self.confirmation_id is not None:
                raise SchemaError("questionnaire observations must not carry confirmation_id")
            if not isinstance(self.anchor_turn_id, str) or not self.anchor_turn_id:
                raise SchemaError("questionnaire observations require anchor_turn_id")
            if self.probe_item_id is not None:
                raise SchemaError("questionnaire observations must not carry probe_item_id")
        if self.element not in ELEMENTS:
            raise SchemaError("invalid element_observation.element")
        if self.attitude not in ATTITUDES:
            raise SchemaError("invalid element_observation.attitude")
        if self.dimension_marker not in DIMENSION_MARKERS:
            raise SchemaError("invalid element_observation.dimension_marker")
        if not isinstance(self.evidence_span, str) or not self.evidence_span.strip():
            raise SchemaError("element_observation.evidence_span must be a non-empty string")
        if (
            not isinstance(self.confidence, (int, float))
            or isinstance(self.confidence, bool)
            or not 0 <= self.confidence <= 1
        ):
            raise SchemaError("element_observation.confidence must be between 0 and 1")
        if not isinstance(self.extraction_version, str) or not self.extraction_version:
            raise SchemaError("element_observation.extraction_version is required")

    @classmethod
    def from_raw(
        cls,
        raw: RawElementObservation,
        *,
        confirmation_id: str,
        index: int,
        extraction_version: str,
        source_kind: str = "event_fact",
        probe_item_id: str | None = None,
    ) -> "ElementObservation":
        """Synthesize a full observation from an extractor-side raw one.

        Called only at acceptance time (design.md §4): ``observation_id`` is
        derived from the new ``confirmation_id`` plus the raw observation's
        content, so re-accepting the same content under a new confirmation
        (e.g. a correction revision) yields a distinct, stable ID.
        """

        observation_id = _stable_id("obs", confirmation_id, index, raw.element, raw.evidence_span)
        return cls(
            observation_id=observation_id,
            confirmation_id=confirmation_id,
            element=raw.element,
            attitude=raw.attitude,
            dimension_marker=raw.dimension_marker,
            evidence_span=raw.evidence_span,
            confidence=raw.confidence,
            source_kind=source_kind,
            probe_item_id=probe_item_id,
            extraction_version=extraction_version,
        )

    @classmethod
    def from_raw_reflective(
        cls,
        raw: RawElementObservation,
        *,
        anchor_turn_id: str,
        index: int,
        probe_item_id: str,
        extraction_version: str,
        weight: float = 0.5,
    ) -> "ElementObservation":
        """Synthesize a reflective-probe observation (design.md's Amendment).

        Never tied to a ``ConfirmedFact``: ``confirmation_id`` is ``None`` and
        ``anchor_turn_id`` names the user turn the evidence span came from.
        ``confidence`` is the raw extractor confidence scaled by ``weight``
        (R6: reflective evidence counts for less than a live event).
        """

        observation_id = _stable_id("obs", "reflective", anchor_turn_id, index, raw.element, raw.evidence_span)
        return cls(
            observation_id=observation_id,
            confirmation_id=None,
            element=raw.element,
            attitude=raw.attitude,
            dimension_marker=raw.dimension_marker,
            evidence_span=raw.evidence_span,
            confidence=raw.confidence * weight,
            source_kind="reflective_probe",
            probe_item_id=probe_item_id,
            extraction_version=extraction_version,
            anchor_turn_id=anchor_turn_id,
        )

    @classmethod
    def from_raw_questionnaire(
        cls,
        raw: RawElementObservation,
        *,
        respondent_id: str,
        question_id: str,
        index: int,
        extraction_version: str,
    ) -> "ElementObservation":
        """Synthesize a questionnaire observation (24Q-corpus rows and, since
        09-26-questionnaire-import, an owner-imported live-run questionnaire).

        Same shape as :meth:`from_raw_reflective` (``confirmation_id=None``, no owning
        fact) but ``anchor_turn_id`` names the source ``question_id`` rather than a live
        interview turn, and there is no probe item. 24Q calibration-corpus rows never
        enter an interview state; an owner-imported questionnaire's rows do, merged via
        ``InterviewCoordinator.merge_questionnaire_observations`` and following the same
        liveness rule as ``reflective_probe`` (never withdrawn by fact denial, dropped
        once a live ``event_fact`` observation covers the same element). ``confidence``
        is left unscaled here (source-kind weighting happens once, via
        ``bayes.BayesParams.effective_questionnaire_weight``, not at synthesis time).
        """

        observation_id = _stable_id("obs", "questionnaire", respondent_id, question_id, index, raw.element, raw.evidence_span)
        return cls(
            observation_id=observation_id,
            confirmation_id=None,
            element=raw.element,
            attitude=raw.attitude,
            dimension_marker=raw.dimension_marker,
            evidence_span=raw.evidence_span,
            confidence=raw.confidence,
            source_kind="questionnaire",
            probe_item_id=None,
            extraction_version=extraction_version,
            anchor_turn_id=question_id,
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ElementObservation":
        if not isinstance(value, Mapping):
            raise SchemaError("element_observation must be an object")
        return cls(
            observation_id=value.get("observation_id"),
            confirmation_id=value.get("confirmation_id"),
            element=value.get("element"),
            attitude=value.get("attitude"),
            dimension_marker=value.get("dimension_marker"),
            evidence_span=value.get("evidence_span"),
            confidence=value.get("confidence"),
            source_kind=value.get("source_kind", "event_fact"),
            probe_item_id=value.get("probe_item_id"),
            extraction_version=value.get("extraction_version"),
            anchor_turn_id=value.get("anchor_turn_id"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "observation_id": self.observation_id,
            "confirmation_id": self.confirmation_id,
            "element": self.element,
            "attitude": self.attitude,
            "dimension_marker": self.dimension_marker,
            "evidence_span": self.evidence_span,
            "confidence": self.confidence,
            "source_kind": self.source_kind,
            "probe_item_id": self.probe_item_id,
            "extraction_version": self.extraction_version,
            "anchor_turn_id": self.anchor_turn_id,
        }


@dataclass(frozen=True, slots=True)
class SubstitutionHint:
    """Weak-evidence hint: a probe for ``element`` was answered by substitution.

    Recorded when a probe targeting ``element`` is followed by an accepted
    event or reflective answer that yields observations on
    ``observed_elements`` but none on ``element`` itself (see
    ``.trellis/tasks/09-20-bayes-shadow-posterior/design.md`` SS2). This is an
    additive, append-only ledger entry, never withdrawn: it records that the
    respondent's attention went elsewhere when asked about ``element``, which
    the Bayesian shadow layer (``interview/bayes.py``) reads as weak evidence
    for a Super-Ego/Super-Id (weak) position -- never used by the gate,
    planner, or convergence.
    """

    hint_id: str
    probe_item_id: str
    element: str
    observed_elements: tuple[str, ...]
    turn_id: str
    recorded_at: str = field(default_factory=_now)

    def __post_init__(self) -> None:
        if not isinstance(self.hint_id, str) or not self.hint_id:
            raise SchemaError("substitution_hint.hint_id is required")
        if not isinstance(self.probe_item_id, str) or not self.probe_item_id:
            raise SchemaError("substitution_hint.probe_item_id is required")
        if self.element not in ELEMENTS:
            raise SchemaError("invalid substitution_hint.element")
        if (
            not isinstance(self.observed_elements, tuple)
            or not self.observed_elements
            or any(item not in ELEMENTS for item in self.observed_elements)
            or self.element in self.observed_elements
            or len(set(self.observed_elements)) != len(self.observed_elements)
        ):
            raise SchemaError("substitution_hint.observed_elements must be distinct elements excluding element")
        if not isinstance(self.turn_id, str) or not self.turn_id:
            raise SchemaError("substitution_hint.turn_id is required")
        if not isinstance(self.recorded_at, str) or not self.recorded_at:
            raise SchemaError("substitution_hint.recorded_at is required")

    def to_dict(self) -> dict[str, Any]:
        return {
            "hint_id": self.hint_id,
            "probe_item_id": self.probe_item_id,
            "element": self.element,
            "observed_elements": list(self.observed_elements),
            "turn_id": self.turn_id,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SubstitutionHint":
        if not isinstance(value, Mapping):
            raise SchemaError("substitution_hint must be an object")
        return cls(
            hint_id=value.get("hint_id"),
            probe_item_id=value.get("probe_item_id"),
            element=value.get("element"),
            observed_elements=tuple(value.get("observed_elements", ())),
            turn_id=value.get("turn_id"),
            recorded_at=value.get("recorded_at", _now()),
        )


@dataclass(frozen=True, slots=True)
class ElementStats:
    """Per-element aggregation. ``evidence_spans`` never reaches a safe-dict."""

    attitude_counts: Mapping[str, int]
    dimension_counts: Mapping[str, int]
    event_count: int
    probe_count: int
    mean_confidence: float
    evidence_spans: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ElementProfile:
    total_events: int
    distinct_domains: int
    by_element: Mapping[str, ElementStats]
    profile_digest: str


def _live_observations(
    observations: Sequence[ElementObservation],
    confirmed_facts: ConfirmedFacts,
) -> tuple[ElementObservation, ...]:
    """Filter to observations whose owning fact is still active (design §3).

    ``reflective_probe`` rows have no owning fact and are never withdrawn by
    fact denial (design.md's Amendment); once a live ``event_fact``
    observation exists for the same element, any reflective row for that
    element is dropped so its 0.5 weight never double counts alongside real
    event evidence.
    """

    candidate_by_confirmation = {
        fact.confirmation_id: fact.candidate_id for fact in confirmed_facts.all_facts()
    }
    denied = set(confirmed_facts.denied_candidate_ids)
    superseded = set(confirmed_facts.superseded_confirmation_ids)
    live: list[ElementObservation] = []
    for observation in observations:
        if observation.source_kind == "event_fact":
            if observation.confirmation_id in superseded:
                continue
            candidate_id = candidate_by_confirmation.get(observation.confirmation_id)
            if candidate_id is not None and candidate_id in denied:
                continue
        live.append(observation)
    event_covered_elements = {o.element for o in live if o.source_kind == "event_fact"}
    return tuple(
        o for o in live
        if o.source_kind == "event_fact" or o.element not in event_covered_elements
    )


def live_observations(
    observations: Sequence[ElementObservation],
    confirmed_facts: ConfirmedFacts,
) -> tuple[ElementObservation, ...]:
    """Public alias of the liveness filter, for callers that need per-row detail.

    ``build_profile`` uses this internally for its aggregation; the judge
    request builder (``socionics_agent.interview.judge``) uses it directly to
    carry per-observation ids/spans that the aggregated profile intentionally
    drops (design.md §5).
    """

    return _live_observations(observations, confirmed_facts)


def build_profile(
    observations: Sequence[ElementObservation],
    confirmed_facts: ConfirmedFacts,
    event_life_domains: Mapping[str, str],
) -> ElementProfile:
    """Pure aggregation: no I/O, no randomness, deterministic given its inputs.

    ``total_events`` counts every active confirmed fact (they are always
    ``event_fact``-kind: :class:`~socionics_agent.fact_verification.FactVerifier`
    rejects any other kind at confirmation time), regardless of whether it
    contributed any element observations.
    """

    live = _live_observations(observations, confirmed_facts)
    active_ids = {fact.confirmation_id for fact in confirmed_facts.active_facts()}
    total_events = len(active_ids)
    distinct_domains = len(
        {
            domain
            for confirmation_id, domain in event_life_domains.items()
            if confirmation_id in active_ids and domain
        }
    )

    by_element: dict[str, ElementStats] = {}
    for element in ELEMENTS:
        element_observations = tuple(o for o in live if o.element == element)
        attitude_counts = dict.fromkeys(ATTITUDES, 0)
        dimension_counts = dict.fromkeys(DIMENSION_MARKERS, 0)
        event_ids: set[str] = set()
        probe_count = 0
        confidences: list[float] = []
        spans: list[str] = []
        for observation in element_observations:
            attitude_counts[observation.attitude] += 1
            dimension_counts[observation.dimension_marker] += 1
            if observation.source_kind in ("reflective_probe", "questionnaire"):
                probe_count += 1
            else:
                event_ids.add(observation.confirmation_id)
            confidences.append(observation.confidence)
            spans.append(observation.evidence_span)
        by_element[element] = ElementStats(
            attitude_counts=attitude_counts,
            dimension_counts=dimension_counts,
            event_count=len(event_ids),
            probe_count=probe_count,
            mean_confidence=(sum(confidences) / len(confidences)) if confidences else 0.0,
            evidence_spans=tuple(spans),
        )

    projection = {
        "total_events": total_events,
        "distinct_domains": distinct_domains,
        "by_element": {
            element: {
                "attitude_counts": dict(stats.attitude_counts),
                "dimension_counts": dict(stats.dimension_counts),
                "event_count": stats.event_count,
                "probe_count": stats.probe_count,
                "mean_confidence": stats.mean_confidence,
            }
            for element, stats in by_element.items()
        },
    }
    profile_digest = hashlib.sha256(
        json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return ElementProfile(
        total_events=total_events,
        distinct_domains=distinct_domains,
        by_element=by_element,
        profile_digest=profile_digest,
    )


def rebase_observations_for_revision(
    raw_observations: Sequence[RawElementObservation],
    *,
    corrected_field: str,
    previous_field_value: Any,
) -> tuple[RawElementObservation, ...]:
    """Drop observations cited by the corrected field's *old* value (design §4).

    ``previous_field_value`` is the pre-correction value of
    ``corrected_field`` on the fact being revised: a string for
    ``situation``/``actual_action``/``outcome``, or a tuple of strings for
    ``decision_factors``. An observation survives the rebase unless its
    ``evidence_span`` is a substring of that old value (or of one of its
    tuple elements); every surviving observation rides through to the
    revision's ``raw_element_observations`` unchanged, to be minted under
    the new ``confirmation_id`` exactly like a first acceptance.
    """

    if isinstance(previous_field_value, (list, tuple)):
        old_texts = tuple(str(item) for item in previous_field_value)
    elif previous_field_value is None:
        old_texts = ()
    else:
        old_texts = (str(previous_field_value),)

    def _cited_by_old_value(observation: RawElementObservation) -> bool:
        return any(observation.evidence_span in text for text in old_texts)

    return tuple(item for item in raw_observations if not _cited_by_old_value(item))


__all__ = [
    "ElementObservation",
    "ElementProfile",
    "ElementStats",
    "SubstitutionHint",
    "build_profile",
    "live_observations",
    "locate_verbatim_span",
    "rebase_observations_for_revision",
]
