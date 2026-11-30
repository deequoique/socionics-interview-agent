"""Sanitized 24Q dataset contracts, grouping, freezing, and exports.

This module works on a normalized JSONL interchange format.  Conversion/OCR
of DOC/PDF/JPG sources belongs in a separately reviewed preprocessing step;
the original files are never modified by these helpers.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping, Sequence

from .constants import QUESTION_IDS, QUESTIONNAIRE_VERSION, SOCIONICS_TYPES
from .errors import DataValidationError, LeakageError, SchemaError
from .schemas import AgentCase, Answer, QuestionBank, derive_answer_id, normalize_question_id


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_ANONYMOUS_RE = re.compile(r"^(?:r|g|a)_[0-9a-f]{12,64}$", re.IGNORECASE)


def anonymous_id(raw_value: str, *, salt: str = "", prefix: str = "r") -> str:
    """Return a stable opaque ID; raw names never appear in the result."""

    if not isinstance(raw_value, str) or not raw_value.strip():
        raise DataValidationError("raw identifier must be a non-empty string")
    if not re.fullmatch(r"[a-z]", prefix):
        raise DataValidationError("identifier prefix must be one lowercase letter")
    digest = hashlib.sha256(f"{salt}\0{raw_value.strip()}".encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:20]}"


def source_sha256(path: str | Path) -> str:
    """Hash a source file without including its path in any exported record."""

    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _parse_answers(value: Any, respondent_id: str) -> tuple[Answer, ...]:
    if isinstance(value, Mapping):
        value = [
            {"question_id": question_id, "text": answer_text}
            for question_id, answer_text in value.items()
        ]
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise SchemaError("dataset record requires an answers list")
    answers: list[Answer] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise SchemaError("each answer must be an object")
        raw = dict(item)
        question_id = normalize_question_id(raw.get("question_id", raw.get("question")))
        raw["question_id"] = question_id
        raw.setdefault("answer_id", derive_answer_id(respondent_id, question_id))
        answers.append(Answer.from_dict(raw))
    if len({answer.question_id for answer in answers}) != len(answers):
        raise DataValidationError("a record contains duplicate question IDs")
    return tuple(answers)


@dataclass(frozen=True, slots=True)
class DatasetRecord:
    """One normalized source file with its internal reference label.

    ``source_file`` and ``final_type`` are intentionally internal fields.  A
    record is projected to :class:`AgentCase` before it reaches an adapter.
    """

    respondent_id: str
    respondent_group_id: str
    questionnaire_version: str
    answers: tuple[Answer, ...]
    final_type: str
    source_sha256: str
    quality_status: str = "core_24q"
    source_file: str | None = None
    is_retest: bool = False
    label_source: str = "consensus_reference"

    def __post_init__(self) -> None:
        if not isinstance(self.respondent_id, str) or not _ANONYMOUS_RE.fullmatch(self.respondent_id):
            raise DataValidationError("respondent_id must be an opaque anonymous ID")
        if not isinstance(self.respondent_group_id, str) or not _ANONYMOUS_RE.fullmatch(self.respondent_group_id):
            raise DataValidationError("respondent_group_id must be an opaque anonymous ID")
        if self.final_type not in SOCIONICS_TYPES:
            raise DataValidationError("final_type is outside the 16-type label space")
        if not isinstance(self.source_sha256, str) or not _SHA256_RE.fullmatch(self.source_sha256):
            raise DataValidationError("source_sha256 must be a SHA-256 hex digest")
        if not self.answers:
            raise DataValidationError("dataset record must contain answers")
        if self.quality_status not in {"core_24q", "stress_sparse_or_irregular", "retest_cross_version"}:
            raise DataValidationError("unknown quality_status")
        if not isinstance(self.is_retest, bool):
            raise DataValidationError("is_retest must be boolean")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "DatasetRecord":
        if not isinstance(value, Mapping):
            raise SchemaError("dataset record must be an object")
        respondent_id = value.get("respondent_id")
        group_id = value.get("respondent_group_id", value.get("group_id"))
        answers = _parse_answers(value.get("answers"), respondent_id)
        source_hash = value.get("source_sha256")
        if not isinstance(source_hash, str):
            raise SchemaError("source_sha256 is required for normalized records")
        return cls(
            respondent_id=respondent_id,
            respondent_group_id=group_id,
            questionnaire_version=value.get("questionnaire_version", QUESTIONNAIRE_VERSION),
            answers=answers,
            final_type=value.get("final_type", value.get("reference_label")),
            source_sha256=source_hash.lower(),
            quality_status=value.get("quality_status", "core_24q"),
            source_file=value.get("source_file"),
            is_retest=value.get("is_retest", False),
            label_source=value.get("label_source", "consensus_reference"),
        )

    @property
    def question_count(self) -> int:
        return len(self.answers)

    @property
    def complete_24q(self) -> bool:
        return {answer.question_id for answer in self.answers} == set(QUESTION_IDS)

    def to_agent_case(self) -> AgentCase:
        """Drop every source/label field before crossing into the Agent boundary."""

        return AgentCase(
            respondent_id=self.respondent_id,
            questionnaire_version=self.questionnaire_version,
            answers=self.answers,
        )

    def to_visible_dict(self) -> dict[str, Any]:
        return self.to_agent_case().to_public_dict(include_text=True)

    def to_label_dict(self) -> dict[str, Any]:
        """Serialize evaluator-only metadata; never pass this to an adapter."""

        return {
            "respondent_id": self.respondent_id,
            "respondent_group_id": self.respondent_group_id,
            "final_type": self.final_type,
            "source_sha256": self.source_sha256,
            "questionnaire_version": self.questionnaire_version,
            "quality_status": self.quality_status,
        }


@dataclass(frozen=True, slots=True)
class GroupedRecord:
    """A respondent-level group, including cross-version source records."""

    respondent_id: str
    respondent_group_id: str
    final_type: str
    core_record: DatasetRecord
    source_hashes: tuple[str, ...]
    records: tuple[DatasetRecord, ...]

    @property
    def source_sha256(self) -> str:
        if len(self.source_hashes) == 1:
            return self.source_hashes[0]
        payload = "\n".join(sorted(self.source_hashes)).encode("ascii")
        return hashlib.sha256(payload).hexdigest()

    @property
    def question_count(self) -> int:
        return self.core_record.question_count

    @property
    def complete_24q(self) -> bool:
        return self.core_record.complete_24q

    def to_agent_case(self) -> AgentCase:
        return self.core_record.to_agent_case()


@dataclass(frozen=True, slots=True)
class DatasetIssue:
    code: str
    respondent_group_id: str | None
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "respondent_group_id": self.respondent_group_id,
            "detail": self.detail,
        }


def group_records(records: Iterable[DatasetRecord]) -> tuple[GroupedRecord, ...]:
    """Merge all files belonging to a respondent without mixing answers.

    A core 24Q record is selected as the primary input.  Retests and
    auxiliary records stay attached to the group for split integrity but are
    not silently merged into the primary answers.  Conflicting duplicate
    core records are rejected instead of choosing one by accident.
    """

    grouped: dict[str, list[DatasetRecord]] = {}
    respondent_groups: dict[str, str] = {}
    source_groups: dict[str, str] = {}
    for record in records:
        previous_group = respondent_groups.setdefault(record.respondent_id, record.respondent_group_id)
        if previous_group != record.respondent_group_id:
            raise DataValidationError("one respondent_id appears in multiple respondent groups")
        previous_source_group = source_groups.setdefault(record.source_sha256, record.respondent_group_id)
        if previous_source_group != record.respondent_group_id:
            raise DataValidationError("one source file hash appears in multiple respondent groups")
        grouped.setdefault(record.respondent_group_id, []).append(record)

    result: list[GroupedRecord] = []
    for group_id, group_records_list in sorted(grouped.items()):
        respondent_ids = {record.respondent_id for record in group_records_list}
        labels = {record.final_type for record in group_records_list}
        if len(respondent_ids) != 1:
            raise DataValidationError(f"respondent group has conflicting anonymous IDs: {group_id}")
        if len(labels) != 1:
            raise DataValidationError(f"respondent group has conflicting reference labels: {group_id}")
        core_records = [
            record
            for record in group_records_list
            if record.quality_status == "core_24q" and not record.is_retest
        ]
        if not core_records:
            # A retest may be the only 24Q-shaped record.  It remains usable
            # for pressure analysis, but does not get promoted to core.
            core_records = [record for record in group_records_list if record.quality_status == "core_24q"]
        if not core_records:
            continue

        primary = sorted(core_records, key=lambda record: (-record.question_count, record.source_sha256))[0]
        primary_by_question = {answer.question_id: answer for answer in primary.answers}
        for duplicate in core_records:
            duplicate_by_question = {answer.question_id: answer for answer in duplicate.answers}
            overlap = set(primary_by_question) & set(duplicate_by_question)
            if any(
                primary_by_question[qid].text != duplicate_by_question[qid].text
                for qid in overlap
            ):
                raise DataValidationError(f"conflicting duplicate core answers in group: {group_id}")
        result.append(
            GroupedRecord(
                respondent_id=next(iter(respondent_ids)),
                respondent_group_id=group_id,
                final_type=next(iter(labels)),
                core_record=primary,
                source_hashes=tuple(sorted(record.source_sha256 for record in group_records_list)),
                records=tuple(group_records_list),
            )
        )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class FreezeManifestEntry:
    respondent_id: str
    respondent_group_id: str
    partition: str
    source_sha256: str

    def to_dict(self) -> dict[str, str]:
        # Deliberately no type label, source path, or answer content.
        return {
            "respondent_id": self.respondent_id,
            "respondent_group_id": self.respondent_group_id,
            "partition": self.partition,
            "source_sha256": self.source_sha256,
        }


@dataclass(frozen=True, slots=True)
class FreezeManifest:
    dataset_version: str
    entries: tuple[FreezeManifestEntry, ...]
    manifest_sha256: str

    @classmethod
    def create(cls, entries: Iterable[FreezeManifestEntry], *, dataset_version: str = "pilot-v0") -> "FreezeManifest":
        sorted_entries = tuple(sorted(entries, key=lambda entry: (entry.partition, entry.respondent_group_id)))
        payload = json.dumps(
            {
                "dataset_version": dataset_version,
                "entries": [entry.to_dict() for entry in sorted_entries],
            },
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        digest = hashlib.sha256(payload).hexdigest()
        return cls(dataset_version=dataset_version, entries=sorted_entries, manifest_sha256=digest)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dataset_version": self.dataset_version,
            "manifest_sha256": self.manifest_sha256,
            "entries": [entry.to_dict() for entry in self.entries],
        }


@dataclass(frozen=True, slots=True)
class DatasetSplit:
    development: tuple[GroupedRecord, ...]
    frozen: tuple[GroupedRecord, ...]
    manifest: FreezeManifest


@dataclass(frozen=True, slots=True)
class CoreDataset:
    records: tuple[GroupedRecord, ...]
    issues: tuple[DatasetIssue, ...] = ()
    dataset_version: str = "pilot-v0"
    min_answers: int = 22

    @classmethod
    def from_records(
        cls,
        records: Iterable[DatasetRecord],
        *,
        min_answers: int = 22,
        dataset_version: str = "pilot-v0",
    ) -> "CoreDataset":
        if min_answers < 1 or min_answers > 24:
            raise ValueError("min_answers must be between 1 and 24")
        grouped = group_records(records)
        accepted: list[GroupedRecord] = []
        issues: list[DatasetIssue] = []
        for group in grouped:
            if group.core_record.questionnaire_version != QUESTIONNAIRE_VERSION:
                issues.append(
                    DatasetIssue(
                        code="wrong_questionnaire_version",
                        respondent_group_id=group.respondent_group_id,
                        detail="primary record is not the frozen core_24q version",
                    )
                )
                continue
            if group.core_record.is_retest:
                issues.append(
                    DatasetIssue(
                        code="retest_not_core",
                        respondent_group_id=group.respondent_group_id,
                        detail="retest records remain in the group but are not core evaluation cases",
                    )
                )
                continue
            if not group.complete_24q:
                issues.append(
                    DatasetIssue(
                        code="incomplete_core_24q",
                        respondent_group_id=group.respondent_group_id,
                        detail=f"{group.question_count} answers; adaptive v0 requires all 24",
                    )
                )
                continue
            accepted.append(group)
        return cls(
            records=tuple(accepted),
            issues=tuple(issues),
            dataset_version=dataset_version,
            min_answers=min_answers,
        )

    @property
    def type_counts(self) -> dict[str, int]:
        counts = {candidate_type: 0 for candidate_type in SOCIONICS_TYPES}
        for record in self.records:
            counts[record.final_type] += 1
        return counts

    def freeze(self) -> DatasetSplit:
        """Freeze one respondent per type, or two when a type has >= 7."""

        by_type: dict[str, list[GroupedRecord]] = {}
        for record in self.records:
            by_type.setdefault(record.final_type, []).append(record)
        frozen_ids: set[str] = set()
        entries: list[FreezeManifestEntry] = []
        for candidate_type, records in sorted(by_type.items()):
            target = 2 if len(records) >= 7 else 1
            # Stable hash order avoids dependence on filesystem traversal and
            # does not select based on model outcomes.
            ordered = sorted(
                records,
                key=lambda record: hashlib.sha256(
                    f"{record.respondent_group_id}\0{record.source_sha256}".encode("utf-8")
                ).hexdigest(),
            )
            for record in ordered[:target]:
                frozen_ids.add(record.respondent_group_id)
        for record in self.records:
            partition = "frozen" if record.respondent_group_id in frozen_ids else "development"
            entries.append(
                FreezeManifestEntry(
                    respondent_id=record.respondent_id,
                    respondent_group_id=record.respondent_group_id,
                    partition=partition,
                    source_sha256=record.source_sha256,
                )
            )
        manifest = FreezeManifest.create(entries, dataset_version=self.dataset_version)
        frozen = tuple(record for record in self.records if record.respondent_group_id in frozen_ids)
        development = tuple(record for record in self.records if record.respondent_group_id not in frozen_ids)
        return DatasetSplit(development=development, frozen=frozen, manifest=manifest)

    def export_visible(self, path: str | Path, *, partition: str | None = None) -> int:
        split = self.freeze()
        if partition == "frozen":
            records = split.frozen
        elif partition == "development":
            records = split.development
        elif partition is None:
            records = self.records
        else:
            raise ValueError("partition must be frozen, development, or None")
        return write_jsonl(path, (record.to_agent_case().to_public_dict() for record in records))

    def export_labels(self, path: str | Path, *, partition: str | None = None) -> int:
        split = self.freeze()
        if partition == "frozen":
            records = split.frozen
        elif partition == "development":
            records = split.development
        elif partition is None:
            records = self.records
        else:
            raise ValueError("partition must be frozen, development, or None")
        return write_jsonl(
            path,
            (
                {
                    "respondent_id": record.respondent_id,
                    "respondent_group_id": record.respondent_group_id,
                    "final_type": record.final_type,
                    "source_sha256": record.source_sha256,
                    "questionnaire_version": record.core_record.questionnaire_version,
                    "quality_status": record.core_record.quality_status,
                }
                for record in records
            ),
        )


def load_dataset_records(path: str | Path) -> tuple[DatasetRecord, ...]:
    records: list[DatasetRecord] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
                records.append(DatasetRecord.from_dict(value))
            except (json.JSONDecodeError, SchemaError, DataValidationError) as exc:
                raise DataValidationError(f"invalid normalized record at line {line_number}: {type(exc).__name__}") from exc
    return tuple(records)


def load_visible_cases(path: str | Path) -> tuple[AgentCase, ...]:
    """Load the Agent-visible side and reject hidden evaluator metadata."""

    cases: list[AgentCase] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                value = json.loads(line)
                cases.append(AgentCase.from_dict(value))
            except (json.JSONDecodeError, SchemaError, DataValidationError, LeakageError) as exc:
                raise LeakageError(f"invalid Agent-visible record at line {line_number}: {type(exc).__name__}") from exc
    return tuple(cases)


def write_jsonl(path: str | Path, values: Iterable[Mapping[str, Any]]) -> int:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with destination.open("w", encoding="utf-8") as handle:
        for value in values:
            handle.write(json.dumps(dict(value), ensure_ascii=False, sort_keys=True) + "\n")
            count += 1
    return count


def write_manifest(path: str | Path, manifest: FreezeManifest) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(
        json.dumps(manifest.to_dict(), ensure_ascii=True, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )


__all__ = [
    "CoreDataset",
    "DatasetIssue",
    "DatasetRecord",
    "DatasetSplit",
    "FreezeManifest",
    "FreezeManifestEntry",
    "GroupedRecord",
    "anonymous_id",
    "group_records",
    "load_dataset_records",
    "load_visible_cases",
    "source_sha256",
    "write_jsonl",
    "write_manifest",
]
