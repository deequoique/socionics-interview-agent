"""Evaluation helpers that are intentionally separate from the Agent flow."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from .constants import SOCIONICS_TYPES
from .errors import DataValidationError
from .schemas import CandidateState, RunResult, TurnRecord


@dataclass(frozen=True, slots=True)
class RunScore:
    """One evaluator-side score; the reference label is hidden by default."""

    run_id: str
    reference_type: str
    top1_hit: bool
    top3_hit: bool
    top4_hit: bool
    predicted_type: str
    denominator: int = 1
    # ``None`` means that the execution did not persist per-turn snapshots.
    # An empty tuple is reserved for a real snapshot stream with no points
    # (for example, a stream containing only zero-answer turns).  Keeping the
    # distinction prevents the evaluator from treating a missing history as a
    # clean trajectory.
    label_survival: tuple[tuple[int, bool, bool, bool], ...] | None = None
    first_wrong_exclusion_turn: int | None = None
    first_outside_top4_turn: int | None = None
    first_would_stop_question_count: int | None = None
    reference_recovery_turn: int | None = None
    candidate_recovery_turns: tuple[tuple[str, int], ...] | None = None
    final_stable_question_count: int | None = None

    @classmethod
    def from_dict(cls, value: Mapping[str, Any], *, reference_type: str | None = None) -> "RunScore":
        """Restore a private score record without accepting an incomplete ranking.

        Pair files are evaluator-owned artifacts.  Keeping deserialization next
        to the value object makes resume validation use the same rules as a
        newly-computed score instead of trusting JSON written by an interrupted
        process.
        """

        if not isinstance(value, Mapping):
            raise DataValidationError("run score must be an object")
        resolved_reference = reference_type or value.get("reference_type")
        if resolved_reference not in SOCIONICS_TYPES:
            raise DataValidationError("private run score is missing reference_type")
        run_id = value.get("run_id")
        predicted_type = value.get("predicted_type")
        if not isinstance(run_id, str) or not run_id:
            raise DataValidationError("private run score is missing run_id")
        if predicted_type not in SOCIONICS_TYPES:
            raise DataValidationError("private run score predicted_type is invalid")
        denominator = value.get("denominator", 1)
        if not isinstance(denominator, int) or isinstance(denominator, bool) or denominator < 1:
            raise DataValidationError("private run score denominator is invalid")
        for name in ("top1_hit", "top3_hit", "top4_hit"):
            if not isinstance(value.get(name), bool):
                raise DataValidationError(f"private run score {name} must be boolean")
        raw_survival = value.get("label_survival")
        survival = None if raw_survival is None else []
        if raw_survival is not None:
            if not isinstance(raw_survival, Sequence) or isinstance(raw_survival, (str, bytes)):
                raise DataValidationError("label survival must be a list or null")
            for item in raw_survival:
                if not isinstance(item, Mapping):
                    raise DataValidationError("label survival entry is invalid")
                survival.append(
                    (
                        int(item.get("answered_question_count")),
                        bool(item.get("top2")),
                        bool(item.get("top3")),
                        bool(item.get("top4")),
                    )
                )
        raw_recoveries = value.get("candidate_recovery_turns")
        recoveries = None if raw_recoveries is None else []
        if raw_recoveries is not None:
            if not isinstance(raw_recoveries, Sequence) or isinstance(raw_recoveries, (str, bytes)):
                raise DataValidationError("candidate recovery turns must be a list or null")
            for item in raw_recoveries:
                if not isinstance(item, Mapping):
                    raise DataValidationError("candidate recovery entry is invalid")
                recoveries.append((str(item.get("candidate_type")), int(item.get("turn_index"))))
        return cls(
            run_id=run_id,
            reference_type=resolved_reference,
            top1_hit=value["top1_hit"],
            top3_hit=value["top3_hit"],
            top4_hit=value["top4_hit"],
            predicted_type=predicted_type,
            denominator=denominator,
            label_survival=None if survival is None else tuple(survival),
            first_wrong_exclusion_turn=value.get("first_wrong_exclusion_turn"),
            first_outside_top4_turn=value.get("first_outside_top4_turn"),
            first_would_stop_question_count=value.get("first_would_stop_question_count"),
            reference_recovery_turn=value.get("reference_recovery_turn"),
            candidate_recovery_turns=None if recoveries is None else tuple(recoveries),
            final_stable_question_count=value.get("final_stable_question_count"),
        )

    def to_dict(self, *, include_reference: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "run_id": self.run_id,
            "top1_hit": self.top1_hit,
            "top3_hit": self.top3_hit,
            "top4_hit": self.top4_hit,
            "predicted_type": self.predicted_type,
            "denominator": self.denominator,
            "label_survival": (
                None
                if self.label_survival is None
                else [
                    {
                        "answered_question_count": count,
                        "top2": top2,
                        "top3": top3,
                        "top4": top4,
                    }
                    for count, top2, top3, top4 in self.label_survival
                ]
            ),
            "first_wrong_exclusion_turn": self.first_wrong_exclusion_turn,
            "first_outside_top4_turn": self.first_outside_top4_turn,
            "first_would_stop_question_count": self.first_would_stop_question_count,
            "reference_recovery_turn": self.reference_recovery_turn,
            "candidate_recovery_turns": (
                None
                if self.candidate_recovery_turns is None
                else [
                    {"candidate_type": candidate_type, "turn_index": turn_index}
                    for candidate_type, turn_index in self.candidate_recovery_turns
                ]
            ),
            "final_stable_question_count": self.final_stable_question_count,
        }
        if include_reference:
            result["reference_type"] = self.reference_type
        return result


def _top_codes(candidates: Sequence[CandidateState] | Sequence[str], count: int) -> tuple[str, ...]:
    result: list[str] = []
    for candidate in candidates:
        code = candidate if isinstance(candidate, str) else candidate.candidate_type
        result.append(code)
    return tuple(result[:count])


def _final_stable_question_count(turns: Sequence[TurnRecord]) -> int | None:
    """Return the earliest question count whose Top-4 never changes again."""

    comparable = [turn for turn in turns if turn.answered_question_count > 0]
    if not comparable:
        return None
    final_top4 = comparable[-1].top_candidates[:4]
    for index, turn in enumerate(comparable):
        if turn.top_candidates[:4] == final_top4 and all(
            later.top_candidates[:4] == final_top4 for later in comparable[index:]
        ):
            return turn.answered_question_count
    return None


def score_run(result: RunResult, reference_type: str) -> RunScore:
    """Score a completed Agent run against an evaluator-only reference label."""

    if reference_type not in SOCIONICS_TYPES:
        raise DataValidationError("reference_type is outside the 16-type label space")
    if result.report is None:
        raise DataValidationError("cannot score a failed Agent run")
    top = tuple(result.report.candidate_ranking)
    if len(top) != len(SOCIONICS_TYPES) or set(top) != set(SOCIONICS_TYPES):
        raise DataValidationError("Agent report must contain a complete explicit candidate ranking")
    survival: list[tuple[int, bool, bool, bool]] = []
    first_wrong_exclusion: int | None = None
    first_outside_top4: int | None = None
    first_would_stop: int | None = None
    reference_recovery_turn: int | None = None
    candidate_recovery_turns: list[tuple[str, int]] = []
    previous_statuses: dict[str, str] = {}
    for turn in result.turns:
        if turn.answered_question_count > 0:
            top2 = reference_type in turn.top_candidates[:2]
            top3 = reference_type in turn.top_candidates[:3]
            top4 = reference_type in turn.top_candidates[:4]
            survival.append((turn.answered_question_count, top2, top3, top4))
            if not top4 and first_outside_top4 is None:
                first_outside_top4 = turn.turn_index
            if turn.candidate_statuses.get(reference_type) == "soft_excluded" and first_wrong_exclusion is None:
                first_wrong_exclusion = turn.turn_index
        for candidate_type, status in turn.candidate_statuses.items():
            previous_status = previous_statuses.get(candidate_type)
            if previous_status == "soft_excluded" and status == "reintroduced":
                candidate_recovery_turns.append((candidate_type, turn.turn_index))
                if candidate_type == reference_type and reference_recovery_turn is None:
                    reference_recovery_turn = turn.turn_index
        previous_statuses = dict(turn.candidate_statuses)
        if turn.agent_would_stop and first_would_stop is None:
            first_would_stop = turn.answered_question_count
    has_turn_snapshots = bool(result.turns)
    return RunScore(
        run_id=result.run_id,
        reference_type=reference_type,
        top1_hit=reference_type in top[:1],
        top3_hit=reference_type in top[:3],
        top4_hit=reference_type in top[:4],
        predicted_type=top[0],
        label_survival=tuple(survival) if has_turn_snapshots else None,
        first_wrong_exclusion_turn=first_wrong_exclusion,
        first_outside_top4_turn=first_outside_top4,
        first_would_stop_question_count=first_would_stop,
        reference_recovery_turn=reference_recovery_turn,
        candidate_recovery_turns=(
            tuple(candidate_recovery_turns) if has_turn_snapshots else None
        ),
        final_stable_question_count=(
            _final_stable_question_count(result.turns) if has_turn_snapshots else None
        ),
    )


def score_baseline(
    *,
    run_id: str,
    candidate_ranking: Sequence[str] | None = None,
    top_candidates: Sequence[str] | None = None,
    reference_type: str,
) -> RunScore:
    """Score B0/B1 output without importing baseline internals into the flow."""

    if reference_type not in SOCIONICS_TYPES:
        raise DataValidationError("reference_type is outside the 16-type label space")
    if candidate_ranking is not None and top_candidates is not None and tuple(candidate_ranking) != tuple(top_candidates):
        raise DataValidationError("candidate_ranking and top_candidates disagree")
    top = tuple(candidate_ranking if candidate_ranking is not None else (top_candidates or ()))
    if len(top) != len(SOCIONICS_TYPES) or set(top) != set(SOCIONICS_TYPES):
        raise DataValidationError("baseline output must contain a complete explicit candidate ranking")
    return RunScore(
        run_id=run_id,
        reference_type=reference_type,
        top1_hit=reference_type in top[:1],
        top3_hit=reference_type in top[:3],
        top4_hit=reference_type in top[:4],
        predicted_type=top[0],
    )


def aggregate_scores(scores: Iterable[RunScore]) -> dict[str, Any]:
    """Aggregate raw numerators/denominators for transparent Pilot reporting."""

    values = tuple(scores)
    denominator = sum(score.denominator for score in values)

    def metric(attribute: str) -> dict[str, Any]:
        numerator = sum(score.denominator for score in values if getattr(score, attribute))
        return {
            "numerator": numerator,
            "denominator": denominator,
            "rate": None if denominator == 0 else numerator / denominator,
        }

    available_survival = [
        survival
        for score in values
        if score.label_survival is not None
        for survival in (score.label_survival,)
    ]
    survival_points: list[dict[str, Any]] = []
    for count in sorted({point[0] for survival in available_survival for point in survival}):
        points = [point for survival in available_survival for point in survival if point[0] == count]
        survival_points.append(
            {
                "answered_question_count": count,
                "top2": {"numerator": sum(point[1] for point in points), "denominator": len(points)},
                "top3": {"numerator": sum(point[2] for point in points), "denominator": len(points)},
                "top4": {"numerator": sum(point[3] for point in points), "denominator": len(points)},
            }
        )
    confusion = {reference_type: {predicted_type: 0 for predicted_type in SOCIONICS_TYPES} for reference_type in SOCIONICS_TYPES}
    for score in values:
        confusion[score.reference_type][score.predicted_type] += score.denominator
    return {
        "n_runs": len(values),
        "top1": metric("top1_hit"),
        "top3": metric("top3_hit"),
        "top4": metric("top4_hit"),
        "label_survival": None if not available_survival else survival_points,
        "confusion_matrix": confusion,
    }


def _rate(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def _outcome_partition(scores: Sequence[RunScore], *, total: int | None = None) -> dict[str, Any]:
    """Return mutually exclusive success/partial/incorrect/failed buckets.

    ``scores`` contains only strict, completed arm observations.  ``total`` is
    the preregistered cohort denominator; failed observations are the gap
    between it and the completed score count.  When no total is provided this
    helper deliberately stays conditional for backwards-compatible callers.
    """

    completed = sum(score.denominator for score in scores)
    cohort = completed if total is None else int(total)
    if cohort < completed:
        raise DataValidationError("cohort denominator cannot be smaller than completed scores")
    success = sum(score.denominator for score in scores if score.top1_hit)
    partial = sum(score.denominator for score in scores if not score.top1_hit and score.top4_hit)
    incorrect = sum(score.denominator for score in scores if not score.top4_hit)
    failed = cohort - completed
    if success + partial + incorrect + failed != cohort:
        raise DataValidationError("outcome buckets do not cover the evaluation denominator")
    return {
        "n": cohort,
        "completed": completed,
        "coverage": {"numerator": completed, "denominator": cohort, "rate": _rate(completed, cohort)},
        "success": {"numerator": success, "denominator": cohort, "rate": _rate(success, cohort)},
        "partial": {"numerator": partial, "denominator": cohort, "rate": _rate(partial, cohort)},
        "incorrect": {"numerator": incorrect, "denominator": cohort, "rate": _rate(incorrect, cohort)},
        "failed": {"numerator": failed, "denominator": cohort, "rate": _rate(failed, cohort)},
    }


def aggregate_run_scores(
    scores: Iterable[RunScore],
    *,
    cohort_size: int | None = None,
) -> dict[str, Any]:
    """Aggregate conditional and failure-aware result metrics.

    The old :func:`aggregate_scores` remains as the small conditional primitive.
    This function is the whole-Agent metric boundary and always exposes raw
    support before rates.
    """

    values = tuple(scores)
    completed = sum(score.denominator for score in values)
    total = completed if cohort_size is None else cohort_size
    conditional = aggregate_scores(values)
    failure_aware = {
        name: {
            "numerator": sum(score.denominator for score in values if getattr(score, name)),
            "denominator": total,
            "rate": _rate(sum(score.denominator for score in values if getattr(score, name)), total),
        }
        for name in ("top1_hit", "top3_hit", "top4_hit")
    }
    outcomes = _outcome_partition(values, total=total)
    return {
        "n_runs": len(values),
        "cohort_size": total,
        "conditional": conditional,
        "failure_aware": failure_aware,
        "coverage": outcomes["coverage"],
        "outcomes": outcomes,
    }


def _audit_entry_kind(entry: Mapping[str, Any]) -> str:
    value = entry.get("kind", entry.get("event", entry.get("type", "opportunity")))
    return str(value)


def aggregate_trajectory_metrics(
    audits: Iterable[Sequence[Mapping[str, Any]] | None],
    *,
    cohort_size: int,
) -> dict[str, Any]:
    """Score the privacy-safe execution audit, preserving unavailable states.

    The graph audit is intentionally an execution contract.  Missing or
    malformed audits are not converted into zero bad calls: the result is
    marked ``unavailable``/``invalid`` and raw eligible counts remain visible.
    """

    observations = tuple(audits)
    if len(observations) != cohort_size:
        return {
            "status": "unavailable",
            "reason": "complete_safe_audit_required",
            "cases": {"observed": len(observations), "denominator": cohort_size},
            "selection": None,
            "parameters": None,
            "redundancy": None,
            "loops": None,
        }
    if any(audit is None for audit in observations):
        return {
            "status": "unavailable",
            "reason": "complete_safe_audit_required",
            "cases": {"observed": sum(audit is not None for audit in observations), "denominator": cohort_size},
            "selection": None,
            "parameters": None,
            "redundancy": None,
            "loops": None,
        }
    try:
        # Keep the outer row as the semantic opportunity and inspect its
        # privacy-safe ``calls`` children for call-level metrics.  A provider
        # response can legally emit zero or multiple calls; looking only at
        # the first top-level tool name silently turned both cases into a
        # correct single call.
        opportunities: list[tuple[int, Mapping[str, Any], tuple[Mapping[str, Any], ...]]] = []
        required = {"opportunity_id", "tool_name", "origin"}
        for case_index, audit in enumerate(observations):
            if not isinstance(audit, Sequence) or isinstance(audit, (str, bytes)):
                raise ValueError("audit is malformed")
            for entry in audit:
                if not isinstance(entry, Mapping) or not required <= set(entry):
                    raise ValueError("audit entry is incomplete")
                raw_calls = entry.get("calls")
                if raw_calls is None:
                    # Accept the original flat contract for hand-authored
                    # fixtures while preferring the richer graph projection.
                    calls = (entry,)
                else:
                    if not isinstance(raw_calls, Sequence) or isinstance(raw_calls, (str, bytes)):
                        raise ValueError("audit calls are malformed")
                    calls = tuple(
                        child for child in raw_calls if isinstance(child, Mapping)
                    )
                    if len(calls) != len(raw_calls):
                        raise ValueError("audit call entry is malformed")
                emitted = entry.get("emitted_count")
                if emitted is None and raw_calls is None:
                    # Compatibility for the original flat audit fixture. A
                    # graph-produced row always carries emitted_count, so
                    # malformed rich audits still fail closed below.
                    emitted = 0 if entry.get("tool_name") in {None, "", "<none>"} else 1
                if not isinstance(emitted, int) or isinstance(emitted, bool) or emitted < 0:
                    raise ValueError("audit emitted_count is invalid")
                if emitted != len(calls):
                    raise ValueError("audit emitted_count does not match calls")
                opportunities.append((case_index, entry, calls))
        if not opportunities:
            raise ValueError("audit is empty or malformed")
    except (TypeError, ValueError) as exc:
        return {
            "status": "invalid",
            "reason": str(exc),
            "cases": {"observed": 0, "denominator": cohort_size},
            "selection": None,
            "parameters": None,
            "redundancy": None,
            "loops": None,
        }

    agent_opportunities = [
        item
        for item in opportunities
        if item[1].get("origin", "agent") in {"agent", "runtime_replay"}
    ]
    # Availability retries are intentionally absent from this list.  Every
    # other provider response, including a zero- or multi-call response,
    # remains one semantic opportunity in the selection denominator.
    selection_eligible = len(agent_opportunities)
    selection_correct = 0
    for _case_index, entry, calls in agent_opportunities:
        names = [
            str(call.get("tool_name"))
            for call in calls
            if call.get("tool_name") not in {None, "", "<none>"}
        ]
        raw_allowed = entry.get("allowed_tools", entry.get("allowed_tool_names", ()))
        if isinstance(raw_allowed, str):
            allowed = {raw_allowed}
        elif isinstance(raw_allowed, Sequence) and not isinstance(raw_allowed, (str, bytes)):
            allowed = {str(item) for item in raw_allowed}
        else:
            allowed = set()
        legal = all(call.get("selection_legal") is not False for call in calls)
        if len(names) == 1 and len(calls) == 1 and (not allowed or names[0] in allowed) and legal:
            selection_correct += 1

    known_tool_names = {
        "select_question",
        "record_information_observations",
        "submit_turn_decision",
        "finalize_assessment",
    }
    call_rows = [
        call
        for _case_index, _entry, calls in agent_opportunities
        for call in calls
        if call.get("tool_name") not in {None, "", "<none>"}
    ]
    known_calls = [
        call
        for call in call_rows
        if call.get("unknown_tool") is not True
        and call.get("tool_name") in known_tool_names
    ]
    parameter_eligible = len(known_calls)
    parameter_valid = sum(
        1
        for call in known_calls
        if call.get("parameter_valid", call.get("arguments_valid", call.get("valid_arguments"))) is True
    )
    unknown_tools = sum(
        1
        for call in call_rows
        if call.get("unknown_tool") is True or call.get("tool_name") not in known_tool_names
    )
    # Every call after the first in one provider response is redundant by the
    # single-call boundary contract.  A graph may additionally provide an
    # explicit safe marker for an exact repeated action in the same stage.
    redundant = 0
    for _case_index, _entry, calls in agent_opportunities:
        for call_index, call in enumerate(calls):
            if call_index > 0 or call.get("redundant") is True:
                redundant += 1

    episodes = 0
    max_length = 0
    loop_case_indices: set[int] = set()

    def flush_loop(case_index: int | None, length: int, explicit_length: int) -> None:
        nonlocal episodes, max_length
        resolved = max(length, explicit_length)
        if resolved >= 3:
            episodes += 1
            max_length = max(max_length, resolved)
            if case_index is not None:
                loop_case_indices.add(case_index)

    # Infer only consecutive no-progress opportunities.  Use the position in
    # the supplied audit list as the case identity: graph audits intentionally
    # do not carry respondent/run IDs, and an empty fallback ID made loop-rate
    # reporting silently return zero for every case.
    current_case: int | None = None
    current_key: tuple[str, str, str, str, str] | None = None
    current_length = 0
    current_explicit = 0
    for case_index, entry, calls in agent_opportunities:
        first_call = calls[0] if calls else {}
        progressed = entry.get("state_progressed") is True or any(
            call.get("state_progressed") is True for call in calls
        )
        if progressed:
            flush_loop(current_case, current_length, current_explicit)
            current_case, current_key, current_length, current_explicit = None, None, 0, 0
            continue
        key = (
            str(entry.get("action_stage_id", entry.get("stage_id", ""))),
            str(entry.get("phase", "")),
            str(first_call.get("tool_name", entry.get("tool_name", ""))),
            str(first_call.get("outcome", entry.get("outcome", ""))),
            str(first_call.get("error_code", entry.get("error_code", ""))),
        )
        explicit = entry.get("loop_length")
        if not isinstance(explicit, int):
            explicit = first_call.get("loop_length")
        explicit = explicit if isinstance(explicit, int) and not isinstance(explicit, bool) else 0
        if current_case != case_index or current_key != key:
            flush_loop(current_case, current_length, current_explicit)
            current_case, current_key = case_index, key
            current_length, current_explicit = 1, explicit
        else:
            current_length += 1
            current_explicit = max(current_explicit, explicit)
    flush_loop(current_case, current_length, current_explicit)
    return {
        "status": "available",
        "cases": {"observed": len(observations), "denominator": cohort_size},
        "selection": {"correct": selection_correct, "eligible": selection_eligible, "accuracy": _rate(selection_correct, selection_eligible)},
        "parameters": {
            "valid": parameter_valid,
            "eligible": parameter_eligible,
            "accuracy": _rate(parameter_valid, parameter_eligible),
            "unknown_tools": unknown_tools,
        },
        "redundancy": {"redundant": redundant, "calls": len(call_rows), "rate": _rate(redundant, len(call_rows))},
        "loops": {
            "cases": len(loop_case_indices),
            "episodes": episodes,
            "maximum_length": max_length,
            "rate": _rate(len(loop_case_indices), cohort_size),
        },
    }


# Short alias used by the report layer and external evaluation scripts.
trajectory_metrics = aggregate_trajectory_metrics


def paired_score_differences(
    left: Iterable[RunScore],
    right: Iterable[RunScore],
    *,
    left_name: str = "left",
    right_name: str = "right",
) -> dict[str, Any]:
    """Compare paired B0/B1/A1 scores on identical respondent run IDs."""

    left_by_id = {score.run_id: score for score in left}
    right_by_id = {score.run_id: score for score in right}
    if set(left_by_id) != set(right_by_id):
        raise DataValidationError("paired comparison requires identical run IDs")
    pairs = []
    for run_id in sorted(left_by_id):
        left_score = left_by_id[run_id]
        right_score = right_by_id[run_id]
        if left_score.reference_type != right_score.reference_type:
            raise DataValidationError("paired comparison reference labels disagree")
        pairs.append(
            {
                "run_id": run_id,
                "reference_type": left_score.reference_type,
                f"{left_name}_top1": left_score.top1_hit,
                f"{right_name}_top1": right_score.top1_hit,
                f"{left_name}_top3": left_score.top3_hit,
                f"{right_name}_top3": right_score.top3_hit,
                f"{left_name}_top4": left_score.top4_hit,
                f"{right_name}_top4": right_score.top4_hit,
            }
        )

    def delta(metric: str) -> dict[str, int]:
        improved = sum((not getattr(left_by_id[p["run_id"]], metric)) and getattr(right_by_id[p["run_id"]], metric) for p in pairs)
        regressed = sum(getattr(left_by_id[p["run_id"]], metric) and (not getattr(right_by_id[p["run_id"]], metric)) for p in pairs)
        unchanged = len(pairs) - improved - regressed
        return {"improved": improved, "regressed": regressed, "unchanged": unchanged, "net": improved - regressed}

    return {
        "n_pairs": len(pairs),
        "metrics": {metric: delta(metric) for metric in ("top1_hit", "top3_hit", "top4_hit")},
        "pairs": pairs,
    }


paired_differences = paired_score_differences


__all__ = [
    "RunScore",
    "aggregate_scores",
    "aggregate_run_scores",
    "aggregate_trajectory_metrics",
    "paired_differences",
    "paired_score_differences",
    "score_baseline",
    "score_run",
    "trajectory_metrics",
]
