"""Reader for the 24Q calibration corpus and its frozen/excluded partitions.

See ``.trellis/tasks/09-20-bayes-24q-calibration/{prd,design}.md`` R8. This
module never prints or logs respondent free-text: it only shapes the corpus
into records and partitions for the extraction and calibration scripts.

``data/normalized/normalized.internal.jsonl`` holds every normalized 24Q
respondent record (98 records, 95 respondents). Two sidecar manifests carve
out the frozen evaluation set and a smoke-excluded record; this module joins
them so calibration tooling never has to duplicate that logic:

- ``freeze-manifest.core_24q.iee-smoke-excluded.json``: its ``"frozen"``-
  partition entries name the 20 stratified records held out for a one-time
  final evaluation (PRD R8). Its ``"development"``-partition entries are
  only a historical stratification subset, not the full development set --
  a record absent from *both* manifests still counts as development unless
  it is frozen or excluded.
- ``development-exclusions.json``: its ``"development_excluded"`` entry
  names the one record skipped entirely (never development, frozen, or
  used for fitting).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from ..errors import SchemaError

__all__ = [
    "DEFAULT_EXCLUSIONS_PATH",
    "DEFAULT_FREEZE_MANIFEST_PATH",
    "DEFAULT_NORMALIZED_PATH",
    "NormalizedAnswer",
    "NormalizedRecord",
    "load_exclusions",
    "load_freeze_manifest",
    "load_partitions",
    "load_records",
    "partition",
    "unique_by_respondent",
]

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_NORMALIZED_PATH = _REPO_ROOT / "data" / "normalized" / "normalized.internal.jsonl"
DEFAULT_FREEZE_MANIFEST_PATH = (
    _REPO_ROOT / "data" / "normalized" / "freeze-manifest.core_24q.iee-smoke-excluded.json"
)
DEFAULT_EXCLUSIONS_PATH = _REPO_ROOT / "data" / "normalized" / "development-exclusions.json"


@dataclass(frozen=True, slots=True)
class NormalizedAnswer:
    question_id: str
    text: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "NormalizedAnswer":
        if not isinstance(value, Mapping):
            raise SchemaError("normalized answer must be an object")
        question_id = value.get("question_id")
        text = value.get("text")
        if not isinstance(question_id, str) or not question_id:
            raise SchemaError("normalized answer requires a non-empty question_id")
        if not isinstance(text, str):
            raise SchemaError("normalized answer requires a string text")
        return cls(question_id=question_id, text=text)


@dataclass(frozen=True, slots=True)
class NormalizedRecord:
    """One respondent's normalized 24Q record (PRD R8 field set)."""

    respondent_id: str
    reference_label: str | None
    quality_status: str
    is_retest: bool
    answers: tuple[NormalizedAnswer, ...]

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "NormalizedRecord":
        if not isinstance(value, Mapping):
            raise SchemaError("normalized record must be an object")
        respondent_id = value.get("respondent_id")
        if not isinstance(respondent_id, str) or not respondent_id:
            raise SchemaError("normalized record requires a non-empty respondent_id")
        answers_raw = value.get("answers")
        if isinstance(answers_raw, (str, bytes)) or not isinstance(answers_raw, Sequence):
            raise SchemaError("normalized record requires an answers list")
        reference_label = value.get("reference_label")
        if reference_label is not None and not isinstance(reference_label, str):
            raise SchemaError("normalized record reference_label must be a string or null")
        return cls(
            respondent_id=respondent_id,
            reference_label=reference_label,
            quality_status=str(value.get("quality_status", "")),
            is_retest=bool(value.get("is_retest", False)),
            answers=tuple(NormalizedAnswer.from_dict(item) for item in answers_raw),
        )


def load_records(path: str | Path = DEFAULT_NORMALIZED_PATH) -> tuple[NormalizedRecord, ...]:
    """Load every record from the corpus JSONL file, in file order."""

    records: list[NormalizedRecord] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            records.append(NormalizedRecord.from_dict(json.loads(line)))
    return tuple(records)


def _load_json_object(path: str | Path) -> Mapping[str, Any]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise SchemaError(f"{path}: expected a JSON object")
    return raw


def load_freeze_manifest(path: str | Path = DEFAULT_FREEZE_MANIFEST_PATH) -> Mapping[str, Any]:
    return _load_json_object(path)


def load_exclusions(path: str | Path = DEFAULT_EXCLUSIONS_PATH) -> Mapping[str, Any]:
    return _load_json_object(path)


def _ids_for_partition(manifest: Mapping[str, Any], partition_name: str) -> frozenset[str]:
    entries = manifest.get("entries") or ()
    return frozenset(
        entry["respondent_id"]
        for entry in entries
        if isinstance(entry, Mapping) and entry.get("partition") == partition_name and entry.get("respondent_id")
    )


def partition(
    records: Sequence[NormalizedRecord],
    freeze_manifest: Mapping[str, Any],
    exclusions: Mapping[str, Any],
) -> dict[str, tuple[NormalizedRecord, ...]]:
    """Split ``records`` into ``development``/``frozen``/``excluded`` partitions (PRD R8).

    ``frozen`` is the freeze manifest's ``partition == "frozen"`` respondent ids (the
    stratified 20 held-out records, evaluated once). ``excluded`` is the exclusions
    file's ``partition == "development_excluded"`` respondent id(s), skipped entirely.
    ``development`` is every other record.
    """

    frozen_ids = _ids_for_partition(freeze_manifest, "frozen")
    excluded_ids = _ids_for_partition(exclusions, "development_excluded")
    development = tuple(
        record for record in records
        if record.respondent_id not in frozen_ids and record.respondent_id not in excluded_ids
    )
    frozen = tuple(record for record in records if record.respondent_id in frozen_ids)
    excluded = tuple(record for record in records if record.respondent_id in excluded_ids)
    return {"development": development, "frozen": frozen, "excluded": excluded}


def unique_by_respondent(records: Sequence[NormalizedRecord]) -> tuple[NormalizedRecord, ...]:
    """Keep only the first record per ``respondent_id`` (retests collapse for fitting)."""

    seen: set[str] = set()
    kept: list[NormalizedRecord] = []
    for record in records:
        if record.respondent_id in seen:
            continue
        seen.add(record.respondent_id)
        kept.append(record)
    return tuple(kept)


def load_partitions(
    *,
    normalized_path: str | Path = DEFAULT_NORMALIZED_PATH,
    freeze_manifest_path: str | Path = DEFAULT_FREEZE_MANIFEST_PATH,
    exclusions_path: str | Path = DEFAULT_EXCLUSIONS_PATH,
) -> dict[str, tuple[NormalizedRecord, ...]]:
    """Convenience: load the corpus and its partitions from the default project paths."""

    records = load_records(normalized_path)
    freeze_manifest = load_freeze_manifest(freeze_manifest_path)
    exclusions = load_exclusions(exclusions_path)
    return partition(records, freeze_manifest, exclusions)
