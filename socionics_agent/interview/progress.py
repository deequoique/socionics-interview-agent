"""Private conversational progress, separate from the verified fact ledger."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import hashlib
import json
from typing import Any, Mapping

from ..facts import AuxiliarySignals, EventFact, FactCandidate, RawElementObservation
from ..theory_vocab import LIFE_DOMAINS


EVENT_FIELDS = ("situation", "actual_action", "decision_factors", "outcome")


@dataclass(frozen=True, slots=True)
class SourceSpan:
    """A verbatim factual excerpt of a private, non-evidence user message."""

    parent_turn_id: str
    start: int
    end: int

    def __post_init__(self) -> None:
        if not isinstance(self.parent_turn_id, str) or not self.parent_turn_id:
            raise ValueError("source span requires a parent turn")
        if type(self.start) is not int or type(self.end) is not int or not 0 <= self.start < self.end:
            raise ValueError("invalid source span offsets")


def candidate_digest(candidate: FactCandidate) -> str:
    payload = candidate.to_dict(include_raw_narrative=False)
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class EventDraft:
    scope_id: str
    source_turns: tuple[str, ...]
    situation: str | None = None
    actual_action: str | None = None
    decision_factors: tuple[str, ...] = ()
    outcome: str | None = None
    field_statuses: dict[str, str] = field(default_factory=dict)
    follow_up_counts: dict[str, int] = field(default_factory=dict)
    revision: int = 1
    life_domain: str | None = None
    raw_element_observations: tuple[RawElementObservation, ...] = ()

    def __post_init__(self) -> None:
        statuses = dict(self.field_statuses)
        for name in EVENT_FIELDS:
            statuses.setdefault(name, "known" if getattr(self, name) else "not_asked")
        if set(statuses) != set(EVENT_FIELDS) or any(
            status not in {"known", "not_asked", "asked", "unknown", "declined", "not_applicable"}
            for status in statuses.values()
        ):
            raise ValueError("invalid draft field status")
        if any(name not in EVENT_FIELDS or type(count) is not int or not 0 <= count <= 2
               for name, count in self.follow_up_counts.items()):
            raise ValueError("invalid draft follow-up budget")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("invalid draft revision")
        object.__setattr__(self, "field_statuses", statuses)
        object.__setattr__(self, "follow_up_counts", dict(self.follow_up_counts))
        if not isinstance(self.scope_id, str) or not self.scope_id:
            raise ValueError("draft scope is required")
        for name in ("situation", "actual_action", "outcome"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError("draft fields must be nonempty strings or null")
        for values in (self.source_turns, self.decision_factors):
            if not isinstance(values, tuple) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError("draft lists must contain text")
        if not self.source_turns or len(set(self.source_turns)) != len(self.source_turns):
            raise ValueError("draft requires unique user sources")
        if self.life_domain is not None and self.life_domain not in LIFE_DOMAINS:
            raise ValueError("invalid draft life_domain")
        observations = tuple(self.raw_element_observations)
        if any(not isinstance(item, RawElementObservation) for item in observations):
            raise ValueError("draft raw_element_observations must contain RawElementObservation values")
        object.__setattr__(self, "raw_element_observations", observations)

    @property
    def missing_fields(self) -> tuple[str, ...]:
        return tuple(name for name in EVENT_FIELDS if not getattr(self, name)
                     and not (name == "decision_factors" and self.field_statuses[name]
                              in {"unknown", "declined", "not_applicable"}))

    @property
    def next_field(self) -> str | None:
        # Prefer a field never asked before; only fall back to re-asking an
        # already-asked field (e.g. the user answered a different field
        # off-topic) when nothing fresh remains, and only within budget.
        fresh = next((name for name in self.missing_fields if self.field_statuses[name] == "not_asked"), None)
        if fresh is not None:
            return fresh
        return next((name for name in self.missing_fields
                     if self.field_statuses[name] == "asked" and self.follow_up_counts.get(name, 0) < 2), None)

    @property
    def is_exhausted(self) -> bool:
        """True when nothing is askable though fields remain missing.

        Distinct from a field explicitly marked unknown/declined/not-
        applicable (legitimately not askable, not a dead end): this is only
        true when a still-missing field ran out of follow-up budget.
        """
        return self.next_field is None and any(
            self.field_statuses[name] in {"not_asked", "asked"} for name in self.missing_fields
        )

    def mark_field(self, name: str, status: str) -> EventDraft:
        return replace(self, field_statuses={**self.field_statuses, name: status})

    def asked(self, name: str) -> EventDraft:
        return replace(self, follow_up_counts={**self.follow_up_counts, name: self.follow_up_counts.get(name, 0) + 1},
                       field_statuses={**self.field_statuses, name: "asked"})

    def merge(self, contribution: EventDraft) -> EventDraft:
        fields = {name: getattr(contribution, name) or getattr(self, name) for name in EVENT_FIELDS}
        statuses = {name: "known" if fields[name] else self.field_statuses[name] for name in EVENT_FIELDS}
        return replace(self, source_turns=tuple(dict.fromkeys(self.source_turns + contribution.source_turns)),
                       field_statuses=statuses, revision=self.revision + 1,
                       life_domain=contribution.life_domain or self.life_domain,
                       raw_element_observations=(
                           contribution.raw_element_observations or self.raw_element_observations
                       ),
                       **fields)

    def to_candidate(self, conversation_id: str) -> FactCandidate:
        if self.missing_fields:
            raise ValueError("incomplete draft cannot become a fact")
        digest = hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()[:24]
        return FactCandidate(candidate_id=f"cand_{digest}", fact=EventFact(
            event_id=f"event_{digest}", situation=self.situation, actual_action=self.actual_action,
            decision_factors=self.decision_factors, outcome=self.outcome,
            source_turns=self.source_turns, conversation_id=conversation_id, revision=self.revision,
        ), life_domain=self.life_domain, raw_element_observations=self.raw_element_observations)

    @classmethod
    def from_candidate(cls, candidate: FactCandidate) -> EventDraft:
        fields = {name: None if name in candidate.missing_fields else getattr(candidate.fact, name)
                  for name in EVENT_FIELDS}
        fields["decision_factors"] = tuple(fields["decision_factors"] or ())
        return cls(scope_id=candidate.fact.source_turns[0], source_turns=candidate.fact.source_turns,
                   life_domain=candidate.life_domain,
                   raw_element_observations=candidate.raw_element_observations, **fields)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> EventDraft:
        return cls(scope_id=value["scope_id"], source_turns=tuple(value["source_turns"]),
                   situation=value.get("situation"), actual_action=value.get("actual_action"),
                   decision_factors=tuple(value.get("decision_factors", ())), outcome=value.get("outcome"),
                   life_domain=value.get("life_domain"),
                   raw_element_observations=tuple(
                       item if isinstance(item, RawElementObservation) else RawElementObservation(**item)
                       for item in value.get("raw_element_observations", ())
                   ),
                   field_statuses=dict(value.get("field_statuses", {})),
                   follow_up_counts=dict(value.get("follow_up_counts", {})), revision=value.get("revision", 1))


@dataclass(frozen=True, slots=True)
class DraftExtraction:
    candidates: tuple[FactCandidate, ...] = ()
    drafts: tuple[EventDraft, ...] = ()
    auxiliary_signals: AuxiliarySignals | None = None


@dataclass(frozen=True, slots=True)
class ConfirmationBinding:
    candidate_id: str
    revision: int
    content_digest: str
    presentation_turn_id: str
    presentation_version: int = 1

    def __post_init__(self) -> None:
        if type(self.presentation_version) is not int or self.presentation_version not in {1, 2}:
            raise ValueError("invalid confirmation presentation version")
        for value in (self.candidate_id, self.presentation_turn_id):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("confirmation requires candidate and presentation IDs")
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("invalid confirmation revision")
        if (not isinstance(self.content_digest, str) or len(self.content_digest) != 64
                or any(c not in "0123456789abcdef" for c in self.content_digest)):
            raise ValueError("invalid confirmation digest")

    def matches(self, candidate: FactCandidate) -> bool:
        return (self.candidate_id == candidate.candidate_id
                and self.revision == candidate.fact.revision
                and self.content_digest == candidate_digest(candidate))


@dataclass(frozen=True, slots=True)
class OutstandingProbe:
    """A rendered probe question awaiting an answer (mirrors ``ConfirmationBinding``'s placement)."""

    item_id: str
    element: str
    prompt_style: str
    asked_turn_id: str

    def __post_init__(self) -> None:
        for value in (self.item_id, self.element, self.prompt_style, self.asked_turn_id):
            if not isinstance(value, str) or not value:
                raise ValueError("invalid outstanding probe")


@dataclass(frozen=True, slots=True)
class ConversationProgress:
    topic: str | None = None
    draft: EventDraft | None = None
    suspended_drafts: tuple[EventDraft, ...] = ()
    completed_drafts: tuple[EventDraft, ...] = ()
    suspended_candidate_ids: tuple[str, ...] = ()
    confirmation: ConfirmationBinding | None = None
    recent_candidate_id: str | None = None
    requested_field: str | None = None
    clarification_streak: int = 0
    clarification_turn_id: str | None = None
    outstanding_probe: OutstandingProbe | None = None
    asked_probe_ids: tuple[str, ...] = ()
    answered_probe_ids: tuple[str, ...] = ()
    # Free-conversation flow (task 11-30-free-conversation-interview). Plain
    # JSON dicts, defaulted so older checkpoints load unchanged:
    # ``analysis`` is the analyst's latest validated result plus bookkeeping
    # (never shown to the respondent); ``review`` is the end-of-interview
    # review ``{"items": [{"item_id", "text", "removed"}], "confirmed": bool}``.
    analysis: dict[str, Any] | None = None
    review: dict[str, Any] | None = None
    wrap_up_pending: bool = False
    wrap_up_offered_at: int = 0
    # R16: per-turn extras keyed by turn id, never part of the turn text:
    # assistant turn -> ``{"options": [str, ...]}``; user turn ->
    # ``{"answer_kind": "choice"|"free", "options": [...]}`` (the offered set).
    turn_meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.topic is not None and not isinstance(self.topic, str):
            raise ValueError("conversation topic must be text")
        if (not isinstance(self.clarification_streak, int) or isinstance(self.clarification_streak, bool)
                or self.clarification_streak < 0):
            raise ValueError("invalid clarification streak")
        if self.clarification_turn_id is not None and not isinstance(self.clarification_turn_id, str):
            raise ValueError("invalid clarification turn id")
        if self.requested_field is not None and self.requested_field not in EVENT_FIELDS:
            raise ValueError("invalid requested draft field")
        if self.draft is not None and not isinstance(self.draft, EventDraft):
            raise ValueError("invalid active draft")
        if any(not isinstance(draft, EventDraft) for draft in self.suspended_drafts + self.completed_drafts):
            raise ValueError("invalid suspended draft")
        if (not isinstance(self.suspended_candidate_ids, tuple)
                or any(not isinstance(item, str) or not item for item in self.suspended_candidate_ids)
                or len(set(self.suspended_candidate_ids)) != len(self.suspended_candidate_ids)):
            raise ValueError("invalid suspended candidates")
        if self.confirmation is not None and not isinstance(self.confirmation, ConfirmationBinding):
            raise ValueError("invalid confirmation binding")
        if self.outstanding_probe is not None and not isinstance(self.outstanding_probe, OutstandingProbe):
            raise ValueError("invalid outstanding probe")
        if not isinstance(self.turn_meta, dict):
            raise ValueError("invalid turn_meta")
        for name, value in (("analysis", self.analysis), ("review", self.review)):
            if value is not None and not isinstance(value, dict):
                raise ValueError(f"invalid {name}")
        if type(self.wrap_up_pending) is not bool or type(self.wrap_up_offered_at) is not int:
            raise ValueError("invalid wrap-up state")
        for name, values in (
            ("asked_probe_ids", self.asked_probe_ids),
            ("answered_probe_ids", self.answered_probe_ids),
        ):
            if (not isinstance(values, tuple)
                    or any(not isinstance(item, str) or not item for item in values)
                    or len(set(values)) != len(values)):
                raise ValueError(f"invalid {name}")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> ConversationProgress:
        if not isinstance(value, Mapping):
            raise ValueError("conversation progress must be an object")
        binding = value.get("confirmation")
        outstanding = value.get("outstanding_probe")
        return cls(topic=value.get("topic"),
                   draft=EventDraft.from_dict(value["draft"]) if value.get("draft") else None,
                   suspended_drafts=tuple(EventDraft.from_dict(item) for item in value.get("suspended_drafts", ())),
                   completed_drafts=tuple(EventDraft.from_dict(item) for item in value.get("completed_drafts", ())),
                   suspended_candidate_ids=tuple(value.get("suspended_candidate_ids", ())),
                   confirmation=ConfirmationBinding(**binding) if binding is not None else None,
                   recent_candidate_id=value.get("recent_candidate_id"),
                   requested_field=value.get("requested_field"),
                   # Old checkpoints carry a retired ``clarification_key``; it is ignored.
                   clarification_streak=value.get("clarification_streak", 0),
                   clarification_turn_id=value.get("clarification_turn_id"),
                   outstanding_probe=OutstandingProbe(**outstanding) if outstanding is not None else None,
                   asked_probe_ids=tuple(value.get("asked_probe_ids", ())),
                   answered_probe_ids=tuple(value.get("answered_probe_ids", ())),
                   analysis=dict(value["analysis"]) if value.get("analysis") else None,
                   review=dict(value["review"]) if value.get("review") else None,
                   wrap_up_pending=bool(value.get("wrap_up_pending", False)),
                   wrap_up_offered_at=int(value.get("wrap_up_offered_at", 0)),
                   turn_meta=dict(value.get("turn_meta") or {}))
