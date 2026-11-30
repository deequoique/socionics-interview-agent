"""Deterministic evidence scoring and convergence rules.

This module deliberately contains no provider, tool, or persistence code.  It
owns the small domain operation shared by scoring policies: validating an
evidence-backed candidate update, applying it atomically to a ``RunState``,
and deriving a convergence snapshot from the resulting ledger.

The scores in this module are ordinal experiment values.  They are not
probabilities and must not be compared across respondents without a later
calibration study.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from typing import Any, Mapping, Sequence

from .constants import SCORE_DELTA_VALUES, SOCIONICS_TYPES
from .errors import SchemaError, ValidationError
from .schemas import (
    CandidateState,
    CandidateUpdate,
    ConvergenceSnapshot,
    EvidenceItem,
    RunState,
    ScoreApplication,
)


class EvidenceScoringError(ValidationError):
    """A safe, stable error raised by scoring-domain validation."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.public_message = message
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class EvidenceScoringConfig:
    """Frozen scoring/convergence settings included in checkpoint identity."""

    score_deltas: tuple[int, ...] = SCORE_DELTA_VALUES
    min_leader_score: int = 3
    min_margin: int = 2
    min_stable_batches: int = 2

    def __post_init__(self) -> None:
        values = tuple(self.score_deltas)
        if not values:
            raise ValueError("score_deltas must not be empty")
        if any(
            not isinstance(value, int) or isinstance(value, bool)
            for value in values
        ):
            raise ValueError("score_deltas must contain integers")
        if tuple(dict.fromkeys(values)) != values:
            raise ValueError("score_deltas must contain unique values")
        if any(value not in SCORE_DELTA_VALUES for value in values):
            raise ValueError("score_deltas contains an unsupported value")
        for name in ("min_leader_score", "min_margin", "min_stable_batches"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        object.__setattr__(self, "score_deltas", values)

    def to_dict(self) -> dict[str, Any]:
        return {
            "score_deltas": list(self.score_deltas),
            "min_leader_score": self.min_leader_score,
            "min_margin": self.min_margin,
            "min_stable_batches": self.min_stable_batches,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any] | None) -> "EvidenceScoringConfig":
        if value is None:
            return cls()
        if not isinstance(value, Mapping):
            raise SchemaError("scoring config must be an object")
        return cls(
            score_deltas=tuple(value.get("score_deltas", SCORE_DELTA_VALUES)),
            min_leader_score=value.get("min_leader_score", 3),
            min_margin=value.get("min_margin", 2),
            min_stable_batches=value.get("min_stable_batches", 2),
        )


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _stable_id(prefix: str, value: Any) -> str:
    return f"{prefix}_{hashlib.sha256(_canonical_json(value).encode('utf-8')).hexdigest()[:24]}"


def _candidate_score(candidate: CandidateState) -> float:
    # CandidateState validates this already; keeping the conversion here
    # makes sorting and JSON output deterministic for int-valued scores.
    return float(candidate.score)


