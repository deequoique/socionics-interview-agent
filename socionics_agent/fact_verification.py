"""Transactional candidate verification and confirmed-fact ledger checks.

The data models stay in :mod:`socionics_agent.facts` for compatibility.  This
module owns the state transition rules, audit-chain validation, and the
verifier's serialized ledger boundary.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import Any, Protocol

from .errors import SchemaError, ValidationError
from .facts import (
    FACT_SCHEMA_VERSION,
    _CORRECTABLE_FACT_FIELD_SET,
    _CORRECTABLE_FACT_FIELDS,
    _identifier,
    _now,
    _stable_id,
    ConfirmedFact,
    ConfirmedFacts,
    EventFact,
    FactCandidate,
    FactCandidates,
    FactVerification,
    FactVerificationRequest,
    _CORRECTION_FIELD_ALIASES,
)


def validate_audit_consistency(
    facts: tuple[ConfirmedFact, ...],
    history: tuple[FactVerification, ...],
    denied_candidate_ids: set[str],
    superseded_confirmation_ids: set[str],
) -> None:
    """Validate that denormalized ledger state is derivable from its audit log."""

    facts_by_confirmation = {item.confirmation_id: item for item in facts}
    facts_by_event = {item.event_id: item for item in facts}
    operations = {item.operation_id: item for item in history}
    if len(operations) != len(history):
        raise ValidationError("fact verification operation IDs must be unique")

    for item in facts:
        operation = operations.get(item.verification_operation_id)
        if operation is None:
            raise ValidationError("confirmed fact is missing its verification operation")
        expected_confirmation_id = _stable_id(
            "cf",
            item.candidate_id,
            item.event_id,
            item.revision,
            item.action,
        )
        if item.confirmation_id != expected_confirmation_id:
            raise ValidationError("confirmed fact confirmation_id is not derivable")
        if operation.candidate_id != item.candidate_id:
            raise ValidationError("confirmed fact operation candidate does not match")
        if operation.action != item.action:
            raise ValidationError("confirmed fact operation action does not match")
        if operation.resulting_fact_id != item.event_id:
            raise ValidationError("confirmed fact operation result does not match")
        if operation.response_turn_id != item.verification_turn_id:
            raise ValidationError("confirmed fact verification source does not match")
        if operation.action != "correct" and operation.corrected_fields:
            raise ValidationError("only correct operations may contain corrected fields")
        if item.action == "confirm":
            if item.fact.verification_status != "user_confirmed":
                raise ValidationError("confirm operation must produce a user_confirmed fact")
            if item.fact.supersedes_event_id is not None:
                raise ValidationError("confirm operation cannot supersede an event")
            if item.supersedes_confirmation_id is not None:
                raise ValidationError("confirm operation cannot supersede another confirmation")
            if operation.previous_fact_id is not None:
                raise ValidationError("confirm operation cannot have a previous fact")
        else:
            if item.fact.verification_status != "user_corrected":
                raise ValidationError("correct operation must produce a user_corrected fact")
            if item.fact.supersedes_event_id is None:
                raise ValidationError("correct operation must supersede an event")
            if not operation.corrected_fields:
                raise ValidationError("correct operation must identify corrected fields")
            if item.supersedes_confirmation_id is None:
                if operation.previous_fact_id is not None:
                    raise ValidationError("correct operation previous fact is not linked")
            else:
                previous = facts_by_confirmation.get(item.supersedes_confirmation_id)
                if previous is None or previous.candidate_id != item.candidate_id:
                    raise ValidationError("correct operation supersession target is invalid")
                if operation.previous_fact_id != previous.event_id:
                    raise ValidationError("correct operation previous fact does not match")
                if item.fact.supersedes_event_id != previous.event_id:
                    raise ValidationError("corrected fact supersedes the wrong event")
                expected_fields = tuple(
                    field_name
                    for field_name in _CORRECTABLE_FACT_FIELDS
                    if getattr(item.fact, field_name) != getattr(previous.fact, field_name)
                )
                if operation.corrected_fields != expected_fields:
                    raise ValidationError("corrected fields do not match the fact version diff")
                for field_name in (
                    "source_turns",
                    "evidence_grade",
                    "conversation_id",
                    "raw_narrative",
                ):
                    if getattr(item.fact, field_name) != getattr(previous.fact, field_name):
                        raise ValidationError(
                            "correction changed fact provenance or evidence metadata"
                        )

    derived_denied: set[str] = set()
    derived_superseded: set[str] = set()
    resulting_fact_ids: list[str] = []
    for operation in history:
        if operation.action == "deny":
            if operation.resulting_fact_id is not None:
                raise ValidationError("deny operation cannot produce a confirmed fact")
            if operation.corrected_fields:
                raise ValidationError("deny operation cannot contain corrected fields")
            derived_denied.add(operation.candidate_id)
            if operation.previous_fact_id is not None:
                previous = facts_by_event.get(operation.previous_fact_id)
                if previous is None or previous.candidate_id != operation.candidate_id:
                    raise ValidationError("deny operation previous fact is invalid")
                derived_superseded.add(previous.confirmation_id)
            continue

        if operation.resulting_fact_id is None:
            raise ValidationError("confirmation operation must produce a confirmed fact")
        if operation.resulting_fact_id in resulting_fact_ids:
            raise ValidationError("confirmed fact result operation must be unique")
        result = facts_by_event.get(operation.resulting_fact_id)
        if result is None:
            raise ValidationError("fact verification result is not present in confirmed facts")
        if result.candidate_id != operation.candidate_id:
            raise ValidationError("fact verification result candidate does not match")
        if result.action != operation.action:
            raise ValidationError("fact verification result action does not match")
        if result.verification_operation_id != operation.operation_id:
            raise ValidationError("fact verification result operation does not match")
        if result.verification_turn_id != operation.response_turn_id:
            raise ValidationError("fact verification result source does not match")
        resulting_fact_ids.append(operation.resulting_fact_id)
        derived_denied.discard(operation.candidate_id)
        if operation.action == "correct" and result.supersedes_confirmation_id is not None:
            derived_superseded.add(result.supersedes_confirmation_id)

    if set(resulting_fact_ids) != set(facts_by_event) or len(resulting_fact_ids) != len(facts_by_event):
        raise ValidationError("confirmed facts must have exactly one verification result operation")

    if denied_candidate_ids != derived_denied:
        raise ValidationError("denied candidates are not derivable from verification history")
    if superseded_confirmation_ids != derived_superseded:
        raise ValidationError("superseded confirmations are not derivable from verification history")
    if any(item not in facts_by_confirmation for item in superseded_confirmation_ids):
        raise ValidationError("superseded confirmations must reference known facts")

    active_candidates = [
        item.candidate_id
        for item in facts
        if item.candidate_id not in denied_candidate_ids
        and item.confirmation_id not in superseded_confirmation_ids
    ]
    if len(active_candidates) != len(set(active_candidates)):
        raise ValidationError("active confirmed facts must contain one version per candidate")


class FactExtractor(Protocol):
    """Fact-layer extractor boundary; provider/LLM implementations stay out."""

    def extract(self, dialogue: Any) -> FactCandidates:
        """Extract candidates and audit-only auxiliary signals."""


class FactVerifier:
    """Versioned, transactional confirmation ledger for fact candidates."""

    def __init__(
        self,
        candidates: FactCandidates | Iterable[FactCandidate] | None = None,
        *,
        confirmed_facts: ConfirmedFacts | None = None,
    ) -> None:
        self._candidates: dict[str, FactCandidate] = {}
        self._candidate_status: dict[str, str] = {}
        # An empty active projection can still carry a non-empty denial or
        # supersession history.  Do not use dataclass truthiness here or that
        # audit state would be silently discarded during restore.
        initial = confirmed_facts if confirmed_facts is not None else ConfirmedFacts()
        self._confirmed = list(initial.facts)
        self._verification_history = list(initial.verification_history)
        self._denied_candidate_ids = list(initial.denied_candidate_ids)
        self._superseded_confirmation_ids = list(initial.superseded_confirmation_ids)
        self._ledger_version = initial.ledger_version
        if candidates is not None:
            self.add_candidates(candidates)

    @property
    def candidates(self) -> tuple[FactCandidate, ...]:
        return tuple(self._candidates.values())

    @property
    def confirmed_facts(self) -> ConfirmedFacts:
        return ConfirmedFacts(
            facts=tuple(self._confirmed),
            verification_history=tuple(self._verification_history),
            denied_candidate_ids=tuple(self._denied_candidate_ids),
            superseded_confirmation_ids=tuple(self._superseded_confirmation_ids),
            ledger_version=self._ledger_version,
        )

    def add_candidates(
        self,
        candidates: FactCandidates | FactCandidate | Iterable[FactCandidate],
    ) -> tuple[FactCandidate, ...]:
        values = _candidate_values(candidates)
        next_candidates = dict(self._candidates)
        next_status = dict(self._candidate_status)
        for candidate in values:
            existing = next_candidates.get(candidate.candidate_id)
            if existing is not None and existing.to_dict() != candidate.to_dict():
                raise ValidationError("fact candidate ID already contains a different candidate")
            next_candidates[candidate.candidate_id] = candidate
            next_status.setdefault(candidate.candidate_id, candidate.fact.verification_status)
        self._candidates = next_candidates
        self._candidate_status = next_status
        return values

    def verify(
        self,
        candidates: FactCandidates | FactCandidate | Iterable[FactCandidate] | None,
        user_response: FactVerificationRequest | Mapping[str, Any] | Iterable[Any] | str,
    ) -> ConfirmedFacts:
        """Apply confirm/deny/correct responses as one atomic ledger update."""

        before = self._snapshot()
        try:
            if candidates is not None:
                self.add_candidates(candidates)
            if not self._candidates:
                raise ValidationError("fact verification requires at least one candidate")
            requests = _verification_requests(user_response, tuple(self._candidates))
            if not requests:
                raise ValidationError("fact verification requires a user response")
            for request in requests:
                self._apply(request)
            # Validate the denormalized state before leaving the transaction.
            # This catches duplicate IDs and broken audit links in the same
            # rollback boundary as the individual operations.
            result = self.confirmed_facts
        except Exception:
            self._restore(before)
            raise
        return result

    def _snapshot(self) -> tuple[Any, ...]:
        """Capture mutable ledger containers before a compound operation."""

        return (
            dict(self._candidates),
            dict(self._candidate_status),
            list(self._confirmed),
            list(self._verification_history),
            list(self._denied_candidate_ids),
            list(self._superseded_confirmation_ids),
            self._ledger_version,
        )

    def _restore(self, snapshot: tuple[Any, ...]) -> None:
        (
            self._candidates,
            self._candidate_status,
            self._confirmed,
            self._verification_history,
            self._denied_candidate_ids,
            self._superseded_confirmation_ids,
            self._ledger_version,
        ) = snapshot

    def confirm(self, candidate_id: str, *, response_turn_id: str | None = None) -> ConfirmedFacts:
        return self.verify(None, FactVerificationRequest("confirm", candidate_id, response_turn_id=response_turn_id))

    def deny(self, candidate_id: str, *, response_turn_id: str | None = None) -> ConfirmedFacts:
        return self.verify(None, FactVerificationRequest("deny", candidate_id, response_turn_id=response_turn_id))

    def correct(
        self,
        candidate_id: str,
        correction: Mapping[str, Any] | EventFact,
        *,
        response_turn_id: str | None = None,
    ) -> ConfirmedFacts:
        return self.verify(
            None,
            FactVerificationRequest(
                "correct",
                candidate_id,
                correction=correction,
                response_turn_id=response_turn_id,
            ),
        )

    def _apply(self, request: FactVerificationRequest) -> None:
        if request.response_turn_id is None:
            raise ValidationError("fact verification requires response_turn_id for audit")
        candidate_id = request.candidate_id
        if candidate_id is None:
            if len(self._candidates) != 1:
                raise ValidationError("candidate_id is required when multiple candidates exist")
            candidate_id = next(iter(self._candidates))
        candidate = self._candidates.get(candidate_id)
        if candidate is None:
            raise ValidationError("unknown fact candidate")
        if candidate.candidate_kind != "event_fact":
            raise ValidationError("only event_fact candidates can be verified")
        if candidate.missing_fields and request.action == "confirm":
            raise ValidationError("fact candidate has missing fields and requires correction")

        active = self._active_for_candidate(candidate_id)
        if request.action == "confirm":
            if active is not None:
                raise ValidationError("fact candidate is already confirmed")
            operation_id = self._next_operation_id(request, candidate_id)
            latest = self._latest_for_candidate(candidate_id)
            base_fact = candidate.fact if latest is None else latest.fact
            if not base_fact.source_turns:
                raise ValidationError("fact confirmation requires at least one source turn")
            if latest is None:
                fact = replace(
                    base_fact,
                    verification_status="user_confirmed",
                    updated_at=_now(),
                )
            else:
                # A denied fact may be confirmed again, but it is a new
                # version.  Reusing the old confirmation ID would make the
                # append-only ledger invalid and could poison cached inference.
                fact = replace(
                    base_fact,
                    event_id=_stable_id(
                        "event",
                        "reconfirm",
                        candidate_id,
                        base_fact.event_id,
                        base_fact.revision + 1,
                    ),
                    revision=base_fact.revision + 1,
                    verification_status="user_confirmed",
                    supersedes_event_id=None,
                    updated_at=_now(),
                )
            confirmation = ConfirmedFact(
                confirmation_id=_stable_id("cf", candidate_id, fact.event_id, fact.revision, "confirm"),
                candidate_id=candidate_id,
                fact=fact,
                action="confirm",
                confirmed_at=fact.updated_at,
                verification_turn_id=request.response_turn_id,
                verification_operation_id=operation_id,
            )
            self._confirmed.append(confirmation)
            self._candidate_status[candidate_id] = "user_confirmed"
            if candidate_id in self._denied_candidate_ids:
                self._denied_candidate_ids.remove(candidate_id)
            self._record(request, candidate_id, None, confirmation, (), operation_id=operation_id)
            return

        if request.action == "deny":
            if candidate_id not in self._denied_candidate_ids:
                self._denied_candidate_ids.append(candidate_id)
            if active is not None and active.confirmation_id not in self._superseded_confirmation_ids:
                self._superseded_confirmation_ids.append(active.confirmation_id)
            self._candidate_status[candidate_id] = "user_denied"
            self._record(request, candidate_id, active, None, ())
            return

        latest = self._latest_for_candidate(candidate_id)
        previous_fact = candidate.fact if latest is None else latest.fact
        corrected = self._corrected_fact(previous_fact, request.correction)
        if not corrected.source_turns:
            raise ValidationError("fact correction requires at least one source turn")
        corrected_fields = tuple(
            field_name
            for field_name in _CORRECTABLE_FACT_FIELDS
            if getattr(corrected, field_name) != getattr(previous_fact, field_name)
        )
        if not corrected_fields:
            if active is not None:
                return
            raise ValidationError("correct action must change at least one fact field")
        previous_confirmation = latest
        if previous_confirmation is not None:
            if previous_confirmation.confirmation_id not in self._superseded_confirmation_ids:
                self._superseded_confirmation_ids.append(previous_confirmation.confirmation_id)
        operation_id = self._next_operation_id(request, candidate_id)
        confirmation = ConfirmedFact(
            confirmation_id=_stable_id("cf", candidate_id, corrected.event_id, corrected.revision, "correct"),
            candidate_id=candidate_id,
            fact=corrected,
            action="correct",
            confirmed_at=corrected.updated_at,
            verification_turn_id=request.response_turn_id,
            verification_operation_id=operation_id,
            supersedes_confirmation_id=(
                None if previous_confirmation is None else previous_confirmation.confirmation_id
            ),
        )
        self._confirmed.append(confirmation)
        self._candidate_status[candidate_id] = "user_corrected"
        if candidate_id in self._denied_candidate_ids:
            self._denied_candidate_ids.remove(candidate_id)
        self._record(
            request,
            candidate_id,
            previous_confirmation,
            confirmation,
            corrected_fields,
            operation_id=operation_id,
        )

    def _corrected_fact(
        self,
        previous: EventFact,
        correction: Mapping[str, Any] | EventFact | None,
    ) -> EventFact:
        if correction is None:
            raise ValidationError("correct action requires correction fields")
        if isinstance(correction, EventFact):
            values = {
                field_name: getattr(correction, field_name)
                for field_name in _CORRECTABLE_FACT_FIELDS
            }
        elif isinstance(correction, Mapping):
            wrapper_keys = [key for key in correction if key in {"fact", "event_fact"}]
            if wrapper_keys:
                if len(wrapper_keys) != 1 or len(correction) != 1:
                    raise ValidationError(
                        "correction wrapper must contain only one of 'fact' or 'event_fact'"
                    )
                nested = correction[wrapper_keys[0]]
            else:
                nested = correction
            if isinstance(nested, EventFact):
                values = {
                    field_name: getattr(nested, field_name)
                    for field_name in _CORRECTABLE_FACT_FIELDS
                }
            elif isinstance(nested, Mapping):
                values = {}
                for field_name, field_value in nested.items():
                    canonical_name = _CORRECTION_FIELD_ALIASES.get(field_name, field_name)
                    if canonical_name in values:
                        raise ValidationError(
                            f"correction contains duplicate field alias: {field_name}"
                        )
                    values[canonical_name] = field_value
            else:
                raise ValidationError("correct action requires an object of correction fields")
        else:  # pragma: no cover - FactVerificationRequest validates this
            raise ValidationError("correct action requires an object")
        unknown = [key for key in values if key not in _CORRECTABLE_FACT_FIELD_SET]
        if unknown:
            rendered = ", ".join(repr(key) for key in unknown)
            raise ValidationError(f"correction contains unsupported fact fields: {rendered}")
        if not values:
            raise ValidationError("correct action requires at least one correction field")
        merged = previous.to_dict(include_raw_narrative=True)
        merged.update(values)
        merged["event_id"] = _stable_id("event", previous.event_id, previous.revision + 1)
        merged["revision"] = previous.revision + 1
        merged["verification_status"] = "user_corrected"
        merged["supersedes_event_id"] = previous.event_id
        merged["updated_at"] = _now()
        return EventFact.from_dict(merged)

    def _active_for_candidate(self, candidate_id: str) -> ConfirmedFact | None:
        return next(
            (
                item
                for item in self.confirmed_facts.active_facts()
                if item.candidate_id == candidate_id
            ),
            None,
        )

    def _latest_for_candidate(self, candidate_id: str) -> ConfirmedFact | None:
        return next(
            (
                item
                for item in reversed(self._confirmed)
                if item.candidate_id == candidate_id
            ),
            None,
        )

    def _next_operation_id(self, request: FactVerificationRequest, candidate_id: str) -> str:
        operation_id = request.operation_id or _stable_id(
            "fv",
            candidate_id,
            request.action,
            self._ledger_version + 1,
        )
        if any(item.operation_id == operation_id for item in self._verification_history):
            raise ValidationError("fact verification operation_id already exists")
        return operation_id

    def _record(
        self,
        request: FactVerificationRequest,
        candidate_id: str,
        previous: ConfirmedFact | None,
        resulting: ConfirmedFact | None,
        corrected_fields: tuple[str, ...],
        *,
        operation_id: str | None = None,
    ) -> None:
        operation_id = operation_id or self._next_operation_id(request, candidate_id)
        if any(item.operation_id == operation_id for item in self._verification_history):
            raise ValidationError("fact verification operation_id already exists")
        self._ledger_version += 1
        self._verification_history.append(
            FactVerification(
                operation_id=operation_id,
                candidate_id=candidate_id,
                action=request.action,
                recorded_at=_now(),
                response_turn_id=request.response_turn_id,
                previous_fact_id=None if previous is None else previous.event_id,
                resulting_fact_id=None if resulting is None else resulting.event_id,
                corrected_fields=corrected_fields,
            )
        )

    def to_dict(self, *, include_raw_narrative: bool = True) -> dict[str, Any]:
        return {
            "schema_version": FACT_SCHEMA_VERSION,
            "candidates": [
                candidate.to_dict(include_raw_narrative=include_raw_narrative)
                for candidate in self._candidates.values()
            ],
            "candidate_statuses": dict(self._candidate_status),
            "confirmed_facts": self.confirmed_facts.to_dict(
                include_raw_narrative=include_raw_narrative
            ),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "FactVerifier":
        if not isinstance(value, Mapping):
            raise SchemaError("fact verifier state must be an object")
        if value.get("schema_version") != FACT_SCHEMA_VERSION:
            raise SchemaError("unsupported fact verifier schema_version")
        statuses = value.get("candidate_statuses")
        if not isinstance(statuses, Mapping):
            raise SchemaError("fact verifier state requires candidate_statuses")
        confirmed_value = value.get("confirmed_facts", {})
        verifier = cls(
            candidates=tuple(FactCandidate.from_dict(item) for item in value.get("candidates", ())),
            confirmed_facts=ConfirmedFacts.from_dict(confirmed_value),
        )
        candidate_by_id = {item.candidate_id: item for item in verifier.candidates}
        operations_by_id = {
            item.operation_id: item for item in verifier.confirmed_facts.verification_history
        }
        for confirmed in verifier.confirmed_facts.all_facts():
            candidate = candidate_by_id.get(confirmed.candidate_id)
            if candidate is None:
                raise ValidationError("confirmed fact candidate is not registered")
            for field_name in (
                "source_turns",
                "conversation_id",
                "raw_narrative",
                "evidence_grade",
            ):
                if getattr(confirmed.fact, field_name) != getattr(candidate.fact, field_name):
                    raise ValidationError(
                        f"confirmed fact {field_name} does not match candidate provenance"
                    )
            if confirmed.action == "correct" and confirmed.supersedes_confirmation_id is None:
                operation = operations_by_id[confirmed.verification_operation_id]
                if confirmed.fact.supersedes_event_id != candidate.fact.event_id:
                    raise ValidationError("initial correction must supersede the candidate event")
                if confirmed.fact.revision != candidate.fact.revision + 1:
                    raise ValidationError("initial correction revision is not derived")
                expected_event_id = _stable_id(
                    "event", candidate.fact.event_id, candidate.fact.revision + 1
                )
                if confirmed.fact.event_id != expected_event_id:
                    raise ValidationError("initial correction event ID is not derived")
                expected_fields = tuple(
                    field_name
                    for field_name in _CORRECTABLE_FACT_FIELDS
                    if getattr(confirmed.fact, field_name) != getattr(candidate.fact, field_name)
                )
                if operation.corrected_fields != expected_fields:
                    raise ValidationError("initial correction fields do not match candidate diff")
        expected_statuses: dict[str, str] = {}
        active_by_candidate = {
            item.candidate_id: item
            for item in verifier.confirmed_facts.active_facts()
        }
        denied = set(verifier.confirmed_facts.denied_candidate_ids)
        for candidate in verifier.candidates:
            if candidate.candidate_id in denied:
                expected_statuses[candidate.candidate_id] = "user_denied"
            elif candidate.candidate_id in active_by_candidate:
                expected_statuses[candidate.candidate_id] = active_by_candidate[
                    candidate.candidate_id
                ].fact.verification_status
            else:
                expected_statuses[candidate.candidate_id] = "candidate"
        normalized_statuses = {str(key): str(status) for key, status in statuses.items()}
        if normalized_statuses != expected_statuses:
            raise ValidationError("fact verifier candidate statuses are not derivable")
        verifier._candidate_status = normalized_statuses
        return verifier


def _candidate_values(
    candidates: FactCandidates | FactCandidate | Iterable[FactCandidate],
) -> tuple[FactCandidate, ...]:
    if isinstance(candidates, FactCandidates):
        return candidates.candidates
    if isinstance(candidates, FactCandidate):
        return (candidates,)
    if isinstance(candidates, (str, bytes, bytearray)):
        raise SchemaError("candidates must contain FactCandidate values")
    try:
        values = tuple(candidates)
    except TypeError as exc:
        raise SchemaError("candidates must contain FactCandidate values") from exc
    if any(not isinstance(item, FactCandidate) for item in values):
        raise SchemaError("candidates must contain FactCandidate values")
    return values


def _verification_requests(
    value: FactVerificationRequest | Mapping[str, Any] | Iterable[Any] | str,
    candidate_ids: tuple[str, ...],
) -> tuple[FactVerificationRequest, ...]:
    if isinstance(value, (FactVerificationRequest, Mapping, str)):
        values: tuple[Any, ...] = (value,)
    elif isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray)):
        try:
            values = tuple(value)
        except TypeError as exc:
            raise SchemaError("user fact response must be an object or list") from exc
    else:
        raise SchemaError("user fact response must be an object or list")
    requests: list[FactVerificationRequest] = []
    for index, item in enumerate(values):
        request = FactVerificationRequest.from_value(item)
        if request.candidate_id is None and len(values) > 1 and index < len(candidate_ids):
            request = replace(request, candidate_id=candidate_ids[index])
        requests.append(request)
    return tuple(requests)


__all__ = ["FactExtractor", "FactVerifier", "validate_audit_consistency"]
