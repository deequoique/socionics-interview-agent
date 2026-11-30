"""Private B0-vs-current-A1 paired evaluation contracts.

This module never runs a model with an evaluator label.  It joins the frozen
visible/label/manifest projections at the evaluator boundary, hands callers an
``AgentCase`` plus a separately held reference label, and scores already
completed B0/A1 results.  Formal provider execution remains an explicit caller
responsibility.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import statistics
import tempfile
from typing import Any, Callable, Iterable, Mapping, Sequence
import uuid

from .adapters import AdapterError
from .baselines import BaselineResult
from .constants import QUESTION_IDS, SOCIONICS_TYPES
from .data import load_visible_cases
from .errors import DataValidationError, SchemaError
from .evaluation import (
    RunScore,
    aggregate_run_scores,
    aggregate_scores,
    aggregate_trajectory_metrics,
    paired_score_differences,
    score_baseline,
    score_run,
)
from .schemas import (
    AgentCase,
    CandidateState,
    FinalReport,
    RunResult,
    RunState,
    TurnRecord,
    validate_candidate_ranking,
)


EXPECTED_QUESTION_BANK_DIGEST = "33f45cc642533c05b81c9aa32050db313e88b1cc1368f1c48a76a94d72a514a5"
EVALUATION_SCHEMA_VERSION = "whole-agent-evaluation.v2"
GRAPH_A1_PROTOCOL = "single_turn_threshold_stop"


CURRENT_A1_POLICY = "single_turn_threshold_stop"


def pair_id_for(respondent_id: str) -> str:
    """Return one stable opaque identity shared by both evaluation arms."""

    if not isinstance(respondent_id, str) or not respondent_id:
        raise DataValidationError("respondent_id is required for paired evaluation")
    digest = hashlib.sha256(f"b0-a1-pair\0{respondent_id}".encode("utf-8")).hexdigest()
    return f"pair_{digest[:20]}"


@dataclass(frozen=True, slots=True)
class EvaluationIdentity:
    dataset_version: str
    manifest_sha256: str
    source_inventory_digest: str
    question_bank_digest: str
    normalizer_version: str
    grouping_policy_version: str
    freeze_policy_version: str
    # The original seven fields describe the frozen dataset.  The following
    # fields bind one executable evaluation, and all have defaults so old
    # metadata fixtures remain readable while new runner artifacts are fully
    # self-identifying.
    split: str = "frozen"
    evaluator_schema_version: str = EVALUATION_SCHEMA_VERSION
    model_version: str | None = None
    reasoning_effort: str | None = None
    graph_schema_version: str | None = None
    graph_engine: str | None = None
    protocol_version: str | None = None
    policy_name: str | None = None
    policy_version: str | None = None
    tool_schema_digest: str | None = None
    quadra_rules_version: str | None = None
    quadra_rules_digest: str | None = None
    retry_max_attempts: int = 1
    evaluator_code_version: str = EVALUATION_SCHEMA_VERSION

    @classmethod
    def from_metadata(cls, value: Mapping[str, Any]) -> "EvaluationIdentity":
        required = (
            "dataset_version",
            "manifest_sha256",
            "source_inventory_digest",
            "question_bank_digest",
            "normalizer_version",
            "grouping_policy_version",
            "freeze_policy_version",
        )
        missing = [key for key in required if not isinstance(value.get(key), str) or not value.get(key)]
        if missing:
            raise DataValidationError(f"freeze metadata identity is incomplete: {','.join(missing)}")
        for key in ("manifest_sha256", "source_inventory_digest", "question_bank_digest"):
            digest = str(value[key])
            if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest.lower()):
                raise DataValidationError(f"freeze metadata {key} is not a SHA-256 digest")
        optional = {
            "split": value.get("split", "frozen"),
            "evaluator_schema_version": value.get("evaluator_schema_version", EVALUATION_SCHEMA_VERSION),
            "model_version": value.get("model_version"),
            "reasoning_effort": value.get("reasoning_effort"),
            "graph_schema_version": value.get("graph_schema_version"),
            "graph_engine": value.get("graph_engine"),
            "protocol_version": value.get("protocol_version"),
            "policy_name": value.get("policy_name"),
            "policy_version": value.get("policy_version"),
            "tool_schema_digest": value.get("tool_schema_digest"),
            "quadra_rules_version": value.get("quadra_rules_version"),
            "quadra_rules_digest": value.get("quadra_rules_digest"),
            "retry_max_attempts": value.get("retry_max_attempts", 1),
            "evaluator_code_version": value.get("evaluator_code_version", EVALUATION_SCHEMA_VERSION),
        }
        return cls(**{key: str(value[key]) for key in required}, **optional)

    def to_dict(self) -> dict[str, str]:
        result: dict[str, Any] = {
            "dataset_version": self.dataset_version,
            "manifest_sha256": self.manifest_sha256,
            "source_inventory_digest": self.source_inventory_digest,
            "question_bank_digest": self.question_bank_digest,
            "normalizer_version": self.normalizer_version,
            "grouping_policy_version": self.grouping_policy_version,
            "freeze_policy_version": self.freeze_policy_version,
            "split": self.split,
            "evaluator_schema_version": self.evaluator_schema_version,
            "retry_max_attempts": self.retry_max_attempts,
            "evaluator_code_version": self.evaluator_code_version,
        }
        for key in (
            "model_version", "reasoning_effort", "graph_schema_version", "graph_engine",
            "protocol_version", "policy_name", "policy_version", "tool_schema_digest",
            "quadra_rules_version", "quadra_rules_digest",
        ):
            value = getattr(self, key)
            if value is not None:
                result[key] = value
        return result


@dataclass(frozen=True, slots=True)
class FrozenEvaluationCase:
    """One visible case with a separately held evaluator-only label."""

    pair_id: str
    case: AgentCase
    reference_type: str
    partition: str = "frozen"


@dataclass(frozen=True, slots=True)
class FrozenEvaluationCohort:
    identity: EvaluationIdentity
    cases: tuple[FrozenEvaluationCase, ...]
    split: str = "frozen"
    excluded_respondent_ids: tuple[str, ...] = ()


def canonical_digest(value: Any) -> str:
    """Return the project-canonical SHA-256 for JSON-compatible data."""

    try:
        payload = json.dumps(
            value,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise DataValidationError("value is not canonically JSON serializable") from exc
    return hashlib.sha256(payload).hexdigest()


def question_bank_digest(value: Mapping[str, Any] | Any) -> str:
    """Compute the same semantic question-bank digest used by normalization."""

    if hasattr(value, "to_dict") and not isinstance(value, Mapping):
        value = value.to_dict()
    if not isinstance(value, Mapping):
        raise DataValidationError("question bank must be an object")
    return canonical_digest(dict(value))


def validate_question_bank_digest(
    value: Mapping[str, Any] | Any,
    *,
    expected: str = EXPECTED_QUESTION_BANK_DIGEST,
) -> str:
    """Parse and bind the actual bank before a provider can be constructed."""

    try:
        from .schemas import QuestionBank

        QuestionBank.from_dict(value if isinstance(value, Mapping) else value.to_dict())
    except (AttributeError, TypeError, ValueError, SchemaError) as exc:
        raise DataValidationError("question bank is invalid") from exc
    actual = question_bank_digest(value)
    if actual != expected:
        raise DataValidationError(
            f"question bank digest mismatch: expected {expected}, got {actual}"
        )
    return actual


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DataValidationError(f"invalid evaluation artifact: {path.name}") from exc


def _read_jsonl(path: Path) -> tuple[dict[str, Any], ...]:
    rows: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise DataValidationError(f"invalid evaluation artifact: {path.name}") from exc
    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise DataValidationError(f"invalid JSONL at {path.name}:{line_number}") from exc
        if not isinstance(value, dict):
            raise DataValidationError(f"evaluation row must be an object: {path.name}:{line_number}")
        rows.append(value)
    return tuple(rows)


def load_evaluation_cohort(
    visible_path: str | Path,
    labels_path: str | Path,
    manifest_path: str | Path,
    metadata_path: str | Path,
    *,
    split: str = "frozen",
) -> FrozenEvaluationCohort:
    """Join visible/label/manifest projections for one measured split.

    The normalized ``*.all`` projections intentionally contain one permanent
    development smoke case that is not present in the freeze manifest.  It is
    accepted only as the single explicit exclusion when ``split='all'`` (or
    when selecting a manifest partition), never silently counted as a sample.
    """

    if split not in {"all", "development", "frozen"}:
        raise DataValidationError("evaluation split must be all, development, or frozen")

    visible_file = Path(visible_path)
    cases = load_visible_cases(visible_file)
    labels = _read_jsonl(Path(labels_path))
    manifest = _read_json(Path(manifest_path))
    metadata = _read_json(Path(metadata_path))
    if not isinstance(manifest, Mapping) or not isinstance(metadata, Mapping):
        raise DataValidationError("manifest and freeze metadata must be objects")
    identity = EvaluationIdentity.from_metadata(metadata)
    if manifest.get("manifest_sha256") != identity.manifest_sha256:
        raise DataValidationError("freeze metadata and manifest digest disagree")
    if manifest.get("dataset_version") != identity.dataset_version:
        raise DataValidationError("freeze metadata and manifest dataset versions disagree")

    entries = manifest.get("entries")
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise DataValidationError("freeze manifest entries are missing")
    partition_ids: dict[str, list[str]] = {"development": [], "frozen": []}
    manifest_by_id: dict[str, Mapping[str, Any]] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise DataValidationError("freeze manifest entry must be an object")
        if set(entry) != {"respondent_id", "respondent_group_id", "partition", "source_sha256"}:
            raise DataValidationError("freeze manifest entry fields are invalid")
        respondent_id = entry.get("respondent_id")
        if not isinstance(respondent_id, str) or respondent_id in manifest_by_id:
            raise DataValidationError("freeze manifest respondent IDs must be unique")
        manifest_by_id[respondent_id] = entry
        partition = entry.get("partition")
        if partition in partition_ids:
            partition_ids[str(partition)].append(respondent_id)
        else:
            raise DataValidationError("freeze manifest partition is invalid")
    canonical_manifest = json.dumps(
        {"dataset_version": manifest.get("dataset_version"), "entries": list(entries)},
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    if hashlib.sha256(canonical_manifest).hexdigest() != identity.manifest_sha256:
        raise DataValidationError("freeze manifest digest does not match its entries")

    case_by_id: dict[str, AgentCase] = {}
    for case in cases:
        if case.respondent_id in case_by_id:
            raise DataValidationError("visible evaluation respondent IDs must be unique")
        if set(answer.question_id for answer in case.answers) != set(QUESTION_IDS):
            raise DataValidationError("frozen evaluation case must contain complete canonical 24Q")
        case_by_id[case.respondent_id] = case

    label_by_id: dict[str, str] = {}
    unmanifested_label_ids: set[str] = set()
    for row in labels:
        if set(row) != {
            "respondent_id",
            "respondent_group_id",
            "final_type",
            "source_sha256",
            "questionnaire_version",
            "quality_status",
        }:
            raise DataValidationError("evaluator label fields are invalid")
        respondent_id = row.get("respondent_id")
        reference_type = row.get("final_type")
        if not isinstance(respondent_id, str) or respondent_id in label_by_id:
            raise DataValidationError("evaluator label respondent IDs must be unique")
        if reference_type not in SOCIONICS_TYPES:
            raise DataValidationError("evaluator label is outside the 16-type space")
        manifest_entry = manifest_by_id.get(respondent_id)
        if manifest_entry is None:
            # The ``*.all`` projection carries the permanent smoke row as a
            # useful development artifact, but it is deliberately outside the
            # measured manifest.  Keep validating its shape while excluding
            # it from every joined cohort.  A caller may select a partition
            # from either the exact partition projection or the full ``all``
            # projection, so defer the membership decision until both files
            # have been inspected below.
            unmanifested_label_ids.add(respondent_id)
        if manifest_entry is not None:
            for label_key, manifest_key in (
                ("respondent_group_id", "respondent_group_id"),
                ("source_sha256", "source_sha256"),
            ):
                if row.get(label_key) != manifest_entry.get(manifest_key):
                    raise DataValidationError("evaluator label and manifest identity disagree")
        label_by_id[respondent_id] = str(reference_type)

    manifest_ids = set(manifest_by_id)
    visible_ids = set(case_by_id)
    label_ids = set(label_by_id)
    manifest_has_frozen_shape = (
        len(manifest_ids) == 76
        and len(partition_ids["development"]) == 56
        and len(partition_ids["frozen"]) == 20
    )
    if split == "all" and not manifest_has_frozen_shape:
        raise DataValidationError("all evaluation cohort must contain exactly 56 development and 20 frozen cases")

    # Exact partition projections contain only the selected rows.  The full
    # ``*.all`` projections contain every manifest row plus one known-style
    # permanent smoke exclusion.  Supporting both forms is important for a
    # single runner command: users can select ``development``/``frozen``
    # without having to materialize another projection first.
    expected = manifest_ids if split == "all" else set(partition_ids[split])
    projection_ids = (visible_ids, label_ids)
    if any(ids == expected for ids in projection_ids):
        if visible_ids != expected or label_ids != expected:
            raise DataValidationError(f"visible and labels {split} projections differ")
        excluded = ()
        if unmanifested_label_ids:
            raise DataValidationError("partition projection contains an unmanifested label")
    else:
        if not manifest_has_frozen_shape:
            raise DataValidationError("non-canonical manifest cannot be joined with a full projection")
        all_projection = manifest_ids | (visible_ids - manifest_ids)
        excluded_visible = visible_ids - manifest_ids
        excluded_labels = label_ids - manifest_ids
        if excluded_visible != excluded_labels or len(excluded_visible) != 1:
            raise DataValidationError(
                "full evaluation projections must contain exactly one permanent smoke exclusion"
            )
        if visible_ids != manifest_ids | excluded_visible or label_ids != manifest_ids | excluded_labels:
            raise DataValidationError("visible, labels, and manifest membership differ")
        if split == "all":
            excluded = tuple(sorted(excluded_visible))
        else:
            # Non-selected manifest rows are expected when a partition is
            # selected from ``*.all``; only the permanent smoke row is a true
            # dataset exclusion.
            excluded = tuple(sorted(excluded_visible))

    if split != "all":
        # The join below selects only the requested partition.  Whether the
        # source was exact or ``all`` is intentionally not observable in the
        # resulting cohort, except for the permanent exclusion metadata.
        if not expected <= visible_ids or not expected <= label_ids:
            raise DataValidationError(f"visible, labels, and {split} manifest membership differ")
    # ``all`` is a release-shaped cohort, not an arbitrary set.  Keep the
    # manifest's deterministic development block first and frozen block
    # second so a full run cannot accidentally interleave the two partitions
    # (or change the order merely because respondent IDs were renamed).
    ordered_ids = (
        tuple(partition_ids["development"] + partition_ids["frozen"])
        if split == "all"
        else tuple(partition_ids[split])
    )
    if set(ordered_ids) != expected:
        raise DataValidationError(f"manifest ordering for {split} cohort is invalid")
    joined = tuple(
        FrozenEvaluationCase(
            pair_id_for(respondent_id),
            case_by_id[respondent_id],
            label_by_id[respondent_id],
            str(manifest_by_id[respondent_id]["partition"]),
        )
        for respondent_id in ordered_ids
    )
    resolved_identity = replace(identity, split=split)
    return FrozenEvaluationCohort(
        identity=resolved_identity,
        cases=joined,
        split=split,
        excluded_respondent_ids=excluded,
    )


def load_frozen_evaluation_cohort(
    visible_path: str | Path,
    labels_path: str | Path,
    manifest_path: str | Path,
    metadata_path: str | Path,
    *,
    split: str = "frozen",
) -> FrozenEvaluationCohort:
    """Compatibility wrapper; ``split`` now supports all/development/frozen."""

    return load_evaluation_cohort(
        visible_path,
        labels_path,
        manifest_path,
        metadata_path,
        split=split,
    )


@dataclass(frozen=True, slots=True)
class OperationalTelemetry:
    model_turns: int | None = None
    http_attempts: int | None = None
    latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    @classmethod
    def from_entries(cls, entries: Iterable[Mapping[str, Any]]) -> "OperationalTelemetry":
        values = tuple(entry for entry in entries if isinstance(entry, Mapping))
        if not values:
            return cls()

        def observed_sum(key: str) -> int | float | None:
            observed = [entry[key] for entry in values if isinstance(entry.get(key), (int, float)) and not isinstance(entry.get(key), bool)]
            return None if not observed else sum(observed)

        model_indexes = {
            int(entry["model_turn_index"])
            for entry in values
            if isinstance(entry.get("model_turn_index"), int) and not isinstance(entry.get("model_turn_index"), bool)
        }
        http_indexes = {
            int(entry["http_attempt_index"])
            for entry in values
            if isinstance(entry.get("http_attempt_index"), int) and not isinstance(entry.get("http_attempt_index"), bool)
        }
        latency = observed_sum("latency_ms")
        return cls(
            model_turns=len(model_indexes) if model_indexes else None,
            http_attempts=len(http_indexes) if http_indexes else None,
            latency_ms=None if latency is None else float(latency),
            input_tokens=_optional_int(observed_sum("input_tokens")),
            output_tokens=_optional_int(observed_sum("output_tokens")),
            total_tokens=_optional_int(observed_sum("total_tokens")),
        )

    @classmethod
    def from_dict(cls, value: Mapping[str, Any] | None) -> "OperationalTelemetry":
        """Restore nullable operational observations without filling gaps."""

        if value is None:
            return cls()
        if not isinstance(value, Mapping):
            raise DataValidationError("operational telemetry must be an object")
        fields = ("model_turns", "http_attempts", "latency_ms", "input_tokens", "output_tokens", "total_tokens")
        restored: dict[str, int | float | None] = {}
        for field in fields:
            item = value.get(field)
            if item is not None and (
                not isinstance(item, (int, float)) or isinstance(item, bool) or item < 0
            ):
                raise DataValidationError(f"operational telemetry {field} is invalid")
            if field != "latency_ms" and item is not None:
                item = int(item)
            restored[field] = item
        return cls(**restored)

    def to_dict(self) -> dict[str, int | float | None]:
        return {
            "model_turns": self.model_turns,
            "http_attempts": self.http_attempts,
            "latency_ms": self.latency_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
        }


def _optional_int(value: int | float | None) -> int | None:
    return None if value is None else int(value)


@dataclass(frozen=True, slots=True)
class A1Trajectory:
    answered_question_count: int
    first_convergence_question_count: int | None
    final_gate_question_count: int | None
    threshold_stop_latched: bool
    stopped_before_q24: bool
    uncertain: bool
    stop_reason: str | None
    quadra_status: str | None
    quadra_confidence: str | None
    quadra_consistent: bool | None
    quadra_gate_eligible: bool | None
    quadra_conflict_count: int

    @classmethod
    def from_state(cls, state: RunState, *, stop_reason: str | None) -> "A1Trajectory":
        answered = len(state.answered_question_ids)
        first = None if state.first_convergence is None else state.first_convergence.answered_question_count
        final_gate = None
        if state.final_convergence_turn_id is not None:
            for snapshot in state.convergence_history:
                if snapshot.batch_id == state.final_convergence_turn_id:
                    final_gate = snapshot.answered_question_count
                    break
            if final_gate is None:
                raise DataValidationError("A1 final convergence turn is absent from convergence history")
        assessment = state.quadra_assessment if isinstance(state.quadra_assessment, Mapping) else {}
        return cls(
            answered_question_count=answered,
            first_convergence_question_count=first,
            final_gate_question_count=final_gate,
            threshold_stop_latched=state.threshold_stop_latched,
            stopped_before_q24=state.threshold_stop_latched and answered < len(QUESTION_IDS),
            uncertain=stop_reason == "insufficient_information",
            stop_reason=stop_reason,
            quadra_status=assessment.get("status") if isinstance(assessment.get("status"), str) else None,
            quadra_confidence=assessment.get("confidence") if isinstance(assessment.get("confidence"), str) else None,
            quadra_consistent=assessment.get("consistent") if isinstance(assessment.get("consistent"), bool) else None,
            quadra_gate_eligible=assessment.get("gate_eligible") if isinstance(assessment.get("gate_eligible"), bool) else None,
            quadra_conflict_count=len(state.quadra_conflict_history),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "answered_question_count": self.answered_question_count,
            "first_convergence_question_count": self.first_convergence_question_count,
            "final_gate_question_count": self.final_gate_question_count,
            "threshold_stop_latched": self.threshold_stop_latched,
            "stopped_before_q24": self.stopped_before_q24,
            "uncertain": self.uncertain,
            "stop_reason": self.stop_reason,
            "quadra_status": self.quadra_status,
            "quadra_confidence": self.quadra_confidence,
            "quadra_consistent": self.quadra_consistent,
            "quadra_gate_eligible": self.quadra_gate_eligible,
            "quadra_conflict_count": self.quadra_conflict_count,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "A1Trajectory":
        if not isinstance(value, Mapping):
            raise DataValidationError("A1 trajectory must be an object")
        count = value.get("answered_question_count", 0)
        if not isinstance(count, int) or isinstance(count, bool) or not 0 <= count <= len(QUESTION_IDS):
            raise DataValidationError("A1 trajectory answered_question_count is invalid")
        for field in ("threshold_stop_latched", "stopped_before_q24", "uncertain"):
            if not isinstance(value.get(field, False), bool):
                raise DataValidationError(f"A1 trajectory {field} must be boolean")
        conflicts = value.get("quadra_conflict_count", 0)
        if not isinstance(conflicts, int) or isinstance(conflicts, bool) or conflicts < 0:
            raise DataValidationError("A1 trajectory quadra_conflict_count is invalid")
        return cls(
            answered_question_count=count,
            first_convergence_question_count=value.get("first_convergence_question_count"),
            final_gate_question_count=value.get("final_gate_question_count"),
            threshold_stop_latched=value.get("threshold_stop_latched", False),
            stopped_before_q24=value.get("stopped_before_q24", False),
            uncertain=value.get("uncertain", False),
            stop_reason=value.get("stop_reason"),
            quadra_status=value.get("quadra_status"),
            quadra_confidence=value.get("quadra_confidence"),
            quadra_consistent=value.get("quadra_consistent"),
            quadra_gate_eligible=value.get("quadra_gate_eligible"),
            quadra_conflict_count=conflicts,
        )


def _final_report_from_mapping(
    value: Mapping[str, Any] | None,
    state: RunState,
    *,
    required: bool,
) -> FinalReport | None:
    """Restore a report, or derive the deterministic terminal projection."""

    if value is None:
        if required:
            try:
                ranked = state.ranked_candidates()
            except Exception as exc:
                raise DataValidationError("completed graph result is missing final report") from exc
            return FinalReport(
                candidate_ranking=tuple(state.candidate_ranking),
                top_candidates=tuple(ranked[:4]),
                excluded_candidates=tuple(item for item in ranked if item.status == "soft_excluded"),
                key_uncertainties=tuple(state.open_discriminations),
                recommended_followups=tuple(state.open_discriminations),
                stop_reason=state.stop_reason or "all_24_completed",
                synthetic=state.synthetic,
            )
        return None
    if not isinstance(value, Mapping):
        raise DataValidationError("graph final report must be an object")
    try:
        ranking = tuple(value.get("candidate_ranking", ()))
        validate_candidate_ranking(ranking, require_complete=True)
        top_values = value.get("top_candidates", ())
        excluded_values = value.get("excluded_candidates", ())
        if not isinstance(top_values, Sequence) or isinstance(top_values, (str, bytes)):
            raise DataValidationError("graph report top_candidates must be a list")
        if not isinstance(excluded_values, Sequence) or isinstance(excluded_values, (str, bytes)):
            raise DataValidationError("graph report excluded_candidates must be a list")
        top = tuple(item if isinstance(item, CandidateState) else CandidateState.from_dict(item) for item in top_values)
        excluded = tuple(item if isinstance(item, CandidateState) else CandidateState.from_dict(item) for item in excluded_values)
        stop_reason = value.get("stop_reason")
        if not isinstance(stop_reason, str) or not stop_reason:
            raise DataValidationError("graph report stop_reason is required")
        return FinalReport(
            candidate_ranking=ranking,
            top_candidates=top,
            excluded_candidates=excluded,
            key_uncertainties=tuple(str(item) for item in value.get("key_uncertainties", ())),
            recommended_followups=tuple(str(item) for item in value.get("recommended_followups", ())),
            stop_reason=stop_reason,
            synthetic=bool(value.get("synthetic", False)),
        )
    except (TypeError, ValueError, SchemaError, DataValidationError) as exc:
        if isinstance(exc, DataValidationError):
            raise
        raise DataValidationError("graph final report is invalid") from exc


def _turn_record_from_mapping(value: Mapping[str, Any], *, index: int) -> TurnRecord:
    if not isinstance(value, Mapping):
        raise DataValidationError("graph turn must be an object")
    selected = value.get("selected_question_id", value.get("question_id"))
    analyzed = value.get("analyzed_answer_id", value.get("answer_id"))
    statuses = value.get("candidate_statuses", {})
    if not isinstance(statuses, Mapping):
        raise DataValidationError("graph turn candidate_statuses must be an object")
    top = value.get("top_candidates", ())
    ranking = value.get("candidate_ranking", top)
    if not isinstance(top, Sequence) or isinstance(top, (str, bytes)):
        raise DataValidationError("graph turn top_candidates must be a list")
    if not isinstance(ranking, Sequence) or isinstance(ranking, (str, bytes)):
        raise DataValidationError("graph turn candidate_ranking must be a list")
    return TurnRecord(
        turn_index=int(value.get("turn_index", index)),
        selected_question_id=None if selected is None else str(selected),
        analyzed_answer_id=None if analyzed is None else str(analyzed),
        answered_question_count=int(value.get("answered_question_count", index)),
        evidence_ids=tuple(str(item) for item in value.get("evidence_ids", ())),
        changed_candidate_types=tuple(str(item) for item in value.get("changed_candidate_types", ())),
        top_candidates=tuple(str(item) for item in top),
        candidate_statuses={str(key): str(item) for key, item in statuses.items()},
        agent_would_stop=bool(value.get("agent_would_stop", False)),
        stop_rationale=value.get("stop_rationale"),
        candidate_ranking=tuple(str(item) for item in ranking),
    )


def _turns_from_graph(
    raw_result: Mapping[str, Any],
    state_value: Mapping[str, Any],
    state: RunState,
) -> tuple[TurnRecord, ...]:
    raw_turns = raw_result.get("turns", state_value.get("turns"))
    if isinstance(raw_turns, Sequence) and not isinstance(raw_turns, (str, bytes)):
        return tuple(_turn_record_from_mapping(item, index=index + 1) for index, item in enumerate(raw_turns))
    # ``turn_history`` contains only the durable question/answer transaction
    # metadata.  It does not contain the ranking, candidate statuses, or
    # stop/recovery decision as they were observed at that turn.  Reusing the
    # terminal ledger for those fields would manufacture a historical trace
    # from the final state.  Keep the history unavailable until the graph
    # persists explicit ``TurnRecord`` snapshots in its result projection.
    return ()


def _failed_state_from_identity(
    identity: Any,
    *,
    run_id: str,
) -> RunState:
    """Create the minimal validated domain view allowed for a graph failure.

    A provider/checkpoint failure can happen before the replay engine has
    created its first domain checkpoint.  The graph envelope still carries a
    complete behavior identity, which is enough to classify the failed arm.
    A synthetic empty ``RunState`` keeps the public adapter typed without
    pretending that the failed run produced a ranking or a trajectory.
    """

    try:
        return RunState.new(
            run_id=run_id,
            protocol_version=identity.protocol_version,
            model_version=identity.model_version,
            mode="single_turn_threshold_stop",
            respondent_id=identity.respondent_id,
            question_bank_version=identity.question_bank_version,
            question_bank_digest=identity.question_bank_digest,
            runtime_policy_name=identity.policy_name,
            runtime_policy_version=identity.policy_version,
            runtime_policy_digest=identity.policy_digest,
            runtime_policy_config={},
            tool_schema_digest=identity.tool_schema_digest,
        )
    except Exception as exc:
        raise DataValidationError("compiled graph failure identity cannot create a domain view") from exc


def _restore_graph_domain_state(
    state_value: Mapping[str, Any] | None,
    *,
    status: str,
    identity: Any,
    run_id: str,
) -> RunState:
    """Restore a domain state, allowing only a deliberately minimal failure."""

    if isinstance(state_value, Mapping):
        # GraphRuntime deliberately returns ``RunState.to_dict()`` with
        # reasoning omitted.  The domain schema still requires an observation
        # and score-application reason, so restore only a fixed marker for
        # those omitted fields.  Never accept/derive arbitrary prose here.
        safe_state = dict(state_value)
        raw_evidence = safe_state.get("evidence_ledger")
        if isinstance(raw_evidence, Mapping):
            normalized_evidence: dict[str, Any] = {}
            for evidence_id, raw_value in raw_evidence.items():
                if isinstance(raw_value, Mapping):
                    item = dict(raw_value)
                    if "observation" not in item:
                        item["observation"] = "[redacted]"
                    normalized_evidence[str(evidence_id)] = item
                else:
                    normalized_evidence[str(evidence_id)] = raw_value
            safe_state["evidence_ledger"] = normalized_evidence
        raw_applications = safe_state.get("score_application_history")
        if isinstance(raw_applications, Sequence) and not isinstance(raw_applications, (str, bytes)):
            normalized_applications: list[Any] = []
            for raw_value in raw_applications:
                if isinstance(raw_value, Mapping):
                    item = dict(raw_value)
                    item.setdefault("reason", "[redacted]")
                    normalized_applications.append(item)
                else:
                    normalized_applications.append(raw_value)
            safe_state["score_application_history"] = normalized_applications
        try:
            return RunState.from_dict(safe_state)
        except Exception as exc:
            # ``run_replay_assessment`` can fail before initialization and
            # return ``{"phase": "failed"}``.  That is a valid terminal
            # envelope, not a usable completed domain state.  Any richer but
            # malformed state remains a hard adapter rejection.
            if status == "failed" and set(state_value) <= {"phase"} and state_value.get("phase") == "failed":
                return _failed_state_from_identity(identity, run_id=run_id)
            raise DataValidationError("compiled graph domain RunState is invalid") from exc
    if status == "failed":
        return _failed_state_from_identity(identity, run_id=run_id)
    raise DataValidationError("compiled graph domain RunState is required")


def final_answer_checks(
    result: RunResult | GraphResult,
    *,
    reference_type: str | None = None,
) -> dict[str, Any]:
    """Check the evaluator-visible final answer without inventing semantics.

    The corpus has reference type labels but no gold rationale/evidence chain.
    Consequently this function reports deterministic ranking, grounding, and
    trace checks, while the semantic explanation rubric is explicitly marked
    ``not_scored``.  It never returns the predicted or reference type itself.
    """

    run_result = result.run_result if isinstance(result, GraphResult) else result
    if not isinstance(run_result, RunResult):
        raise DataValidationError("final answer checks require a validated RunResult")
    if run_result.status != "completed" or run_result.report is None:
        return {
            "status": "unavailable",
            "reason": "arm_not_completed",
            "top_k": None,
            "ranking": {"valid": False, "report_state_consistent": False},
            "grounding": None,
            "trace": {"consistent": False},
            "semantic_reasonableness": {"status": "not_scored", "reason": "arm_not_completed"},
        }

    state = run_result.state
    report = run_result.report
    ranking_valid = False
    try:
        ranking = tuple(validate_candidate_ranking(report.candidate_ranking, require_complete=True))
        state_ranking = tuple(validate_candidate_ranking(state.candidate_ranking, require_complete=True))
        ranking_valid = True
    except Exception:
        ranking = tuple(report.candidate_ranking)
        state_ranking = tuple(state.candidate_ranking)
    top_types = tuple(candidate.candidate_type for candidate in report.top_candidates)
    excluded_types = tuple(candidate.candidate_type for candidate in report.excluded_candidates)
    ranking_consistent = (
        ranking_valid
        and ranking == state_ranking
        and top_types == ranking[: len(top_types)]
        and len(top_types) <= 4
        and len(set(top_types)) == len(top_types)
        and all(candidate.candidate_type in state.candidate_ledger for candidate in report.top_candidates)
        and all(candidate.candidate_type in state.candidate_ledger for candidate in report.excluded_candidates)
    )

    top_candidate = report.top_candidates[0] if report.top_candidates else None
    references = () if top_candidate is None else tuple(
        dict.fromkeys(top_candidate.support_evidence_ids + top_candidate.counter_evidence_ids)
    )
    answered_ids = set(state.answered_answer_ids)
    evidence_ledger = state.evidence_ledger
    invalid_references: list[str] = []
    invalid_spans: list[str] = []
    uncited_references: list[str] = []
    for evidence_id in references:
        evidence = evidence_ledger.get(evidence_id)
        if evidence is None or evidence.answer_id not in answered_ids:
            invalid_references.append(evidence_id)
            continue
        if evidence.effect != "ambiguous":
            has_start = evidence.source_start is not None
            has_end = evidence.source_end is not None
            if not has_start and not has_end:
                uncited_references.append(evidence_id)
            elif not has_start or not has_end or evidence.source_end <= evidence.source_start:
                invalid_spans.append(evidence_id)
    if not references:
        grounding: dict[str, Any] = {
            "status": "not_applicable",
            "valid": None,
            "reference_count": 0,
            "zero_reference_count": 1,
            "invalid_reference_count": 0,
            "invalid_span_count": 0,
            "uncited_reference_count": 0,
        }
    else:
        grounding = {
            "status": "available",
            "valid": not invalid_references and not invalid_spans,
            "reference_count": len(references),
            "zero_reference_count": 0,
            "invalid_reference_count": len(invalid_references),
            "invalid_span_count": len(invalid_spans),
            "uncited_reference_count": len(uncited_references),
        }

    trace_consistent = ranking_consistent
    trace_issues: list[str] = []
    if excluded_types != tuple(dict.fromkeys(excluded_types)):
        trace_consistent = False
        trace_issues.append("duplicate_excluded_candidate")
    for candidate in report.excluded_candidates:
        if candidate.status != "soft_excluded":
            trace_consistent = False
            trace_issues.append("excluded_candidate_status")
    for index, turn in enumerate(run_result.turns, 1):
        if turn.selected_question_id is not None and turn.selected_question_id not in state.asked_question_ids:
            trace_consistent = False
            trace_issues.append(f"turn_{index}_question")
        if turn.analyzed_answer_id is not None and turn.analyzed_answer_id not in answered_ids:
            trace_consistent = False
            trace_issues.append(f"turn_{index}_answer")
        if not set(turn.evidence_ids) <= set(evidence_ledger):
            trace_consistent = False
            trace_issues.append(f"turn_{index}_evidence")
        if turn.candidate_ranking:
            try:
                validate_candidate_ranking(turn.candidate_ranking, require_complete=True)
            except Exception:
                trace_consistent = False
                trace_issues.append(f"turn_{index}_ranking")
    if state.phase != "completed":
        trace_consistent = False
        trace_issues.append("terminal_phase")
    if report.stop_reason == "score_threshold_reached" and not state.threshold_stop_latched:
        trace_consistent = False
        trace_issues.append("threshold_latch")
    if state.threshold_stop_latched and report.stop_reason != "score_threshold_reached":
        trace_consistent = False
        trace_issues.append("stop_reason_latch")

    top_k = None
    if reference_type is not None:
        if reference_type not in SOCIONICS_TYPES:
            raise DataValidationError("reference_type is outside the 16-type label space")
        top_k = {
            "top1_hit": reference_type in ranking[:1],
            "top3_hit": reference_type in ranking[:3],
            "top4_hit": reference_type in ranking[:4],
        }
    return {
        "status": "available",
        "top_k": top_k,
        "ranking": {
            "valid": ranking_valid,
            "report_state_consistent": ranking_consistent,
            "top_candidate_count": len(top_types),
            "excluded_candidate_count": len(excluded_types),
        },
        "grounding": grounding,
        "trace": {"consistent": trace_consistent, "issues": tuple(dict.fromkeys(trace_issues))},
        "semantic_reasonableness": {
            "status": "not_scored",
            "reason": "gold_explanation_is_not_available_in_the_corpus",
        },
    }


check_final_answer = final_answer_checks


@dataclass(frozen=True, slots=True)
class GraphResult:
    """Strict evaluator projection of one compiled LangGraph terminal result."""

    graph_state: Mapping[str, Any]
    provenance: Mapping[str, Any]
    identity: Any
    run_result: RunResult
    evaluation_audit: tuple[Mapping[str, Any], ...] | None = None

    @property
    def run_id(self) -> str:
        return self.run_result.run_id

    @property
    def status(self) -> str:
        return self.run_result.status

    @property
    def state(self) -> RunState:
        return self.run_result.state

    @property
    def report(self) -> FinalReport | None:
        return self.run_result.report

    @property
    def turns(self) -> list[TurnRecord]:
        return self.run_result.turns

    @property
    def failure_code(self) -> str | None:
        return self.run_result.failure_code

    def to_run_result(self) -> RunResult:
        return self.run_result


def adapt_graph_result(
    value: Mapping[str, Any],
    *,
    pair_id: str | None = None,
    expected_identity: Any | None = None,
    expected_question_bank_digest: str | None = None,
) -> GraphResult:
    """Validate and restore the only result shape accepted for formal A1.

    This function intentionally accepts a mapping returned by ``GraphRuntime``
    only.  A legacy ``ToolLoopResult``/``RunResult`` object with a compatible
    ``state`` attribute is rejected before any coercion can occur.
    """

    if not isinstance(value, Mapping):
        raise DataValidationError("formal A1 requires a compiled LangGraph result mapping")
    try:
        from .graph.state import GRAPH_ENGINE_ID, GRAPH_RESULT_SCHEMA_VERSION, GRAPH_SCHEMA_VERSION, GraphIdentity
    except ImportError as exc:  # pragma: no cover - graph dependency is required in production
        raise DataValidationError("compiled LangGraph support is unavailable") from exc
    provenance = value.get("graph_provenance")
    if not isinstance(provenance, Mapping):
        raise DataValidationError("compiled graph provenance is required")
    if provenance.get("engine") != GRAPH_ENGINE_ID:
        raise DataValidationError("A1 result did not come from the supported compiled graph")
    if provenance.get("result_schema_version") != GRAPH_RESULT_SCHEMA_VERSION:
        raise DataValidationError("compiled graph result schema is unsupported")
    if value.get("graph_schema_version") != GRAPH_SCHEMA_VERSION or provenance.get("graph_schema_version") != GRAPH_SCHEMA_VERSION:
        raise DataValidationError("compiled graph schema version is invalid")
    thread_id = value.get("thread_id")
    run_id = value.get("run_id")
    if not isinstance(thread_id, str) or not isinstance(run_id, str) or not thread_id or not run_id:
        raise DataValidationError("compiled graph thread/run identity is required")
    if provenance.get("thread_id") != thread_id or provenance.get("run_id") != run_id:
        raise DataValidationError("compiled graph provenance thread/run mismatch")
    # A paired evaluation has one identity, and both LangGraph identity axes
    # must bind to it.  Checking only one axis lets a result from a different
    # thread or run be accepted when the other field happens to match.
    if pair_id is not None and (run_id != pair_id or thread_id != pair_id):
        raise DataValidationError("compiled graph run does not match evaluation pair")
    identity_value = value.get("identity")
    if not isinstance(identity_value, Mapping):
        raise DataValidationError("compiled graph behavior identity is required")
    try:
        identity = GraphIdentity.from_mapping(identity_value)
    except (TypeError, ValueError) as exc:
        raise DataValidationError("compiled graph behavior identity is invalid") from exc
    identity_digest = value.get("identity_digest")
    if identity_digest != identity.digest:
        raise DataValidationError("compiled graph identity digest mismatch")
    if provenance.get("identity_digest") not in (None, identity_digest):
        raise DataValidationError("compiled graph provenance identity mismatch")
    if expected_identity is not None:
        expected = expected_identity if isinstance(expected_identity, GraphIdentity) else GraphIdentity.from_mapping(expected_identity)
        if expected != identity:
            raise DataValidationError("compiled graph behavior identity differs from evaluation identity")
    if expected_question_bank_digest is not None and identity.question_bank_digest not in {
        expected_question_bank_digest,
        "qb_" + expected_question_bank_digest[:24],
    }:
        raise DataValidationError("compiled graph question-bank identity mismatch")
    nested = value.get("result")
    if not isinstance(nested, Mapping):
        raise DataValidationError("compiled graph result projection is required")
    status = str(value.get("status", nested.get("status", "failed")))
    if status not in {"completed", "failed", "paused", "running"}:
        raise DataValidationError("compiled graph status is invalid")
    state_value = nested.get("state")
    if not isinstance(state_value, Mapping):
        checkpoint = value.get("domain_checkpoint")
        state_value = checkpoint.get("state") if isinstance(checkpoint, Mapping) else None
    domain_state = _restore_graph_domain_state(
        state_value,
        status=status,
        identity=identity,
        run_id=run_id,
    )
    if domain_state.run_id != str(nested.get("run_id", domain_state.run_id)):
        raise DataValidationError("compiled graph domain/run identity mismatch")
    if domain_state.respondent_id != identity.respondent_id:
        raise DataValidationError("compiled graph respondent identity mismatch")
    if domain_state.protocol_version != identity.protocol_version:
        raise DataValidationError("compiled graph protocol identity mismatch")
    if domain_state.model_version != identity.model_version:
        raise DataValidationError("compiled graph model identity mismatch")
    if domain_state.question_bank_version != identity.question_bank_version:
        raise DataValidationError("compiled graph question-bank version mismatch")
    if domain_state.question_bank_digest not in {
        identity.question_bank_digest,
        "qb_" + identity.question_bank_digest[:24],
    }:
        raise DataValidationError("compiled graph question-bank digest mismatch")
    if domain_state.runtime_policy_name and domain_state.runtime_policy_name != identity.policy_name:
        raise DataValidationError("compiled graph policy identity mismatch")
    if domain_state.runtime_policy_version != identity.policy_version:
        raise DataValidationError("compiled graph policy version mismatch")
    # ``GraphIdentity.policy_digest`` includes the graph's retry/turn budget,
    # while the domain checkpoint digest covers the policy semantic config
    # alone.  Both are retained in the artifact; comparing them byte-for-byte
    # would reject a valid graph result for the wrong layer of identity.
    if domain_state.runtime_policy_digest is not None and not isinstance(domain_state.runtime_policy_digest, str):
        raise DataValidationError("compiled graph policy digest is invalid")
    if domain_state.tool_schema_digest not in {None, identity.tool_schema_digest}:
        raise DataValidationError("compiled graph tool schema identity mismatch")
    report = _final_report_from_mapping(nested.get("report"), domain_state, required=status == "completed")
    turns = _turns_from_graph(nested, state_value, domain_state)
    # Terminal graph nodes keep the stable code on the envelope's
    # ``error_code`` channel, while an injected runner may put it inside the
    # nested result.  Prefer an explicit failure code and fall back to the
    # envelope error so a bounded repair exhaustion is not misclassified as
    # the first policy rejection.
    envelope_failed = value.get("status") == "failed" or value.get("phase") == "failed"
    failure_code = (
        value.get("failure_code")
        or (value.get("error_code") if envelope_failed else None)
        or nested.get("failure_code")
        or value.get("error_code")
    )
    if failure_code is not None and not isinstance(failure_code, str):
        raise DataValidationError("compiled graph failure code is invalid")
    run_result = RunResult(
        run_id=run_id,
        status=status,
        state=domain_state,
        report=report,
        turns=list(turns),
        failure_code=failure_code,
        failure_message=None,
    )
    raw_audit = value.get("evaluation_audit", nested.get("evaluation_audit"))
    audit: tuple[Mapping[str, Any], ...] | None
    if raw_audit is None:
        audit = None
    elif isinstance(raw_audit, Sequence) and not isinstance(raw_audit, (str, bytes)) and all(isinstance(item, Mapping) for item in raw_audit):
        audit = tuple(dict(item) for item in raw_audit)
    else:
        raise DataValidationError("compiled graph evaluation audit is invalid")
    return GraphResult(
        graph_state=dict(value),
        provenance=dict(provenance),
        identity=identity,
        run_result=run_result,
        evaluation_audit=audit,
    )


graph_result_adapter = adapt_graph_result


def _failure_category(code: str | None) -> str:
    value = code or "incomplete_run"
    if value == "checkpoint_error" or "checkpoint" in value:
        return "checkpoint"
    if value == "decision_repair_exhausted" or "repair" in value:
        return "repair_exhaustion"
    if value == "invalid_agent_response" or "schema" in value:
        return "schema"
    if value.startswith("provider_") or value.startswith("http_"):
        return "provider"
    if value.startswith("policy_") or value in {
        "questions_stopped_after_convergence",
        "quadra_verification_incomplete",
        "invalid_quadra_assessment",
    }:
        return "policy"
    return "incomplete_run"


@dataclass(frozen=True, slots=True)
class EvaluationArm:
    arm: str
    status: str
    model_version: str
    score: RunScore | None = None
    failure_code: str | None = None
    failure_category: str | None = None
    trajectory: A1Trajectory | None = None
    telemetry: OperationalTelemetry = OperationalTelemetry()
    runtime_identity: Mapping[str, Any] | None = None
    evaluation_audit: tuple[Mapping[str, Any], ...] | None = None
    final_answer_checks: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.arm not in {"B0", "A1"}:
            raise DataValidationError("evaluation arm must be B0 or A1")
        if self.status not in {"completed", "failed"}:
            raise DataValidationError("evaluation arm status is invalid")
        if not isinstance(self.model_version, str) or not self.model_version:
            raise DataValidationError("evaluation arm model_version is required")
        if self.status == "failed" and self.score is not None:
            raise DataValidationError("failed evaluation arm cannot contain a score")
        if self.status == "completed" and self.failure_code is not None:
            raise DataValidationError("completed evaluation arm cannot contain failure_code")
        if self.evaluation_audit is not None:
            if any(not isinstance(item, Mapping) for item in self.evaluation_audit):
                raise DataValidationError("evaluation audit entries must be objects")
            forbidden = {"answer", "answer_text", "text", "source_quote", "arguments", "request", "response"}
            if any(
                key in forbidden
                for entry in self.evaluation_audit
                for key in entry
            ):
                raise DataValidationError("evaluation audit contains private fields")
        if self.final_answer_checks is not None and not isinstance(self.final_answer_checks, Mapping):
            raise DataValidationError("final answer checks must be an object")

    @classmethod
    def from_dict(
        cls,
        value: Mapping[str, Any],
        *,
        reference_type: str | None = None,
        pair_id: str | None = None,
    ) -> "EvaluationArm":
        if not isinstance(value, Mapping):
            raise DataValidationError("evaluation arm must be an object")
        arm = value.get("arm")
        status = value.get("status")
        model_version = value.get("model_version")
        if arm not in {"B0", "A1"} or status not in {"completed", "failed"}:
            raise DataValidationError("evaluation arm identity is invalid")
        if not isinstance(model_version, str) or not model_version:
            raise DataValidationError("evaluation arm model_version is required")
        raw_score = value.get("score")
        score = None
        if raw_score is not None:
            if status != "completed" or not isinstance(raw_score, Mapping):
                raise DataValidationError("evaluation arm score is invalid")
            score = RunScore.from_dict(raw_score, reference_type=reference_type)
            if pair_id is not None and score.run_id != pair_id:
                raise DataValidationError("evaluation arm score does not match pair")
        raw_trajectory = value.get("trajectory")
        trajectory = None if raw_trajectory is None else A1Trajectory.from_dict(raw_trajectory)
        telemetry = OperationalTelemetry.from_dict(value.get("telemetry"))
        runtime_identity = value.get("runtime_identity")
        if runtime_identity is not None and not isinstance(runtime_identity, Mapping):
            raise DataValidationError("evaluation arm runtime identity is invalid")
        raw_audit = value.get("evaluation_audit")
        evaluation_audit = None
        if raw_audit is not None:
            if not isinstance(raw_audit, Sequence) or isinstance(raw_audit, (str, bytes)):
                raise DataValidationError("evaluation audit must be a list")
            evaluation_audit = tuple(dict(item) for item in raw_audit if isinstance(item, Mapping))
            if len(evaluation_audit) != len(raw_audit):
                raise DataValidationError("evaluation audit entries must be objects")
        final_checks = value.get("final_answer_checks")
        if final_checks is not None and not isinstance(final_checks, Mapping):
            raise DataValidationError("final answer checks must be an object")
        return cls(
            arm=arm,
            status=status,
            model_version=model_version,
            score=score,
            failure_code=value.get("failure_code"),
            failure_category=value.get("failure_category"),
            trajectory=trajectory,
            telemetry=telemetry,
            runtime_identity=None if runtime_identity is None else dict(runtime_identity),
            evaluation_audit=evaluation_audit,
            final_answer_checks=None if final_checks is None else dict(final_checks),
        )

    def to_dict(self, *, include_reference: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "arm": self.arm,
            "status": self.status,
            "model_version": self.model_version,
            "failure_code": self.failure_code,
            "failure_category": self.failure_category,
            "trajectory": None if self.trajectory is None else self.trajectory.to_dict(),
            "telemetry": self.telemetry.to_dict(),
            "runtime_identity": None if self.runtime_identity is None else dict(self.runtime_identity),
            "evaluation_audit": (
                None
                if self.evaluation_audit is None
                else [dict(item) for item in self.evaluation_audit]
            ),
        }
        if include_reference and self.score is not None:
            result["score"] = self.score.to_dict(include_reference=True)
        if include_reference and self.final_answer_checks is not None:
            result["final_answer_checks"] = dict(self.final_answer_checks)
        return result


def b0_arm(
    pair_id: str,
    result: BaselineResult,
    reference_type: str,
    *,
    telemetry: OperationalTelemetry | None = None,
) -> EvaluationArm:
    if result.baseline_id != "B0":
        raise DataValidationError("formal paired evaluation accepts B0 only")
    score = score_baseline(
        run_id=pair_id,
        candidate_ranking=result.response.candidate_ranking,
        reference_type=reference_type,
    )
    resolved_telemetry = telemetry
    if resolved_telemetry is None:
        resolved_telemetry = OperationalTelemetry(
            **{
                key: result.telemetry.get(key)
                for key in (
                    "model_turns",
                    "http_attempts",
                    "latency_ms",
                    "input_tokens",
                    "output_tokens",
                    "total_tokens",
                )
                if result.telemetry.get(key) is not None
            }
        )
    return EvaluationArm(
        arm="B0",
        status="completed",
        model_version=result.model_version,
        score=score,
        telemetry=resolved_telemetry,
    )


def a1_arm(
    pair_id: str,
    result: Mapping[str, Any],
    reference_type: str,
    *,
    expected_identity: Any | None = None,
    expected_question_bank_digest: str | None = None,
) -> EvaluationArm:
    """Score one strict compiled-graph result as the formal A1 arm.

    A legacy ``RunResult``/``ToolLoopResult`` is intentionally not coerced at
    this boundary.  The graph adapter verifies provenance and identity first,
    then this function scores the validated domain projection.
    """

    adapted = adapt_graph_result(
        result,
        pair_id=pair_id,
        expected_identity=expected_identity,
        expected_question_bank_digest=expected_question_bank_digest,
    )
    state = adapted.state
    identity = adapted.identity
    if identity.policy_name != CURRENT_A1_POLICY or state.runtime_policy_name != CURRENT_A1_POLICY:
        raise DataValidationError("A1 evaluation requires the current single-turn threshold policy")
    if state.respondent_id is not None and pair_id != pair_id_for(state.respondent_id):
        raise DataValidationError("A1 result respondent does not match the evaluation pair")
    telemetry = OperationalTelemetry.from_entries(state.provider_telemetry)
    config = state.runtime_policy_config
    runtime_identity: dict[str, Any] = {
        "graph_engine": adapted.provenance.get("engine"),
        "graph_schema_version": adapted.provenance.get("graph_schema_version"),
        "result_schema_version": adapted.provenance.get("result_schema_version"),
        "protocol_version": identity.protocol_version,
        "question_bank_version": identity.question_bank_version,
        "question_bank_digest": identity.question_bank_digest,
        "model_version": identity.model_version,
        "policy_name": identity.policy_name,
        "policy_version": identity.policy_version,
        "policy_digest": identity.policy_digest,
        "tool_schema_digest": identity.tool_schema_digest,
        "domain_policy_digest": state.runtime_policy_digest,
        "quadra_rules_version": config.get("quadra_rules_version"),
        "quadra_rules_digest": config.get("quadra_rules_digest"),
        "quadra_gate": config.get("quadra_gate"),
    }
    report = adapted.report
    if adapted.status != "completed" or report is None:
        code = adapted.failure_code or "incomplete_run"
        return EvaluationArm(
            arm="A1",
            status="failed",
            model_version=identity.model_version,
            failure_code=code,
            failure_category=_failure_category(code),
            telemetry=telemetry,
            runtime_identity=runtime_identity,
            evaluation_audit=adapted.evaluation_audit,
            final_answer_checks=final_answer_checks(adapted, reference_type=reference_type),
        )
    score = score_run(adapted.run_result, reference_type)
    trajectory = A1Trajectory.from_state(state, stop_reason=report.stop_reason)
    return EvaluationArm(
        arm="A1",
        status="completed",
        model_version=identity.model_version,
        score=score,
        trajectory=trajectory,
        telemetry=telemetry,
        runtime_identity=runtime_identity,
        evaluation_audit=adapted.evaluation_audit,
        final_answer_checks=final_answer_checks(adapted, reference_type=reference_type),
    )


def failed_arm(arm: str, *, model_version: str, failure_code: str) -> EvaluationArm:
    if arm not in {"B0", "A1"}:
        raise DataValidationError("evaluation arm must be B0 or A1")
    return EvaluationArm(
        arm=arm,
        status="failed",
        model_version=model_version,
        failure_code=failure_code,
        failure_category=_failure_category(failure_code),
    )


@dataclass(frozen=True, slots=True)
class PairedEvaluation:
    pair_id: str
    respondent_id: str
    reference_type: str
    b0: EvaluationArm
    a1: EvaluationArm
    partition: str = "frozen"

    def __post_init__(self) -> None:
        if self.reference_type not in SOCIONICS_TYPES:
            raise DataValidationError("paired reference label is invalid")
        if self.b0.arm != "B0" or self.a1.arm != "A1":
            raise DataValidationError("paired evaluation arm identity is invalid")
        if self.partition not in {"development", "frozen"}:
            raise DataValidationError("paired evaluation partition is invalid")
        if self.pair_id != pair_id_for(self.respondent_id):
            raise DataValidationError("paired evaluation respondent identity is invalid")
        for arm in (self.b0, self.a1):
            if arm.score is not None and arm.score.run_id != self.pair_id:
                raise DataValidationError("paired score does not use the shared pair ID")

    @classmethod
    def from_dict(
        cls,
        value: Mapping[str, Any],
        *,
        reference_type: str | None = None,
        partition: str | None = None,
    ) -> "PairedEvaluation":
        if not isinstance(value, Mapping):
            raise DataValidationError("paired evaluation must be an object")
        pair_id = value.get("pair_id")
        respondent_id = value.get("respondent_id")
        resolved_reference = reference_type or value.get("reference_type")
        if not isinstance(pair_id, str) or not pair_id:
            raise DataValidationError("paired evaluation pair_id is required")
        if not isinstance(respondent_id, str) or not respondent_id:
            raise DataValidationError("paired evaluation respondent_id is required")
        if not isinstance(resolved_reference, str):
            raise DataValidationError("paired evaluation reference_type is required")
        raw_b0 = value.get("b0")
        raw_a1 = value.get("a1")
        if not isinstance(raw_b0, Mapping) or not isinstance(raw_a1, Mapping):
            raise DataValidationError("paired evaluation arms are required")
        return cls(
            pair_id=pair_id,
            respondent_id=respondent_id,
            reference_type=resolved_reference,
            b0=EvaluationArm.from_dict(raw_b0, reference_type=resolved_reference, pair_id=pair_id),
            a1=EvaluationArm.from_dict(raw_a1, reference_type=resolved_reference, pair_id=pair_id),
            partition=partition or str(value.get("partition", "frozen")),
        )

    def to_dict(self, *, include_reference: bool = False) -> dict[str, Any]:
        result = {
            "pair_id": self.pair_id,
            "respondent_id": self.respondent_id,
            "b0": self.b0.to_dict(include_reference=include_reference),
            "a1": self.a1.to_dict(include_reference=include_reference),
            "partition": self.partition,
        }
        if include_reference:
            result["reference_type"] = self.reference_type
        return result


def evaluate_frozen_case(
    frozen: FrozenEvaluationCase,
    *,
    b0_runner: Callable[[AgentCase], BaselineResult],
    a1_runner: Callable[[AgentCase], RunResult | Any],
) -> PairedEvaluation:
    """Run both arms while keeping the evaluator label out of runner calls."""

    try:
        baseline_result = b0_runner(frozen.case)
    except AdapterError as exc:
        code = getattr(exc, "code", None) or "provider_request_error"
        left = failed_arm("B0", model_version="unavailable", failure_code=code)
    except SchemaError:
        left = failed_arm("B0", model_version="unavailable", failure_code="invalid_agent_response")
    else:
        left = b0_arm(frozen.pair_id, baseline_result, frozen.reference_type)

    a1_result = a1_runner(frozen.case)
    right = a1_arm(frozen.pair_id, a1_result, frozen.reference_type)
    return PairedEvaluation(
        pair_id=frozen.pair_id,
        respondent_id=frozen.case.respondent_id,
        reference_type=frozen.reference_type,
        b0=left,
        a1=right,
    )


def evaluate_frozen_cohort(
    cohort: FrozenEvaluationCohort,
    *,
    b0_runner: Callable[[AgentCase], BaselineResult],
    a1_runner: Callable[[AgentCase], RunResult | Any],
) -> tuple[PairedEvaluation, ...]:
    return tuple(
        evaluate_frozen_case(frozen, b0_runner=b0_runner, a1_runner=a1_runner)
        for frozen in cohort.cases
    )


def _distribution(values: Iterable[int | float | None]) -> dict[str, Any]:
    observed = sorted(float(value) for value in values if value is not None)
    if not observed:
        return {"observed": 0, "sum": None, "mean": None, "median": None, "p90": None}
    index = max(0, min(len(observed) - 1, (9 * len(observed) + 9) // 10 - 1))
    return {
        "observed": len(observed),
        "sum": sum(observed),
        "mean": statistics.fmean(observed),
        "median": statistics.median(observed),
        "p90": observed[index],
    }


def _rate(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def aggregate_final_answer_checks(
    checks: Iterable[Mapping[str, Any] | None],
    *,
    include_reference: bool,
    cohort_size: int,
) -> dict[str, Any]:
    """Aggregate objective final-answer checks without inventing a rubric."""

    values = tuple(check for check in checks if isinstance(check, Mapping))
    available = tuple(check for check in values if check.get("status") == "available")

    def bool_metric(path: tuple[str, ...]) -> dict[str, Any]:
        observed = [
            check
            for check in available
            if _nested_value(check, path) is not None
        ]
        numerator = sum(bool(_nested_value(check, path)) for check in observed)
        denominator = len(observed)
        return {"numerator": numerator, "denominator": denominator, "rate": _rate(numerator, denominator)}

    result: dict[str, Any] = {
        "status": "available" if len(values) == cohort_size else "unavailable",
        "observed": len(values),
        "completed": len(available),
        "denominator": cohort_size,
        "ranking": {
            "valid": bool_metric(("ranking", "valid")),
            "report_state_consistent": bool_metric(("ranking", "report_state_consistent")),
        },
        "grounding": {
            "valid": bool_metric(("grounding", "valid")),
            "available": sum(check.get("grounding", {}).get("status") == "available" for check in available),
            "zero_reference_count": sum(
                int(check.get("grounding", {}).get("zero_reference_count", 0) or 0)
                for check in available
                if isinstance(check.get("grounding"), Mapping)
            ),
            "uncited_reference_count": sum(
                int(check.get("grounding", {}).get("uncited_reference_count", 0) or 0)
                for check in available
                if isinstance(check.get("grounding"), Mapping)
            ),
        },
        "trace": {"consistent": bool_metric(("trace", "consistent"))},
        "semantic_reasonableness": {
            "status": "not_scored",
            "reason": "gold_explanation_is_not_available_in_the_corpus",
        },
    }
    if include_reference:
        result["top_k"] = {
            name: {
                "numerator": sum(bool(check.get("top_k", {}).get(name)) for check in available),
                "denominator": len(available),
                "rate": _rate(
                    sum(bool(check.get("top_k", {}).get(name)) for check in available),
                    len(available),
                ),
            }
            for name in ("top1_hit", "top3_hit", "top4_hit")
        }
    return result


def _nested_value(value: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    current: Any = value
    for key in path:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def aggregate_paired_evaluations(
    pairs: Iterable[PairedEvaluation],
    *,
    identity: EvaluationIdentity,
    include_reference: bool = True,
    _include_partitions: bool = True,
) -> dict[str, Any]:
    values = tuple(sorted(pairs, key=lambda pair: pair.pair_id))
    if len({pair.pair_id for pair in values}) != len(values):
        raise DataValidationError("paired evaluation IDs must be unique")
    b0_scores = tuple(pair.b0.score for pair in values if pair.b0.score is not None)
    a1_scores = tuple(pair.a1.score for pair in values if pair.a1.score is not None)
    paired_b0 = tuple(pair.b0.score for pair in values if pair.b0.score is not None and pair.a1.score is not None)
    paired_a1 = tuple(pair.a1.score for pair in values if pair.b0.score is not None and pair.a1.score is not None)
    a1_trajectories = tuple(pair.a1.trajectory for pair in values if pair.a1.trajectory is not None)
    b0_models = {pair.b0.model_version for pair in values if pair.b0.status == "completed"}
    a1_models = {pair.a1.model_version for pair in values if pair.a1.status == "completed"}
    if len(b0_models) > 1 or len(a1_models) > 1:
        raise DataValidationError("one evaluation report cannot mix model versions within an arm")
    runtime_identities = {
        json.dumps(dict(pair.a1.runtime_identity), ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        for pair in values
        if pair.a1.status == "completed" and pair.a1.runtime_identity is not None
    }
    if len(runtime_identities) > 1:
        raise DataValidationError("one evaluation report cannot mix A1 runtime identities")

    failures: dict[str, dict[str, int]] = {"B0": {}, "A1": {}}
    for pair in values:
        for arm in (pair.b0, pair.a1):
            if arm.status == "failed":
                category = arm.failure_category or "incomplete_run"
                failures[arm.arm][category] = failures[arm.arm].get(category, 0) + 1

    operational: dict[str, Any] = {}
    for arm_name in ("B0", "A1"):
        arms = [pair.b0 if arm_name == "B0" else pair.a1 for pair in values]
        operational[arm_name] = {
            key: _distribution(getattr(arm.telemetry, key) for arm in arms)
            for key in ("model_turns", "http_attempts", "latency_ms", "input_tokens", "output_tokens", "total_tokens")
        }

    result: dict[str, Any] = {
        "schema_version": "b0-a1-paired-evaluation.v2",
        "identity": identity.to_dict(),
        "protocols": {
            "B0": {"model_version": next(iter(b0_models), None), "mode": "full_24q_direct"},
            "A1": {
                "model_version": next(iter(a1_models), None),
                "runtime_identity": None if not runtime_identities else json.loads(next(iter(runtime_identities))),
            },
        },
        "cohort_size": len(values),
        "paired_completed": len(paired_b0),
        "arm_completion": {
            "B0": {"completed": len(b0_scores), "failed": len(values) - len(b0_scores)},
            "A1": {"completed": len(a1_scores), "failed": len(values) - len(a1_scores)},
        },
        "failures": failures,
        "outcomes": {
            "B0": aggregate_run_scores(b0_scores, cohort_size=len(values))["outcomes"],
            "A1": aggregate_run_scores(a1_scores, cohort_size=len(values))["outcomes"],
        },
        "failure_aware": {
            "B0": aggregate_run_scores(b0_scores, cohort_size=len(values))["failure_aware"],
            "A1": aggregate_run_scores(a1_scores, cohort_size=len(values))["failure_aware"],
        },
        "coverage": {
            "B0": aggregate_run_scores(b0_scores, cohort_size=len(values))["coverage"],
            "A1": aggregate_run_scores(a1_scores, cohort_size=len(values))["coverage"],
            "paired": {
                "numerator": len(paired_b0),
                "denominator": len(values),
                "rate": _rate(len(paired_b0), len(values)),
            },
        },
        "a1_mechanism": {
            "questions": _distribution(item.answered_question_count for item in a1_trajectories),
            "first_convergence_questions": _distribution(item.first_convergence_question_count for item in a1_trajectories),
            "final_gate_questions": _distribution(item.final_gate_question_count for item in a1_trajectories),
            "stopped_before_q24": sum(item.stopped_before_q24 for item in a1_trajectories),
            "q24_uncertain": sum(item.answered_question_count == 24 and item.uncertain for item in a1_trajectories),
            "quadra_status_counts": _counts(item.quadra_status for item in a1_trajectories),
        },
        "operational": operational,
        "trajectory": aggregate_trajectory_metrics(
            (pair.a1.evaluation_audit for pair in values),
            cohort_size=len(values),
        ),
        "final_answer": aggregate_final_answer_checks(
            (pair.a1.final_answer_checks for pair in values),
            include_reference=include_reference,
            cohort_size=len(values),
        ),
    }
    if include_reference:
        result["accuracy"] = {
            "B0": aggregate_scores(b0_scores),
            "A1": aggregate_scores(a1_scores),
        }
        paired = paired_score_differences(paired_b0, paired_a1, left_name="B0", right_name="A1")
        transitions: dict[str, int] = {}
        for left, right in zip(paired_b0, paired_a1):
            key = f"{left.predicted_type}->{right.predicted_type}"
            transitions[key] = transitions.get(key, 0) + 1
        paired["prediction_transitions"] = dict(sorted(transitions.items()))
        result["paired_comparison"] = paired
        result["accuracy"] = {
            "B0": aggregate_scores(b0_scores),
            "A1": aggregate_scores(a1_scores),
        }
        # Keep the old conditional accuracy shape above while exposing the
        # explicit whole-cohort metric boundary to new consumers.
        result["result_metrics"] = {
            "B0": aggregate_run_scores(b0_scores, cohort_size=len(values)),
            "A1": aggregate_run_scores(a1_scores, cohort_size=len(values)),
        }
    if not include_reference:
        # The safe projection is an operational report, not a correctness
        # report.  Every field below is computed from evaluator-only labels
        # (directly or through ``aggregate_run_scores``), so retaining it
        # would let a consumer recover success/partial/incorrect outcomes or
        # failure-aware Top-k without seeing the label itself.  Keep the
        # label-free completion, mechanism, trajectory, and cost views above.
        result.pop("pairs", None)
        result.pop("outcomes", None)
        result.pop("failure_aware", None)
        result.pop("coverage", None)
        result.pop("accuracy", None)
        result.pop("paired_comparison", None)
        result.pop("result_metrics", None)
        # Final-answer validity/grounding/trace checks are correctness
        # projections too.  They remain available in the private report;
        # safe artifacts expose no correctness signal at all.
        result.pop("final_answer", None)
    elif include_reference:
        result["pairs"] = [pair.to_dict(include_reference=True) for pair in values]
    if _include_partitions:
        for partition in ("development", "frozen"):
            subset = tuple(pair for pair in values if pair.partition == partition)
            result.setdefault("partitions", {})[partition] = aggregate_paired_evaluations(
                subset,
                identity=replace(identity, split=partition),
                include_reference=include_reference,
                _include_partitions=False,
            )
        # The top-level report is the overall view; this explicit alias makes
        # downstream consumers able to iterate all three views uniformly.
        result.setdefault("partitions", {})["overall"] = aggregate_paired_evaluations(
            values,
            identity=identity,
            include_reference=include_reference,
            _include_partitions=False,
        )
    return result


def _counts(values: Iterable[str | None]) -> dict[str, int]:
    result: dict[str, int] = {}
    for value in values:
        key = value or "unavailable"
        result[key] = result.get(key, 0) + 1
    return dict(sorted(result.items()))


def render_safe_evaluation_markdown(report: Mapping[str, Any]) -> str:
    """Render operational/mechanism results without labels or correctness."""

    identity = report.get("identity", {})
    completion = report.get("arm_completion", {})
    mechanism = report.get("a1_mechanism", {})
    questions = mechanism.get("questions", {})
    lines = [
        "# B0 / A1 配对评测运行摘要",
        "",
        f"- 数据集版本：`{identity.get('dataset_version', 'unavailable')}`",
        f"- Freeze manifest：`{identity.get('manifest_sha256', 'unavailable')}`",
        f"- 总案例数：{report.get('cohort_size', 0)}",
        f"- 双侧成功：{report.get('paired_completed', 0)}",
        "",
        "## 完成情况",
        "",
    ]
    for arm in ("B0", "A1"):
        arm_value = completion.get(arm, {})
        lines.append(f"- {arm}：成功 {arm_value.get('completed', 0)}，失败 {arm_value.get('failed', 0)}")
    lines += [
        "",
        "## A1 机制运行情况",
        "",
        f"- 有题数记录的案例：{questions.get('observed', 0)}",
        f"- 平均使用题数：{_display_number(questions.get('mean'))}",
        f"- 中位使用题数：{_display_number(questions.get('median'))}",
        f"- P90 使用题数：{_display_number(questions.get('p90'))}",
        f"- 24 题前通过收敛与 Quadra gate：{mechanism.get('stopped_before_q24', 0)}",
        f"- 到 q24 仍不确定：{mechanism.get('q24_uncertain', 0)}",
        "",
        "## 失败分类",
        "",
    ]
    failures = report.get("failures", {})
    for arm in ("B0", "A1"):
        values = failures.get(arm, {})
        rendered = "、".join(f"{key}={value}" for key, value in sorted(values.items())) or "无"
        lines.append(f"- {arm}：{rendered}")
    lines += [
        "",
        "> 此安全摘要不包含正确类型、逐案例正误、预测结果、回答文本或模型自由推理。准确率只保存在 evaluator-private JSON 中。",
        "",
    ]
    return "\n".join(lines)


def _display_number(value: Any) -> str:
    if value is None:
        return "unavailable"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def write_paired_evaluation_artifacts(
    pairs: Iterable[PairedEvaluation],
    *,
    identity: EvaluationIdentity,
    private_json_path: str | Path,
    safe_json_path: str | Path,
    safe_markdown_path: str | Path,
) -> tuple[Path, Path, Path]:
    """Write private/safe projections as one rollback-capable artifact set."""

    values = tuple(pairs)
    private_report = aggregate_paired_evaluations(values, identity=identity, include_reference=True)
    safe_report = aggregate_paired_evaluations(values, identity=identity, include_reference=False)
    destinations = tuple(Path(path) for path in (private_json_path, safe_json_path, safe_markdown_path))
    if len({path.resolve() for path in destinations}) != len(destinations):
        raise ValueError("evaluation artifact paths must be distinct")
    payloads = (
        (json.dumps(private_report, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode("utf-8"),
        (json.dumps(safe_report, ensure_ascii=True, sort_keys=True, indent=2) + "\n").encode("utf-8"),
        render_safe_evaluation_markdown(safe_report).encode("utf-8"),
    )
    staged: dict[Path, Path] = {}
    backups: dict[Path, Path] = {}
    promoted: list[Path] = []
    try:
        for destination, payload in zip(destinations, payloads):
            destination.parent.mkdir(parents=True, exist_ok=True)
            descriptor, raw_path = tempfile.mkstemp(prefix=f".{destination.name}.staging-", dir=destination.parent)
            stage = Path(raw_path)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            staged[destination] = stage
        for destination in destinations:
            if destination.exists():
                backup = destination.with_name(f".{destination.name}.backup-{uuid.uuid4().hex}")
                os.replace(destination, backup)
                backups[destination] = backup
            os.replace(staged[destination], destination)
            promoted.append(destination)
        for backup in backups.values():
            backup.unlink(missing_ok=True)
        return destinations
    except Exception:
        for destination in reversed(promoted):
            destination.unlink(missing_ok=True)
        for destination, backup in backups.items():
            if backup.exists():
                os.replace(backup, destination)
        raise
    finally:
        for stage in staged.values():
            stage.unlink(missing_ok=True)
        for backup in backups.values():
            backup.unlink(missing_ok=True)


__all__ = [
    "A1Trajectory",
    "CURRENT_A1_POLICY",
    "EvaluationArm",
    "EvaluationIdentity",
    "FrozenEvaluationCase",
    "FrozenEvaluationCohort",
    "OperationalTelemetry",
    "PairedEvaluation",
    "a1_arm",
    "aggregate_paired_evaluations",
    "aggregate_final_answer_checks",
    "b0_arm",
    "evaluate_frozen_case",
    "evaluate_frozen_cohort",
    "failed_arm",
    "load_frozen_evaluation_cohort",
    "load_evaluation_cohort",
    "GraphResult",
    "adapt_graph_result",
    "graph_result_adapter",
    "canonical_digest",
    "question_bank_digest",
    "validate_question_bank_digest",
    "final_answer_checks",
    "check_final_answer",
    "pair_id_for",
    "render_safe_evaluation_markdown",
    "write_paired_evaluation_artifacts",
]