class EvidenceScoringRules:
    """Shared validation, score application, and convergence derivation."""

    def __init__(self, config: EvidenceScoringConfig | None = None) -> None:
        self.config = config or EvidenceScoringConfig()

    def semantic_config(self) -> dict[str, Any]:
        return self.config.to_dict()

    def derive_system_score_delta(self, evidence: Sequence[EvidenceItem]) -> int:
        """Derive a conservative score from one answer's directional evidence."""

        directional = [item for item in evidence if item.effect != "ambiguous"]
        effects = {item.effect for item in directional}
        if not directional or len(effects) != 1:
            return 0
        desired = max(2 if item.strength == "strong" else 1 for item in directional)
        sign = 1 if effects == {"supports"} else -1
        allowed = [
            value
            for value in self.config.score_deltas
            if value != 0 and (value > 0) == (sign > 0)
        ]
        if not allowed:
            return 0
        return min(allowed, key=lambda value: (abs(abs(value) - desired), abs(value)))

    def validate_update(self, state: RunState, update: CandidateUpdate) -> None:
        """Validate one update without mutating ``state``.

        Every condition is checked before any update in a tool call is
        applied.  The executor therefore gets all-or-nothing score
        transactions even when the second candidate update is invalid.
        """

        candidate = state.candidate_ledger.get(update.candidate_type)
        if candidate is None:
            raise EvidenceScoringError(
                "unknown_candidate",
                "candidate type is not in the 16-type ledger",
            )
        refs = tuple(update.support_evidence_ids) + tuple(update.counter_evidence_ids)
        if len(refs) != len(set(refs)):
            raise EvidenceScoringError(
                "duplicate_evidence_reference",
                "one evidence item may be referenced only once per update",
            )
        if set(update.support_evidence_ids) & set(update.counter_evidence_ids):
            raise EvidenceScoringError(
                "conflicting_evidence_use",
                "one evidence item cannot be both support and counterevidence",
            )
        evidence_values = []
        for evidence_id in refs:
            evidence = state.evidence_ledger.get(evidence_id)
            if evidence is None:
                raise EvidenceScoringError("unknown_evidence", "candidate update cites unknown evidence")
            if update.candidate_type not in evidence.candidate_scope:
                raise EvidenceScoringError(
                    "evidence_scope_mismatch",
                    "candidate is outside the cited evidence scope",
                )
            if evidence.answer_id not in set(state.answered_answer_ids):
                raise EvidenceScoringError(
                    "unverifiable_evidence",
                    "candidate update cites an unavailable answer",
                )
            evidence_values.append(evidence)
        if any(e.effect != "supports" for e in (state.evidence_ledger[eid] for eid in update.support_evidence_ids)):
            raise EvidenceScoringError(
                "evidence_effect_mismatch",
                "support evidence must have a supports effect",
            )
        if any(e.effect != "contradicts" for e in (state.evidence_ledger[eid] for eid in update.counter_evidence_ids)):
            raise EvidenceScoringError(
                "evidence_effect_mismatch",
                "counterevidence must have a contradicts effect",
            )
        if update.score_delta not in self.config.score_deltas:
            raise EvidenceScoringError("invalid_score_delta", "score delta is not allowed by this policy")

        if update.score_delta > 0:
            if not update.support_evidence_ids or update.counter_evidence_ids:
                raise EvidenceScoringError(
                    "score_evidence_mismatch",
                    "a positive score delta requires support evidence only",
                )
        elif update.score_delta < 0:
            if not update.counter_evidence_ids or update.support_evidence_ids:
                raise EvidenceScoringError(
                    "score_evidence_mismatch",
                    "a negative score delta requires counterevidence only",
                )

        # Multiple distinct observations from the same answer may ground one
        # atomic score application.  ``apply_candidate_updates`` collapses
        # their answer IDs and records the candidate/source pair once.  The
        # consumed-answer check below still rejects a later scoring call for
        # that same candidate and source answer.
        answer_ids = [e.answer_id for e in evidence_values]
        consumed_answers = set(candidate.scored_answer_ids)
        if update.score_delta and consumed_answers.intersection(answer_ids):
            raise EvidenceScoringError(
                "already_scored_answer",
                "candidate/source answer has already been scored",
            )

        previously_used = set(candidate.support_evidence_ids) | set(candidate.counter_evidence_ids)
        next_status = update.status or candidate.status
        next_tier = update.tier or candidate.tier
        state_change = (
            next_status != candidate.status
            or next_tier != candidate.tier
            or update.score_delta != 0
            or bool(set(refs) - previously_used)
            or bool(update.unresolved_questions)
        )
        if state_change and not refs:
            raise EvidenceScoringError(
                "ungrounded_update",
                "candidate state changes require evidence",
            )
        if state_change and not update.reason:
            raise EvidenceScoringError(
                "unjustified_update",
                "candidate state changes require a reason",
            )
        if candidate.status == "soft_excluded" and next_status not in {"soft_excluded", "reintroduced"}:
            raise EvidenceScoringError(
                "invalid_recovery",
                "soft-excluded candidates need explicit reintroduction",
            )
        if candidate.status not in {"soft_excluded", "reintroduced"} and next_status == "reintroduced":
            raise EvidenceScoringError(
                "invalid_recovery",
                "reintroduced requires a prior soft exclusion",
            )

    def apply_candidate_updates(
        self,
        state: RunState,
        updates: Sequence[CandidateUpdate],
        *,
        call_id: str,
        turn: int,
    ) -> dict[str, Any]:
        """Validate and atomically apply candidate updates to ``state``."""

        if not updates:
            raise EvidenceScoringError("invalid_arguments", "changes must not be empty")
        seen: set[str] = set()
        for update in updates:
            if update.candidate_type in seen:
                raise EvidenceScoringError(
                    "duplicate_candidate_update",
                    "candidate may be changed once per call",
                )
            seen.add(update.candidate_type)
            self.validate_update(state, update)

        batch = state.current_batch
        turn_state = getattr(state, "current_turn", None)
        # ScoreApplication keeps ``batch_id`` for legacy checkpoint
        # compatibility; a single-turn run stores its durable turn identity
        # in the same field and exposes ``turn_id`` as an alias.
        batch_id = (
            batch.batch_id
            if batch is not None
            else getattr(turn_state, "turn_id", None)
        )
        if batch_id is None:
            raise EvidenceScoringError(
                "missing_analysis_identity",
                "a score application requires a current batch or assessment turn",
            )
        changed: list[str] = []
        revisions: list[dict[str, Any]] = []
        applications: list[dict[str, Any]] = []
        for update in updates:
            candidate = state.candidate_ledger[update.candidate_type]
            before = candidate.clone()
            evidence_ids = tuple(dict.fromkeys(update.support_evidence_ids + update.counter_evidence_ids))
            answer_ids = tuple(
                sorted({state.evidence_ledger[evidence_id].answer_id for evidence_id in evidence_ids})
            )
            for evidence_id in update.support_evidence_ids:
                if evidence_id not in candidate.support_evidence_ids:
                    candidate.support_evidence_ids.append(evidence_id)
            for evidence_id in update.counter_evidence_ids:
                if evidence_id not in candidate.counter_evidence_ids:
                    candidate.counter_evidence_ids.append(evidence_id)
            if update.status is not None:
                candidate.status = update.status
            if update.tier is not None:
                candidate.tier = update.tier
            if update.unresolved_questions:
                candidate.unresolved_questions = list(dict.fromkeys(update.unresolved_questions))
            if update.reason is not None:
                candidate.exclusion_reason = update.reason
            if update.score_delta:
                candidate.score += update.score_delta
                candidate.scored_evidence_ids.extend(
                    evidence_id
                    for evidence_id in evidence_ids
                    if evidence_id not in candidate.scored_evidence_ids
                )
                candidate.scored_answer_ids.extend(
                    answer_id
                    for answer_id in answer_ids
                    if answer_id not in candidate.scored_answer_ids
                )
            candidate.last_updated_turn = turn
            if candidate.to_dict(include_reasoning=True) == before.to_dict(include_reasoning=True):
                continue
            changed.append(candidate.candidate_type)
            revision = {
                "turn_index": turn,
                "candidate_type": candidate.candidate_type,
                "before_status": before.status,
                "after_status": candidate.status,
                "before_tier": before.tier,
                "after_tier": candidate.tier,
                "before_score": before.score,
                "after_score": candidate.score,
                "score_delta": update.score_delta,
                "evidence_ids": sorted(evidence_ids),
                "reason": update.reason,
                "tool_call_id": call_id,
            }
            state.revision_history.append(revision)
            revisions.append(revision)
            if update.score_delta:
                application = ScoreApplication.from_dict({
                    "application_id": _stable_id(
                        "score",
                        {
                            "run_id": state.run_id,
                            "candidate_type": candidate.candidate_type,
                            "tool_call_id": call_id,
                            "answer_ids": list(answer_ids),
                        },
                    ),
                    "candidate_type": candidate.candidate_type,
                    "score_delta": update.score_delta,
                    "answer_ids": list(answer_ids),
                    "evidence_ids": sorted(evidence_ids),
                    "batch_id": batch_id,
                    "tool_call_id": call_id,
                    "committed_sequence": turn,
                    "score_before": before.score,
                    "score_after": candidate.score,
                    "reason": update.reason,
                })
                state.score_application_history.append(application)
                applications.append(application.to_dict(include_reasoning=True))
        state.phase = "analyzing"
        return {
            "changed_candidate_types": changed,
            "revisions": revisions,
            "score_applications": applications,
        }

    def _latest_snapshot(self, state: RunState) -> Mapping[str, Any] | None:
        if not state.convergence_history:
            return None
        return state.convergence_history[-1]

    def derive_convergence(
        self,
        state: RunState,
        *,
        batch_id: str | None = None,
        answered_question_count: int | None = None,
    ) -> dict[str, Any]:
        """Derive one deterministic convergence snapshot from current state."""

        candidates = tuple(state.candidate_ledger.values())
        highest = max((_candidate_score(candidate) for candidate in candidates), default=0.0)
        leaders = tuple(
            candidate.candidate_type
            for candidate in candidates
            if _candidate_score(candidate) == highest
        )
        leader_type = leaders[0] if len(leaders) == 1 else None
        runner_scores = [
            _candidate_score(candidate)
            for candidate in candidates
            if candidate.candidate_type not in leaders
        ]
        # A tie is itself the runner-up: showing the lower non-leader score
        # would make a tie look like it has a positive margin in audit logs.
        if leader_type is None:
            runner_up_score = highest
            margin = 0.0
        else:
            runner_up_score = max(runner_scores) if runner_scores else None
            margin = None if runner_up_score is None else highest - runner_up_score
        ranking = tuple(state.candidate_ranking)
        if not ranking:
            # A ranking is optional while convergence is being measured.  A
            # ThresholdStopPolicy still requires a complete ranking at
            # finalization; leaving it out of this predicate lets a policy
            # recognize the score threshold first and then request the
            # explicit model ranking in its finalizing phase.
            ranking_aligned = None
        else:
            ranking_aligned = leader_type is not None and ranking[0] == leader_type

        # Stability is meaningful only for a unique, active, aligned leader.
        # A reintroduced/weak/excluded candidate must establish a fresh
        # stable run; it cannot inherit continuity from before its status
        # changed.  A low score or a narrow margin may remain a useful
        # longitudinal signal, so those blockers intentionally do not reset
        # the counter.
        stable_eligible = (
            leader_type is not None
            and state.candidate_ledger[leader_type].status == "active"
            and ranking_aligned is not False
        )
        previous = self._latest_snapshot(state)
        previous_leader = previous.get("leader_type") if previous else None
        if not stable_eligible:
            stable_batches = 0
        elif leader_type == previous_leader:
            stable_batches = int(previous.get("stable_leader_batches", 0)) + 1
        else:
            stable_batches = 1

        blockers: list[str] = []
        if len(leaders) != 1:
            blockers.append("leader_not_unique")
        if leader_type is not None:
            leader_status = state.candidate_ledger[leader_type].status
            if leader_status == "soft_excluded":
                blockers.append("leader_excluded")
            elif leader_status != "active":
                blockers.append("leader_not_active")
        if highest < self.config.min_leader_score:
            blockers.append("leader_score_below_threshold")
        if margin is None or margin < self.config.min_margin:
            blockers.append("margin_below_threshold")
        if stable_batches < self.config.min_stable_batches:
            blockers.append("stable_batches_below_threshold")
        if ranking_aligned is False:
            blockers.append("ranking_top1_mismatch")

        snapshot = {
            "convergence_id": _stable_id(
                "convergence",
                {"run_id": state.run_id, "batch_id": batch_id},
            ),
            "batch_id": batch_id,
            "answered_question_count": (
                len(state.answered_question_ids)
                if answered_question_count is None
                else answered_question_count
            ),
            "leader_type": leader_type,
            "leader_score": highest,
            "runner_up_score": runner_up_score,
            "margin": margin,
            "tied_leaders": list(leaders) if len(leaders) > 1 else [],
            "stable_leader_batches": stable_batches,
            "ranking_aligned": ranking_aligned,
            "threshold_reached": not blockers,
            "blockers": blockers,
        }
        return snapshot

    def record_convergence(
        self,
        state: RunState,
        *,
        batch_id: str,
        answered_question_count: int | None = None,
    ) -> dict[str, Any]:
        """Append one snapshot per analyzed batch and return it idempotently."""

        for snapshot in state.convergence_history:
            if snapshot.get("batch_id") == batch_id:
                return snapshot
        snapshot = self.derive_convergence(
            state,
            batch_id=batch_id,
            answered_question_count=answered_question_count,
        )
        snapshot_value = ConvergenceSnapshot.from_dict(snapshot)
        state.convergence_history.append(snapshot_value)
        self._sync_first_convergence(state)
        return snapshot_value

    @staticmethod
    def _sync_first_convergence(state: RunState) -> None:
        """Keep the denormalized first event aligned with current history."""

        first = next(
            (snapshot for snapshot in state.convergence_history if snapshot.get("threshold_reached") is True),
            None,
        )
        state.first_convergence = None if first is None else deepcopy(first)

    def refresh_convergence(
        self,
        state: RunState,
        *,
        batch_id: str,
        answered_question_count: int | None = None,
    ) -> dict[str, Any]:
        """Refresh a batch snapshot after a later same-batch analysis action.

        A provider may submit ``revise_candidates`` and
        ``set_current_ranking`` as separate ordered calls in one response.
        The first action is sufficient to close the durable analysis gate, but
        the final convergence decision must see the latest score *and* latest
        ranking.  Replacing the existing snapshot keeps one stable event per
        batch while avoiding a false ranking-conflict snapshot.
        """

        index = next(
            (index for index, item in enumerate(state.convergence_history) if item.get("batch_id") == batch_id),
            None,
        )
        if index is None:
            return self.record_convergence(
                state,
                batch_id=batch_id,
                answered_question_count=answered_question_count,
            )
        prior_history = state.convergence_history
        try:
            # Stability compares only to the immediately preceding batch, not
            # the stale snapshot being replaced.
            state.convergence_history = prior_history[:index]
            snapshot = self.derive_convergence(
                state,
                batch_id=batch_id,
                answered_question_count=answered_question_count,
            )
        finally:
            state.convergence_history = prior_history
        snapshot_value = ConvergenceSnapshot.from_dict(snapshot)
        state.convergence_history[index] = snapshot_value
        self._sync_first_convergence(state)
        return snapshot_value

    def latest_summary(self, state: RunState) -> dict[str, Any]:
        """Return safe score/convergence state for ``inspect_state``."""

        snapshot = self._latest_snapshot(state)
        if snapshot is None:
            snapshot = self.derive_convergence(state)
        return {
            "candidate_scores": {
                candidate_type: candidate.score
                for candidate_type, candidate in state.candidate_ledger.items()
                if candidate.score != 0
            },
            "scored_answer_ids_by_candidate": {
                candidate_type: list(candidate.scored_answer_ids)
                for candidate_type, candidate in state.candidate_ledger.items()
                if candidate.scored_answer_ids
            },
            "scored_evidence_ids_by_candidate": {
                candidate_type: list(candidate.scored_evidence_ids)
                for candidate_type, candidate in state.candidate_ledger.items()
                if candidate.scored_evidence_ids
            },
            "score_summary": deepcopy(
                snapshot.to_dict() if isinstance(snapshot, ConvergenceSnapshot) else dict(snapshot)
            ),
            "score_application_count": len(state.score_application_history),
            "convergence_count": len(state.convergence_history),
            "first_convergence": (
                None
                if state.first_convergence is None
                else state.first_convergence.to_dict()
                if isinstance(state.first_convergence, ConvergenceSnapshot)
                else deepcopy(state.first_convergence)
            ),
        }

    @staticmethod
    def leader_reversal_count(state: RunState) -> int:
        leaders = [
            snapshot.get("leader_type")
            for snapshot in state.convergence_history
            if snapshot.get("leader_type") is not None
        ]
        return sum(1 for before, after in zip(leaders, leaders[1:]) if before != after)


__all__ = [
    "EvidenceScoringConfig",
    "EvidenceScoringError",
    "EvidenceScoringRules",
]
