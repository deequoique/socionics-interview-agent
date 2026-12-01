#!/usr/bin/env python3
"""Normalize the locally supplied questionnaire corpus into controlled JSONL.

The source directory is an input-only boundary.  This script reads DOCX/TXT
files, identifies the frozen 24Q prompts, and writes derived records under
``data/normalized``.  It intentionally does not OCR images, convert legacy
DOC, or call an LLM.  Anything whose question/answer boundaries cannot be
supported by the available text structure is retained only in the parsing
issues report.

The generated ``normalized.internal.jsonl`` contains sensitive answers and
must remain a controlled local artifact.  Agent-visible exports are produced
through the package data model and contain no labels, source paths, or hidden
metadata.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile
import uuid
from typing import Mapping, Sequence

from socionics_agent.constants import QUESTION_IDS, QUESTIONNAIRE_VERSION, SOCIONICS_TYPES
from socionics_agent.data import CoreDataset, DatasetRecord, anonymous_id, source_sha256, write_jsonl, write_manifest
from socionics_agent.questionnaire_parse import (
    Paragraph,
    QuestionHit,
    _cut_after_normalized,
    _extract_answers,
    _find_hits,
    _near_start,
    _question_variants,
    _select_hits,
    read_docx_paragraphs,
    read_txt_paragraphs,
)
from socionics_agent.schemas import QuestionBank, derive_answer_id


PROJECT_ROOT = Path(__file__).resolve().parents[1]
RESPONDENT_ALIAS_CONFIG = PROJECT_ROOT / "data" / "local" / "respondent-aliases.json"

DATASET_VERSION = "pilot-v0-normalized-v1"
NORMALIZER_VERSION = "questionnaire-normalizer.v1"
GROUPING_POLICY_VERSION = "respondent-grouping.v1"
FREEZE_POLICY_VERSION = "available-type-stratified.v1"


def _canonical_digest(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _source_inventory_digest(source_root: Path) -> str:
    entries = []
    for path in sorted(path for path in source_root.rglob("*") if path.is_file() and not path.name.startswith(".")):
        entries.append(
            {
                "relative_path": path.relative_to(source_root).as_posix(),
                "sha256": source_sha256(path),
            }
        )
    return _canonical_digest(entries)


def _config_digest(path: Path) -> str:
    if not path.exists():
        return hashlib.sha256(b"missing").hexdigest()
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True, slots=True)
class ParsedSource:
    source_file: str
    source_hash: str
    source_body_hash: str
    source_format: str
    label: str
    paragraphs: tuple[Paragraph, ...]
    answers: Mapping[str, str]
    hits: tuple[QuestionHit, ...]
    flags: tuple[str, ...]
    issue_codes: tuple[str, ...]
    questionnaire_version: str
    quality_status: str
    is_retest: bool
    group_key: str


def _looks_like_retest_or_variant(name: str) -> tuple[bool, set[str]]:
    compact = name.lower().replace(" ", "")
    flags: set[str] = set()
    retest = "复检" in name or "40q" in compact or "40题" in name
    if retest:
        flags.add("retest_or_40q_filename")
    if "批注" in name:
        flags.add("annotation_filename")
    if "自述" in name:
        flags.add("auxiliary_self_report")
    if "仅回答" in name:
        flags.add("answer_only_filename")
    return retest, flags


def _label_for(path: Path, root: Path) -> str:
    try:
        relative_parent = path.relative_to(root).parts[0]
    except (ValueError, IndexError):
        relative_parent = ""
    if relative_parent.startswith("已判 "):
        relative_parent = relative_parent[3:]
    return relative_parent if relative_parent in SOCIONICS_TYPES else "unknown"


def _body_hash(paragraphs: Sequence[Paragraph]) -> str:
    payload = "\n".join(paragraph.normalized for paragraph in paragraphs)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@lru_cache(maxsize=1)
def _respondent_aliases() -> tuple[tuple[str, str], ...]:
    """Load sensitive filename aliases from a local, gitignored config."""

    if not RESPONDENT_ALIAS_CONFIG.exists():
        return ()
    value = json.loads(RESPONDENT_ALIAS_CONFIG.read_text(encoding="utf-8"))
    raw_aliases = value.get("aliases", ()) if isinstance(value, Mapping) else ()
    result: list[tuple[str, str]] = []
    for index, item in enumerate(raw_aliases):
        if not isinstance(item, Mapping):
            raise ValueError(f"respondent alias {index} must be an object")
        marker = item.get("marker")
        group = item.get("group")
        if not isinstance(marker, str) or not marker.strip():
            raise ValueError(f"respondent alias {index} requires marker")
        if not isinstance(group, str) or not group.strip():
            raise ValueError(f"respondent alias {index} requires group")
        result.append((marker, f"alias:{group}"))
    return tuple(result)


def _group_key(path: Path, source_hash: str) -> str:
    """Conservative respondent grouping key.

    Explicitly recognizable version suffixes are removed only for grouping;
    ambiguous names stay source-specific.  Exact normalized body duplicates
    are grouped later across files.
    """

    stem = path.stem
    # Keep sensitive filename/nickname mappings in a controlled local config.
    # Only clear same-person/version relationships should be listed there.
    for marker, key in _respondent_aliases():
        if marker in stem:
            return key
    return f"source:{source_hash}"


def _parse_source(path: Path, root: Path, bank: QuestionBank) -> ParsedSource:
    source_format = path.suffix.lower().lstrip(".")
    if source_format == "docx":
        paragraphs = read_docx_paragraphs(path)
    elif source_format == "txt":
        paragraphs = read_txt_paragraphs(path)
    else:
        raise ValueError(f"unsupported direct parser format: {source_format}")
    variants = _question_variants(bank)
    hits = _find_hits(paragraphs, variants)
    selected = _select_hits(paragraphs, hits)
    answers, boundary_flags = _extract_answers(paragraphs, selected)
    flags: set[str] = set(boundary_flags)
    issue_codes: set[str] = set()
    label = _label_for(path, root)
    source_file = path.relative_to(root).as_posix()
    source_hash = source_sha256(path)
    body_hash = _body_hash(paragraphs)
    retest, filename_flags = _looks_like_retest_or_variant(path.name)
    flags.update(filename_flags)

    selected_ids = [hit.question_id for hit in selected]
    if len(hits) != len(selected):
        flags.add("unselected_question_markers")
    if len(selected_ids) != len(set(selected_ids)):
        flags.add("duplicate_question_ids")
    if set(selected_ids) != set(QUESTION_IDS):
        issue_codes.add("not_all_24_question_markers")
    if selected_ids != list(QUESTION_IDS) and set(selected_ids) == set(QUESTION_IDS):
        flags.add("question_order_or_numbering_variant")
    if any(not hit.exact for hit in selected):
        flags.add("question_text_variant")
    if any(not answers.get(question_id) for question_id in selected_ids):
        issue_codes.add("missing_or_empty_answer")
    if not paragraphs:
        issue_codes.add("empty_text")
    if label == "unknown":
        issue_codes.add("unknown_type_directory")

    filename_lower = path.name.lower()
    if "40q" in filename_lower or "40题" in path.name:
        questionnaire_version = "legacy_40q"
    elif set(selected_ids) == set(QUESTION_IDS) and selected_ids == list(QUESTION_IDS) and "question_text_variant" not in flags:
        questionnaire_version = QUESTIONNAIRE_VERSION
    else:
        questionnaire_version = "legacy_or_variant"

    safe_core = (
        set(selected_ids) == set(QUESTION_IDS)
        and selected_ids == list(QUESTION_IDS)
        and len(answers) == 24
        and all(answers.get(question_id) for question_id in QUESTION_IDS)
        and questionnaire_version == QUESTIONNAIRE_VERSION
        and not retest
        and not {"annotation_filename", "auxiliary_self_report", "answer_only_filename"} & flags
        and not {"unselected_question_markers", "question_order_or_numbering_variant", "question_text_variant"} & flags
    )
    if safe_core:
        quality_status = "core_24q"
    elif retest or questionnaire_version == "legacy_40q":
        quality_status = "retest_cross_version"
    else:
        quality_status = "stress_sparse_or_irregular"
    if not safe_core:
        issue_codes.add("outside_core_24q")

    return ParsedSource(
        source_file=source_file,
        source_hash=source_hash,
        source_body_hash=body_hash,
        source_format=source_format,
        label=label,
        paragraphs=tuple(paragraphs),
        answers=answers,
        hits=tuple(selected),
        flags=tuple(sorted(flags)),
        issue_codes=tuple(sorted(issue_codes)),
        questionnaire_version=questionnaire_version,
        quality_status=quality_status,
        is_retest=retest,
        group_key=_group_key(path, source_hash),
    )


def _records(parsed: Sequence[ParsedSource]) -> tuple[dict, ...]:
    # Exact body duplicates are one respondent group even when their filenames
    # differ.  Do not merge near-duplicates or same-looking nicknames.
    body_counts = Counter(item.source_body_hash for item in parsed)
    body_keys = {
        item.source_body_hash: f"body:{item.source_body_hash}"
        for item in parsed
        if body_counts[item.source_body_hash] > 1
    }
    alias_groups: dict[str, list[ParsedSource]] = defaultdict(list)
    for item in parsed:
        if item.group_key.startswith("alias:"):
            alias_groups[item.group_key].append(item)
    # A repeated nickname is not, by itself, sufficient evidence to merge two
    # independently answered core questionnaires.  Merge a known alias group
    # only when a retest/annotation/auxiliary/non-core variant anchors the
    # relationship; otherwise keep each core source in its own conservative
    # group.  Exact body duplicates are handled independently above.
    safe_alias_key: dict[str, str] = {}
    for alias, items in alias_groups.items():
        if len(items) < 2:
            continue
        has_variant_anchor = any(
            item.quality_status != "core_24q"
            or item.is_retest
            or {"annotation_filename", "auxiliary_self_report", "answer_only_filename"} & set(item.flags)
            for item in items
        )
        if has_variant_anchor:
            safe_alias_key[alias] = alias
    result: list[dict] = []
    for item in parsed:
        group_key = body_keys.get(item.source_body_hash)
        if group_key is None:
            if item.group_key in safe_alias_key:
                group_key = safe_alias_key[item.group_key]
            else:
                group_key = f"source:{item.source_hash}"
        respondent_id = anonymous_id(group_key, salt="socionics-pilot-v1", prefix="r")
        group_id = anonymous_id(group_key, salt="socionics-pilot-v1", prefix="g")
        answer_values = []
        for question_id in QUESTION_IDS:
            answer_text = item.answers.get(question_id)
            if not answer_text:
                continue
            answer_values.append(
                {
                    "answer_id": derive_answer_id(respondent_id, question_id),
                    "question_id": question_id,
                    "text": answer_text,
                }
            )
        result.append(
            {
                "respondent_id": respondent_id,
                "respondent_group_id": group_id,
                "group_id": group_id,
                "questionnaire_version": item.questionnaire_version,
                "quality_status": item.quality_status,
                "answers": answer_values,
                "final_type": item.label,
                "reference_label": item.label,
                "label_source": "consensus_reference",
                "source_sha256": item.source_hash,
                "source_body_sha256": item.source_body_hash,
                "source_file": item.source_file,
                "source_format": item.source_format,
                "is_retest": item.is_retest,
                "parse_method": "docx_xml_or_txt_lines",
                "parse_flags": list(item.flags),
                "parse_issue_codes": list(item.issue_codes),
                "question_marker_count": len(item.hits),
            }
        )
    return tuple(result)


def _issue_rows(parsed: Sequence[ParsedSource], records: Sequence[Mapping[str, object]]) -> tuple[dict, ...]:
    records_by_source = {str(record.get("source_sha256")): record for record in records}
    rows: list[dict] = []
    for item in parsed:
        record = records_by_source.get(item.source_hash, {})
        if not item.issue_codes and item.quality_status == "core_24q":
            continue
        rows.append(
            {
                "source_sha256": item.source_hash,
                "source_body_sha256": item.source_body_hash,
                "respondent_id": record.get("respondent_id"),
                "respondent_group_id": record.get("respondent_group_id"),
                "quality_status": item.quality_status,
                "questionnaire_version": item.questionnaire_version,
                "issue_codes": list(item.issue_codes),
                "parse_flags": list(item.flags),
                "question_marker_count": len(item.hits),
                "answer_count": len(item.answers),
            }
        )
    return tuple(rows)


def _write_audit(
    path: Path,
    parsed: Sequence[ParsedSource],
    records: Sequence[Mapping[str, object]],
    issues: Sequence[Mapping[str, object]],
    *,
    source_format_inventory: Mapping[str, int] | None = None,
    smoke_group_id: str | None = None,
) -> None:
    type_counts = Counter(item.label for item in parsed)
    status_counts = Counter(item.quality_status for item in parsed)
    format_counts = Counter(item.source_format for item in parsed)
    group_ids = {record.get("respondent_group_id") for record in records}
    issue_groups = {row.get("respondent_group_id") for row in issues if row.get("respondent_group_id")}
    core_groups = {
        record.get("respondent_group_id")
        for record in records
        if record.get("quality_status") == "core_24q"
    }
    issue_counts = Counter(code for row in issues for code in row.get("issue_codes", []))
    body_counts = Counter(str(record.get("source_body_sha256")) for record in records)
    payload = {
        "dataset_version": DATASET_VERSION,
        "normalizer_version": NORMALIZER_VERSION,
        "grouping_policy_version": GROUPING_POLICY_VERSION,
        "freeze_policy_version": FREEZE_POLICY_VERSION,
        "source_scope": "controlled_local_corpus",
        "source_files_seen": sum((source_format_inventory or {}).values()),
        "directly_parsed_records": len(parsed),
        "normalized_records": len(records),
        "normalized_records_without_mapped_answers": sum(
            1 for item in parsed if not any(item.answers.get(question_id) for question_id in QUESTION_IDS)
        ),
        "core_records_admitted": status_counts.get("core_24q", 0),
        "non_core_records_for_review": len(parsed) - status_counts.get("core_24q", 0),
        "non_direct_files_not_processed": sum((source_format_inventory or {}).values()) - len(parsed),
        "independent_respondent_groups": len(group_ids),
        "directly_parsed_respondent_groups_including_issue_only": len(group_ids | issue_groups),
        "core_24q_records": status_counts.get("core_24q", 0),
        "core_24q_respondent_groups": len(core_groups),
        "quality_status_counts": dict(sorted(status_counts.items())),
        "format_counts": dict(sorted(format_counts.items())),
        "source_format_inventory": dict(sorted((source_format_inventory or {}).items())),
        "type_record_counts": dict(sorted(type_counts.items())),
        "issue_code_counts": dict(sorted(issue_counts.items())),
        "duplicate_body_hashes_in_normalized": sum(1 for count in body_counts.values() if count > 1),
        "smoke_excluded_group_id": smoke_group_id,
        "privacy_note": "This audit contains no answer text, source paths, nicknames, or type labels tied to a visible case.",
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Normalized questionnaire audit",
        "",
        "This is an internal structural audit. It contains no participant answer text.",
        "",
        f"- Directly parsed source records: **{len(parsed)}**",
        f"- Normalized records with at least one mapped answer: **{len(records)}**",
        f"- Core records admitted: **{status_counts.get('core_24q', 0)}**",
        f"- Non-core records retained for review/pressure testing: **{len(parsed) - status_counts.get('core_24q', 0)}**",
        f"- Directly readable sources without a mapped answer (issues only): **{sum(1 for item in parsed if not any(item.answers.get(question_id) for question_id in QUESTION_IDS))}**",
        f"- Non-direct formats not processed in this pass: **{sum((source_format_inventory or {}).values()) - len(parsed)}**",
        f"- Independent respondent groups with mapped answers: **{len(group_ids)}**",
        f"- Independent respondent groups including issue-only sources: **{len(group_ids | issue_groups)}**",
        f"- Core 24Q records: **{status_counts.get('core_24q', 0)}**",
        f"- Core 24Q respondent groups: **{len(core_groups)}**",
        "",
        "## Quality status",
        "",
    ]
    for key, value in sorted(status_counts.items()):
        lines.append(f"- `{key}`: {value}")
    lines += ["", "## Direct-parser format", ""]
    for key, value in sorted(format_counts.items()):
        lines.append(f"- `{key}`: {value}")
    lines += ["", "## All source formats", ""]
    for key, value in sorted((source_format_inventory or {}).items()):
        lines.append(f"- `{key}`: {value}")
    lines += ["", "## Records by evaluator label directory", ""]
    for key, value in sorted(type_counts.items()):
        lines.append(f"- `{key}`: {value}")
    lines += ["", "## Parsing issue codes", ""]
    for key, value in sorted(issue_counts.items()):
        lines.append(f"- `{key}`: {value}")
    lines += [
        "",
        "## Boundary policy",
        "",
        "Only records with all q01–q24 markers in canonical order, non-empty mapped answers, the frozen question-bank version, and no retest/annotation/auxiliary flags enter `core_24q`. Other directly readable records remain in the normalized internal JSONL with a non-core quality status or appear in the issues report. Images, PDF, legacy DOC, OCR, and LLM extraction are outside this run.",
        "",
    ]
    path.with_suffix(".md").write_text("\n".join(lines), encoding="utf-8")


def _validate_public_outputs(
    output_dir: Path,
    *,
    frozen_manifest: Path,
    frozen_visible: Path,
    frozen_labels: Path,
) -> None:
    """Fail closed when visible, label, and manifest projections diverge."""

    visible_keys = {"respondent_id", "questionnaire_version", "answers"}
    answer_keys = {"answer_id", "question_id", "text"}
    label_keys = {
        "respondent_id",
        "respondent_group_id",
        "final_type",
        "source_sha256",
        "questionnaire_version",
        "quality_status",
    }

    def read_rows(path: Path) -> list[dict]:
        rows: list[dict] = []
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise RuntimeError(f"freeze output row is not an object: {path}:{line_number}")
            rows.append(value)
        return rows

    visible_rows = read_rows(frozen_visible)
    label_rows = read_rows(frozen_labels)
    manifest_value = json.loads(frozen_manifest.read_text(encoding="utf-8"))
    entries = manifest_value.get("entries") if isinstance(manifest_value, dict) else None
    if not isinstance(entries, list):
        raise RuntimeError("freeze manifest entries are missing")
    if any(set(row) != visible_keys for row in visible_rows):
        raise RuntimeError("Agent-visible freeze contains a forbidden or missing field")
    for row in visible_rows:
        if not isinstance(row.get("answers"), list) or any(set(answer) != answer_keys for answer in row["answers"]):
            raise RuntimeError("Agent-visible freeze answer fields are invalid")
    if any(set(row) != label_keys for row in label_rows):
        raise RuntimeError("evaluator label sidecar fields are invalid")
    manifest_keys = {"respondent_id", "respondent_group_id", "partition", "source_sha256"}
    if any(not isinstance(entry, dict) or set(entry) != manifest_keys for entry in entries):
        raise RuntimeError("freeze manifest contains a forbidden or missing field")

    visible_ids = [str(row.get("respondent_id")) for row in visible_rows]
    label_ids = [str(row.get("respondent_id")) for row in label_rows]
    frozen_ids = [
        str(entry.get("respondent_id"))
        for entry in entries
        if entry.get("partition") == "frozen"
    ]
    if len(set(visible_ids)) != len(visible_ids) or len(set(label_ids)) != len(label_ids):
        raise RuntimeError("freeze projections contain duplicate respondent IDs")
    if set(visible_ids) != set(label_ids) or set(visible_ids) != set(frozen_ids):
        raise RuntimeError("visible, label, and frozen manifest respondent IDs differ")

    all_visible = output_dir / "agent-visible.core_24q.all.jsonl"
    all_labels = output_dir / "evaluator-labels.core_24q.all.jsonl"
    all_visible_ids = {str(row.get("respondent_id")) for row in read_rows(all_visible)}
    all_label_ids = {str(row.get("respondent_id")) for row in read_rows(all_labels)}
    if all_visible_ids != all_label_ids or not set(visible_ids) <= all_visible_ids:
        raise RuntimeError("all-core visible and label projections are inconsistent")


def _find_smoke(records: Sequence[Mapping[str, object]], parsed: Sequence[ParsedSource]) -> tuple[Mapping[str, object], ParsedSource]:
    records_by_source = {str(record.get("source_sha256")): record for record in records}
    candidates = [
        (records_by_source.get(item.source_hash), item)
        for item in parsed
        if records_by_source.get(item.source_hash) is not None
        if item.label == "IEE"
        and item.quality_status == "core_24q"
        and len(item.answers) == 24
        and not {"annotation_filename", "retest_or_40q_filename", "auxiliary_self_report", "answer_only_filename"} & set(item.flags)
        and not item.issue_codes
    ]
    if not candidates:
        raise RuntimeError("no eligible IEE development smoke candidate")
    # Stable structural choice, independent of answer content or model output.
    return sorted(candidates, key=lambda pair: (str(pair[0]["source_body_sha256"]), str(pair[0]["source_sha256"])))[0]


def _run_to_directory(source_root: Path, output_dir: Path, bank_path: Path) -> dict[str, object]:
    bank_value = json.loads(bank_path.read_text(encoding="utf-8"))
    bank = QuestionBank.from_dict(bank_value)
    question_bank_digest = _canonical_digest(bank_value)
    source_inventory_digest = _source_inventory_digest(source_root)
    alias_config_digest = _config_digest(RESPONDENT_ALIAS_CONFIG)
    direct_paths = sorted([*source_root.rglob("*.docx"), *source_root.rglob("*.txt")])
    source_format_inventory = Counter(
        path.suffix.lower().lstrip(".") or "<no_extension>"
        for path in source_root.rglob("*")
        if path.is_file() and not path.name.startswith(".")
    )
    parsed: list[ParsedSource] = []
    failures: list[dict] = []
    for path in direct_paths:
        try:
            parsed.append(_parse_source(path, source_root, bank))
        except Exception as exc:  # retain issue metadata; continue corpus pass
            failures.append(
                {
                    "source_sha256": source_sha256(path),
                    "quality_status": "stress_sparse_or_irregular",
                    "issue_codes": ["parser_failure", type(exc).__name__],
                }
            )
    all_records = _records(parsed)
    # A source with no mapped answer is represented in parsing-issues.jsonl,
    # not the DatasetRecord JSONL, because the existing loader requires at
    # least one Answer.  This keeps the normalized interchange loadable while
    # retaining every directly readable source in the audit trail.
    records = tuple(record for record in all_records if record.get("answers"))
    normalized_path = output_dir / "normalized.internal.jsonl"
    write_jsonl(normalized_path, records)
    issue_rows = list(_issue_rows(parsed, all_records)) + failures
    write_jsonl(output_dir / "parsing-issues.jsonl", issue_rows)
    smoke_record, _ = _find_smoke(records, parsed)
    smoke_group_id = str(smoke_record["respondent_group_id"])
    smoke_visible = output_dir / "agent-visible.iee-development-smoke.jsonl"
    smoke_labels = output_dir / "evaluator-labels.iee-development-smoke.jsonl"
    write_jsonl(smoke_visible, [{key: smoke_record[key] for key in ("respondent_id", "questionnaire_version", "answers")}])
    write_jsonl(
        smoke_labels,
        [
            {
                "respondent_id": smoke_record["respondent_id"],
                "respondent_group_id": smoke_record["respondent_group_id"],
                "final_type": smoke_record["final_type"],
                "source_sha256": smoke_record["source_sha256"],
                "questionnaire_version": smoke_record["questionnaire_version"],
                "quality_status": smoke_record["quality_status"],
            }
        ],
    )
    # The exclusion manifest is intentionally separate from the ordinary
    # stratified freeze manifest. It permanently records that this group was
    # consumed by development smoke and is not eligible for frozen Pilot.
    exclusion = {
        "dataset_version": DATASET_VERSION,
        "purpose": "development_smoke_exclusion",
        "entries": [
            {
                "respondent_id": smoke_record["respondent_id"],
                "respondent_group_id": smoke_record["respondent_group_id"],
                "source_sha256": smoke_record["source_sha256"],
                "partition": "development_excluded",
            }
        ],
    }
    exclusion_payload = json.dumps(exclusion, ensure_ascii=True, sort_keys=True, indent=2).encode("utf-8")
    exclusion["manifest_sha256"] = hashlib.sha256(exclusion_payload).hexdigest()
    (output_dir / "development-exclusions.json").write_text(json.dumps(exclusion, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    # Internal DataRecord validation and core grouping use the controlled side.
    dataset_records = tuple(DatasetRecord.from_dict(record) for record in records)
    core = CoreDataset.from_records(dataset_records, dataset_version=DATASET_VERSION)
    # Keep a full core visible/label export for later development analysis;
    # smoke remains separately excluded and is not part of this export.
    core_records_without_smoke = [record for record in dataset_records if record.respondent_group_id != smoke_group_id]
    core_without_smoke = CoreDataset.from_records(
        core_records_without_smoke,
        dataset_version=DATASET_VERSION,
    )
    core.export_visible(output_dir / "agent-visible.core_24q.all.jsonl")
    core.export_labels(output_dir / "evaluator-labels.core_24q.all.jsonl")
    excluded_split = core_without_smoke.freeze()
    write_manifest(output_dir / "freeze-manifest.core_24q.iee-smoke-excluded.json", excluded_split.manifest)
    core_without_smoke.export_visible(
        output_dir / "agent-visible.core_24q.iee-smoke-excluded.frozen.jsonl",
        partition="frozen",
    )
    core_without_smoke.export_labels(
        output_dir / "evaluator-labels.core_24q.iee-smoke-excluded.frozen.jsonl",
        partition="frozen",
    )
    frozen_manifest_path = output_dir / "freeze-manifest.core_24q.iee-smoke-excluded.json"
    frozen_visible_path = output_dir / "agent-visible.core_24q.iee-smoke-excluded.frozen.jsonl"
    frozen_labels_path = output_dir / "evaluator-labels.core_24q.iee-smoke-excluded.frozen.jsonl"
    _validate_public_outputs(
        output_dir,
        frozen_manifest=frozen_manifest_path,
        frozen_visible=frozen_visible_path,
        frozen_labels=frozen_labels_path,
    )
    _write_audit(
        output_dir / "normalization-audit.json",
        parsed,
        records,
        issue_rows,
        source_format_inventory=source_format_inventory,
        smoke_group_id=smoke_group_id,
    )
    smoke_summary = {
        "respondent_id": smoke_record["respondent_id"],
        "respondent_group_id": smoke_record["respondent_group_id"],
        "source_sha256": smoke_record["source_sha256"],
        "answer_count": len(smoke_record["answers"]),
        "quality_status": smoke_record["quality_status"],
        "excluded_from_frozen_pilot": True,
    }
    (output_dir / "iee-smoke-selection.json").write_text(json.dumps(smoke_summary, ensure_ascii=True, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    metadata = {
        "dataset_version": DATASET_VERSION,
        "normalizer_version": NORMALIZER_VERSION,
        "grouping_policy_version": GROUPING_POLICY_VERSION,
        "freeze_policy_version": FREEZE_POLICY_VERSION,
        "question_bank_version": bank.version,
        "question_bank_digest": question_bank_digest,
        "source_inventory_digest": source_inventory_digest,
        "alias_config_digest": alias_config_digest,
        "manifest_sha256": excluded_split.manifest.manifest_sha256,
        "smoke_exclusion_manifest_sha256": exclusion["manifest_sha256"],
        "source_files_seen": sum(source_format_inventory.values()),
        "directly_parsed_records": len(parsed),
        "normalized_records": len(records),
        "core_records": len(core.records),
        "frozen_records": len(excluded_split.frozen),
        "development_records": len(excluded_split.development),
        "smoke_excluded_records": 1,
        "non_core_records": len(parsed) - len(core.records),
        "unsupported_source_files": sum(source_format_inventory.values()) - len(parsed),
        "available_type_count": len({record.final_type for record in core.records}),
        "frozen_type_coverage_count": len({record.final_type for record in excluded_split.frozen}),
        "source_format_inventory": dict(sorted(source_format_inventory.items())),
        "quality_status_counts": dict(sorted(Counter(item.quality_status for item in parsed).items())),
    }
    (output_dir / "freeze-metadata.core_24q.iee-smoke-excluded.json").write_text(
        json.dumps(metadata, ensure_ascii=True, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "direct_paths": len(direct_paths),
        "parsed": len(parsed),
        "parser_failures": len(failures),
        "normalized": len(records),
        "parsed_without_mapped_answers": len(all_records) - len(records),
        "issues": len(issue_rows),
        "core_records": len(core.records),
        "respondent_groups": len({record.respondent_group_id for record in dataset_records}),
        "smoke": smoke_summary,
        "status_counts": dict(Counter(item.quality_status for item in parsed)),
        "type_counts": dict(Counter(item.label for item in parsed)),
        "metadata": {
            "dataset_version": DATASET_VERSION,
            "manifest_sha256": excluded_split.manifest.manifest_sha256,
            "source_inventory_digest": source_inventory_digest,
            "question_bank_digest": question_bank_digest,
        },
    }


def run(source_root: Path, output_dir: Path, bank_path: Path) -> dict[str, object]:
    """Generate a complete artifact set and publish it with a directory swap.

    All files are written below a sibling staging directory.  Public-output
    validation and metadata generation happen before the destination is
    replaced, so an exception leaves an existing freeze untouched.
    """

    output_dir = Path(output_dir)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(tempfile.mkdtemp(prefix=f".{output_dir.name}.staging-", dir=str(output_dir.parent)))
    backup_dir: Path | None = None
    try:
        summary = _run_to_directory(source_root, staging_dir, bank_path)
        if output_dir.exists():
            backup_dir = output_dir.with_name(f".{output_dir.name}.backup-{os.getpid()}-{uuid.uuid4().hex}")
            os.replace(output_dir, backup_dir)
        os.replace(staging_dir, output_dir)
        if backup_dir is not None:
            shutil.rmtree(backup_dir)
        return summary
    except Exception:
        if staging_dir.exists() and staging_dir != output_dir:
            shutil.rmtree(staging_dir)
        if backup_dir is not None and backup_dir.exists() and not output_dir.exists():
            os.replace(backup_dir, output_dir)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path("doc/小组共识100问卷"))
    parser.add_argument("--output-dir", type=Path, default=Path("data/normalized"))
    parser.add_argument("--question-bank", type=Path, default=Path("data/question-banks/core_24q.v1.json"))
    args = parser.parse_args(argv)
    summary = run(args.source_root, args.output_dir, args.question_bank)
    # This summary deliberately excludes filenames and answer text.
    print(json.dumps(summary, ensure_ascii=True, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
