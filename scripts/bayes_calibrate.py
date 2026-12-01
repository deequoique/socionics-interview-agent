#!/usr/bin/env python3
"""Aggregate calibration exports into a proposed Bayesian confusion table.

Reads the per-interview calibration files ``_export_calibration`` writes to
``data/calibration/<run_id>.json`` on completion (PRD R6, design SS2), prints
a per-file summary, and -- for files that carry a trusted ``reference_type``
(``:label``/``--reference-type``) -- proposes a refitted
``attitude_given_block``/``dimension_given_level`` Dirichlet-count table by
adding observed counts to the frozen prior's pseudo-counts.

This script only ever *proposes*: it never writes ``data/rules/`` itself.
Freezing a fitted table (i.e. replacing ``bayes-confusion.v0.1.json``) is a
separate, deliberate decision, not something a calibration run should do
silently.

``--source interview`` (default) reads the calibration export directory this
task's shadow layer produces. ``--source 24q`` (``09-20-bayes-24q-calibration``)
instead reads the labelled 24Q corpus (``socionics_agent.calibration.corpus``)
and the per-respondent observation caches ``scripts/extract_24q_observations.py``
writes: it reports the theory-prior baseline, a leave-one-respondent-out
fitted-table cross-validation, and (with ``--judge``) an LLM-judge
side-by-side, all on the development partition by default, or the frozen 20
once with ``--frozen``. Neither source ever writes ``data/rules/`` or
includes respondent text in a report.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections import Counter
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from typing import Any, Protocol

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent import config  # noqa: E402
from socionics_agent.adapters import AdapterError  # noqa: E402
from socionics_agent.calibration import corpus as corpus_module  # noqa: E402
from socionics_agent.calibration.corpus import NormalizedRecord, load_partitions, unique_by_respondent  # noqa: E402
from socionics_agent.constants import SOCIONICS_TYPES  # noqa: E402
from socionics_agent.errors import SchemaError, ValidationError  # noqa: E402
from socionics_agent.facts import ConfirmedFacts, RawElementObservation  # noqa: E402
from socionics_agent.interview.bayes import BayesParams, ConfusionModel, position_block_and_level, posterior  # noqa: E402
from socionics_agent.interview.judge import _validate_judgement, build_request  # noqa: E402
from socionics_agent.interview.observations import ElementObservation, build_profile  # noqa: E402
from socionics_agent.theory_vocab import ATTITUDES, DIMENSION_MARKERS  # noqa: E402

from scripts.extract_24q_observations import cache_path as _corpus_cache_path  # noqa: E402

_DEFAULT_CALIBRATION_DIR = _REPO_ROOT / "data" / "calibration"
_DEFAULT_CONFUSION_PATH = _REPO_ROOT / "data" / "rules" / "bayes-confusion.v0.1.json"
_DEFAULT_QUESTION_BANK_PATH = _REPO_ROOT / "data" / "question-banks" / "core_24q.v1.json"
_BLOCKS: tuple[str, ...] = ("ego", "super_ego", "super_id", "id")
_LEVELS: tuple[str, ...] = ("1D", "2D", "3D", "4D")


class CalibrationError(ValueError):
    """Raised for a malformed calibration export file."""


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CalibrationError(f"cannot read calibration export: {path}") from exc


def load_calibration_files(directory: str | Path) -> list[tuple[Path, Mapping[str, Any]]]:
    """Load every ``*.json`` calibration export in ``directory``, sorted by name."""

    source = Path(directory)
    if not source.exists():
        return []
    files = []
    for path in sorted(source.glob("*.json")):
        payload = _load_json(path)
        if not isinstance(payload, Mapping):
            raise CalibrationError(f"{path}: calibration export must be a JSON object")
        files.append((path, payload))
    return files


def _raw_prior_counts(path: str | Path = _DEFAULT_CONFUSION_PATH) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
    """The frozen confusion table's raw Dirichlet pseudo-counts (integers, not normalized).

    ``ConfusionModel.load`` normalizes each row to probabilities, which loses
    the integer pseudo-counts this script needs to add observed counts to;
    this reads the same JSON file directly instead.
    """

    raw = _load_json(Path(path))
    attitude_prior = {
        block: {key: value for key, value in row.items() if key != "rationale"}
        for block, row in raw["attitude_given_block"].items()
    }
    dimension_prior = {
        level: {key: value for key, value in row.items() if key != "rationale"}
        for level, row in raw["dimension_given_level"].items()
    }
    return attitude_prior, dimension_prior


def summarize_file(payload: Mapping[str, Any]) -> dict[str, Any]:
    """One calibration export's headline counts (PRD R6: "per-file summary")."""

    observations = payload.get("observations") or ()
    hints = payload.get("substitution_hints") or ()
    judgements = payload.get("judgements") or ()
    shadow_posterior = payload.get("shadow_posterior")
    shadow_top1 = None
    if isinstance(shadow_posterior, Mapping):
        top3 = shadow_posterior.get("top3") or ()
        if top3 and isinstance(top3[0], Mapping):
            shadow_top1 = top3[0].get("type")
    return {
        "run_id": payload.get("run_id"),
        "reference_type": payload.get("reference_type"),
        "n_observations": len(observations),
        "n_hints": len(hints),
        "n_judgements": len(judgements),
        "shadow_top1": shadow_top1,
    }


def _observed_counts(
    files: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]], int]:
    """Per-row observed counts from every labelled (``reference_type`` set) file."""

    attitude_counts: dict[str, dict[str, int]] = {block: dict.fromkeys(ATTITUDES, 0) for block in _BLOCKS}
    dimension_counts: dict[str, dict[str, int]] = {level: dict.fromkeys(DIMENSION_MARKERS, 0) for level in _LEVELS}
    labelled_count = 0
    for payload in files:
        reference_type = payload.get("reference_type")
        if not reference_type:
            continue
        labelled_count += 1
        for observation in payload.get("observations") or ():
            element = observation.get("element")
            attitude = observation.get("attitude")
            dimension_marker = observation.get("dimension_marker")
            if not element:
                continue
            block, level = position_block_and_level(reference_type, element)
            if attitude in attitude_counts[block]:
                attitude_counts[block][attitude] += 1
            if dimension_marker in dimension_counts[level]:
                dimension_counts[level][dimension_marker] += 1
    return attitude_counts, dimension_counts, labelled_count


def _proposed_table(
    prior: Mapping[str, Mapping[str, int]], observed: Mapping[str, Mapping[str, int]],
) -> dict[str, dict[str, Any]]:
    return {
        row_key: {
            **{key: prior[row_key][key] + observed[row_key].get(key, 0) for key in prior[row_key]},
            "rationale": (
                f"prior pseudo-counts ({dict(prior[row_key])}) + "
                f"{sum(observed[row_key].values())} labelled observation(s)"
            ),
        }
        for row_key in prior
    }


def build_report(
    directory: str | Path = _DEFAULT_CALIBRATION_DIR,
    *,
    confusion_path: str | Path = _DEFAULT_CONFUSION_PATH,
) -> dict[str, Any]:
    files = load_calibration_files(directory)
    per_file = [summarize_file(payload) for _path, payload in files]
    attitude_prior, dimension_prior = _raw_prior_counts(confusion_path)
    attitude_observed, dimension_observed, labelled_count = _observed_counts(
        [payload for _path, payload in files]
    )
    return {
        "directory": str(directory),
        "file_count": len(files),
        "labelled_file_count": labelled_count,
        "files": per_file,
        "observed_counts": {
            "attitude_given_block": attitude_observed,
            "dimension_given_level": dimension_observed,
        },
        "proposed_table": {
            "status": "proposal_only_not_written",
            "attitude_given_block": _proposed_table(attitude_prior, attitude_observed),
            "dimension_given_level": _proposed_table(dimension_prior, dimension_observed),
        },
    }


@dataclass(frozen=True, slots=True)
class _JudgeState:
    """Duck-typed ``state`` for ``judge.build_request`` (PRD R10d): no ``InterviewState``."""

    element_observations: tuple[ElementObservation, ...]
    confirmed_facts: ConfirmedFacts


def _element_observations_from_cache(payload: Mapping[str, Any]) -> tuple[ElementObservation, ...]:
    """Rebuild the ``ElementObservation`` rows a cached ``extract_24q_observations.py`` file holds."""

    respondent_id = payload.get("respondent_id")
    observations: list[ElementObservation] = []
    for index, item in enumerate(payload.get("observations") or ()):
        raw = RawElementObservation.from_dict(
            {key: item.get(key) for key in ("element", "attitude", "dimension_marker", "evidence_span", "confidence")}
        )
        observations.append(
            ElementObservation.from_raw_questionnaire(
                raw,
                respondent_id=respondent_id,
                question_id=item["question_id"],
                index=index,
                extraction_version="24q-corpus.v1",
            )
        )
    return tuple(observations)


def _gather_24q_dataset(
    records: Sequence[NormalizedRecord],
    calibration_dir: str | Path,
) -> tuple[list[tuple[NormalizedRecord, tuple[ElementObservation, ...]]], int]:
    """Load cached observations for ``records`` (retest duplicates collapse to the first per PRD R8).

    A respondent without a cache file is skipped (counted, never a failure): the extraction script
    may simply not have been run for it yet.
    """

    dataset: list[tuple[NormalizedRecord, tuple[ElementObservation, ...]]] = []
    missing = 0
    for record in unique_by_respondent(records):
        path = _corpus_cache_path(calibration_dir, record.respondent_id)
        if not path.exists():
            missing += 1
            continue
        payload = _load_json(path)
        dataset.append((record, _element_observations_from_cache(payload)))
    return dataset, missing


def _normalize_counts(counts: Mapping[str, float]) -> dict[str, float]:
    total = sum(counts.values())
    if total <= 0:
        raise CalibrationError("cannot normalize an all-zero confusion row")
    return {key: value / total for key, value in counts.items()}


def observed_counts_24q(
    dataset: Sequence[tuple[NormalizedRecord, Sequence[ElementObservation]]],
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    """Confidence-weighted per-confusion-row observed counts for ``dataset`` (PRD R10/AC8).

    Mirrors ``--source interview``'s ``_observed_counts`` but reads ``reference_label`` off the
    corpus record directly instead of a calibration export's ``reference_type``.
    """

    attitude_counts: dict[str, dict[str, float]] = {block: dict.fromkeys(ATTITUDES, 0.0) for block in _BLOCKS}
    dimension_counts: dict[str, dict[str, float]] = {level: dict.fromkeys(DIMENSION_MARKERS, 0.0) for level in _LEVELS}
    for record, observations in dataset:
        if not record.reference_label:
            continue
        for observation in observations:
            block, level = position_block_and_level(record.reference_label, observation.element)
            attitude_counts[block][observation.attitude] += observation.confidence
            dimension_counts[level][observation.dimension_marker] += observation.confidence
    return attitude_counts, dimension_counts


def fit_confusion_model(
    dataset: Sequence[tuple[NormalizedRecord, Sequence[ElementObservation]]],
    base_confusion: ConfusionModel,
    *,
    confusion_path: str | Path = _DEFAULT_CONFUSION_PATH,
) -> ConfusionModel:
    """Fit a proposed confusion table: frozen prior pseudo-counts + confidence-weighted observed counts.

    Never touches ``data/rules/``: the result is only ever held in memory or written under ``--out``.
    """

    attitude_prior, dimension_prior = _raw_prior_counts(confusion_path)
    attitude_observed, dimension_observed = observed_counts_24q(dataset)
    attitude_counts: dict[str, dict[str, float]] = {
        block: {key: attitude_prior[block][key] + attitude_observed[block].get(key, 0.0) for key in attitude_prior[block]}
        for block in attitude_prior
    }
    dimension_counts: dict[str, dict[str, float]] = {
        level: {key: dimension_prior[level][key] + dimension_observed[level].get(key, 0.0) for key in dimension_prior[level]}
        for level in dimension_prior
    }
    return ConfusionModel(
        version=f"{base_confusion.version}+24q-fit",
        status="proposed_fit_not_frozen",
        tau=base_confusion.tau,
        reflective_weight=base_confusion.reflective_weight,
        questionnaire_weight=base_confusion.questionnaire_weight,
        substitution_weight=base_confusion.substitution_weight,
        attitude_given_block={block: _normalize_counts(row) for block, row in attitude_counts.items()},
        dimension_given_level={level: _normalize_counts(row) for level, row in dimension_counts.items()},
        hint_given_block=base_confusion.hint_given_block,
        digest="24q-fit",
    )


def theory_prior_metrics(
    dataset: Sequence[tuple[NormalizedRecord, tuple[ElementObservation, ...]]],
    params: BayesParams,
) -> dict[str, Any]:
    """Theory-prior baseline: hit@1, hit@3, mean entropy, mean margin, per-type recall (PRD R10a)."""

    used = 0
    hit1 = hit3 = 0
    entropies: list[float] = []
    margins: list[float] = []
    per_type_total: dict[str, int] = {}
    per_type_hit1: dict[str, int] = {}
    per_respondent_top1: dict[str, str] = {}
    for record, observations in dataset:
        if not record.reference_label or not observations:
            continue
        used += 1
        result = posterior(observations, (), params)
        entropies.append(result.entropy)
        margins.append(result.margin)
        top3_types = {type_code for type_code, _ in result.top3}
        per_respondent_top1[record.respondent_id] = result.top3[0][0]
        per_type_total[record.reference_label] = per_type_total.get(record.reference_label, 0) + 1
        if result.top3[0][0] == record.reference_label:
            hit1 += 1
            per_type_hit1[record.reference_label] = per_type_hit1.get(record.reference_label, 0) + 1
        if record.reference_label in top3_types:
            hit3 += 1
    return {
        "n_respondents": used,
        "hit_at_1": (hit1 / used) if used else None,
        "hit_at_3": (hit3 / used) if used else None,
        "mean_entropy": (sum(entropies) / used) if used else None,
        "mean_margin": (sum(margins) / used) if used else None,
        "per_type_recall": {
            type_code: per_type_hit1.get(type_code, 0) / total
            for type_code, total in sorted(per_type_total.items())
        },
        "per_respondent_top1": per_respondent_top1,
    }


def leave_one_out_cv(
    dataset: Sequence[tuple[NormalizedRecord, tuple[ElementObservation, ...]]],
    *,
    confusion_path: str | Path = _DEFAULT_CONFUSION_PATH,
) -> dict[str, Any]:
    """Leave-one-respondent-out fitted-table cross-validation (PRD R10b): hit@1, hit@3."""

    base_confusion = ConfusionModel.load(confusion_path)
    used = 0
    hit1 = hit3 = 0
    for index, (record, observations) in enumerate(dataset):
        if not record.reference_label or not observations:
            continue
        training = [item for position_, item in enumerate(dataset) if position_ != index]
        fitted = fit_confusion_model(training, base_confusion, confusion_path=confusion_path)
        result = posterior(observations, (), BayesParams(confusion=fitted))
        used += 1
        top3_types = {type_code for type_code, _ in result.top3}
        if result.top3[0][0] == record.reference_label:
            hit1 += 1
        if record.reference_label in top3_types:
            hit3 += 1
    return {
        "n_respondents": used,
        "hit_at_1": (hit1 / used) if used else None,
        "hit_at_3": (hit3 / used) if used else None,
    }


def _describe_provider_failure(respondent_id: str, exc: Exception) -> dict[str, Any]:
    """One ``failures`` entry (live finding follow-up): class/code always, our own text only.

    ``AdapterError`` messages come from -- or are worded around -- a provider response, so only
    its class and ``.code`` are ever recorded, never ``str(exc)``. ``SchemaError``/``ValidationError``
    are raised by our own validation code against our own schema, so a truncated message is safe
    and useful for triage. Shared by ``judge_side_by_side`` and ``direct_typing_side_by_side``.
    """

    exception_class = type(exc).__name__
    if isinstance(exc, AdapterError):
        return {
            "respondent_id": respondent_id,
            "exception_class": exception_class,
            "code": exc.code,
            "message": None,
        }
    return {
        "respondent_id": respondent_id,
        "exception_class": exception_class,
        "code": None,
        "message": str(exc)[:120],
    }


def judge_side_by_side(
    dataset: Sequence[tuple[NormalizedRecord, tuple[ElementObservation, ...]]],
    *,
    judge_provider: Any,
    params: BayesParams,
    repeats: int = 1,
) -> dict[str, Any]:
    """LLM judge vs. the theory-prior posterior on the same profiles (PRD R10d).

    A provider/validation failure is counted, never raised: the report reflects however many of
    ``n_calls`` actually succeeded, plus a per-failure breakdown (``failures``/``failure_counts``)
    so a high failure rate can be diagnosed instead of only observed (live finding, 2026-09-20:
    ``--judge`` on 72 respondents reported 51% failures with no breakdown).
    """

    n_calls = 0
    n_failures = 0
    hit1 = hit3 = agree1 = 0
    failures: list[dict[str, Any]] = []
    failure_counts: dict[str, int] = {}
    per_type_total: dict[str, int] = {}
    per_type_hit1: dict[str, int] = {}
    predicted_counts: dict[str, int] = {}
    per_respondent_top1s: dict[str, list[str]] = {}
    for record, observations in dataset:
        if not record.reference_label or not observations:
            continue
        confirmed_facts = ConfirmedFacts()
        profile = build_profile(observations, confirmed_facts, {})
        state = _JudgeState(element_observations=tuple(observations), confirmed_facts=confirmed_facts)
        request = build_request(state, profile, None)
        live_observation_ids = [observation.observation_id for observation in observations]
        shadow_top1 = posterior(observations, (), params).top3[0][0]
        for _ in range(max(1, repeats)):
            n_calls += 1
            try:
                raw = judge_provider.infer(request)
                judgement = _validate_judgement(
                    raw, live_observation_ids=live_observation_ids, source_profile_digest=profile.profile_digest,
                )
            except (SchemaError, ValidationError, AdapterError) as exc:
                n_failures += 1
                failure = _describe_provider_failure(record.respondent_id, exc)
                failures.append(failure)
                failure_counts[failure["exception_class"]] = failure_counts.get(failure["exception_class"], 0) + 1
                continue
            top3_types = {type_code for type_code, _ in judgement.top3}
            predicted_counts[judgement.top1] = predicted_counts.get(judgement.top1, 0) + 1
            per_respondent_top1s.setdefault(record.respondent_id, []).append(judgement.top1)
            per_type_total[record.reference_label] = per_type_total.get(record.reference_label, 0) + 1
            if judgement.top1 == record.reference_label:
                hit1 += 1
                per_type_hit1[record.reference_label] = per_type_hit1.get(record.reference_label, 0) + 1
            if record.reference_label in top3_types:
                hit3 += 1
            if judgement.top1 == shadow_top1:
                agree1 += 1
    successes = n_calls - n_failures
    result: dict[str, Any] = {
        "n_calls": n_calls,
        "n_failures": n_failures,
        "failures": failures,
        "failure_counts": failure_counts,
        "hit_at_1": (hit1 / successes) if successes else None,
        "hit_at_3": (hit3 / successes) if successes else None,
        "agreement_at_1_with_posterior": (agree1 / successes) if successes else None,
        "per_type_recall": {
            type_code: per_type_hit1.get(type_code, 0) / total
            for type_code, total in sorted(per_type_total.items())
        },
        "predicted_counts": predicted_counts,
        # Modal top-1 per respondent (across repeats): feeds
        # ``direct_typing_side_by_side``'s agreement-with-judge metric.
        "per_respondent_top1": {
            respondent_id: Counter(top1s).most_common(1)[0][0]
            for respondent_id, top1s in per_respondent_top1s.items()
        },
    }
    if repeats > 1:
        # Top-1 stability across repeats (PRD follow-up): the fraction of a respondent's
        # successful repeats that agree with that respondent's modal top-1, averaged across
        # respondents with at least one successful call.
        per_respondent_stability = {
            respondent_id: Counter(top1s).most_common(1)[0][1] / len(top1s)
            for respondent_id, top1s in per_respondent_top1s.items()
        }
        result["per_respondent_stability"] = per_respondent_stability
        result["mean_stability"] = (
            sum(per_respondent_stability.values()) / len(per_respondent_stability)
            if per_respondent_stability
            else None
        )
    return result


class DirectTyper(Protocol):
    """Duck-typed contract for a raw-questionnaire-text typer (mirrors judge/extractor clients)."""

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str: ...


DIRECT_TYPING_CONTRACT_VERSION = "24q-direct-typing.v1"

_DIRECT_TYPER_INSTRUCTION = (
    "You are given a Chinese 24-question socionics questionnaire and the respondent's answers. "
    "Rank the three most likely socionics types from the provided list using Model A reasoning; "
    "output type codes only; cite nothing. Types: " + ", ".join(SOCIONICS_TYPES) + "."
)


def _direct_typing_json_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "top3": {
                "type": "array",
                "minItems": 3,
                "maxItems": 3,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "type": {"type": "string", "enum": list(SOCIONICS_TYPES)},
                        "score": {"type": "number"},
                    },
                    "required": ["type", "score"],
                },
            },
            "notes_zh": {"type": "string"},
        },
        "required": ["top3", "notes_zh"],
    }


DIRECT_TYPING_JSON_SCHEMA: dict[str, Any] = _direct_typing_json_schema()


def _load_question_bank_texts(path: str | Path = _DEFAULT_QUESTION_BANK_PATH) -> dict[str, str]:
    """``{question_id: text}`` for the frozen 24Q bank (question text only, never a respondent answer)."""

    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return {item["question_id"]: item["text"] for item in raw["questions"]}


def build_direct_typing_request(
    respondent_id: str,
    answers: Sequence[tuple[str, str, str]],
) -> dict[str, Any]:
    """Build one direct-typing request: ``answers`` is ``(question_id, question_text, answer)``."""

    return {
        "contract": DIRECT_TYPING_CONTRACT_VERSION,
        "output_schema": DIRECT_TYPING_JSON_SCHEMA,
        "respondent_id": respondent_id,
        "answers": [
            {"question_id": question_id, "question_text": question_text, "answer": answer}
            for question_id, question_text, answer in answers
        ],
    }


def _as_mapping_payload(value: Any, *, message: str) -> Mapping[str, Any]:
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


def _validate_direct_typing(value: Mapping[str, Any] | str) -> tuple[tuple[str, float], ...]:
    """Parse and validate one raw direct-typer response into a ``top3`` tuple.

    Fail-closed like ``judge._validate_judgement``: 3 entries, each type drawn from the 16 frozen
    codes, all 3 distinct, scores non-increasing. Raises :class:`SchemaError`/:class:`ValidationError`,
    never a bare exception.
    """

    payload = _as_mapping_payload(value, message="direct typing output must be a JSON object")
    top3_raw = payload.get("top3")
    if not isinstance(top3_raw, list) or len(top3_raw) != 3:
        raise SchemaError("direct typing output top3 must be a list of 3 entries")
    notes_zh = payload.get("notes_zh")
    if not isinstance(notes_zh, str):
        raise SchemaError("direct typing output notes_zh must be a string")

    top3: list[tuple[str, float]] = []
    seen: set[str] = set()
    previous_score: float | None = None
    for item in top3_raw:
        if not isinstance(item, Mapping):
            raise SchemaError("direct typing top3 entry must be an object")
        type_code = item.get("type")
        score = item.get("score")
        if type_code not in SOCIONICS_TYPES:
            raise ValidationError("direct typing top3 type must be one of the 16 frozen codes")
        if type_code in seen:
            raise ValidationError("direct typing top3 types must be distinct")
        seen.add(type_code)
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            raise SchemaError("direct typing top3 score must be a number")
        score = float(score)
        if previous_score is not None and score > previous_score:
            raise ValidationError("direct typing top3 scores must be non-increasing")
        previous_score = score
        top3.append((type_code, score))
    return tuple(top3)


def _call_direct_typer_provider(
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
                {"role": "system", "content": _DIRECT_TYPER_INSTRUCTION},
                {"role": "user", "content": json.dumps(request, ensure_ascii=False)},
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "socionics_direct_typing",
                    "strict": True,
                    "schema": DIRECT_TYPING_JSON_SCHEMA,
                }
            },
        }
        if reasoning_effort is not None:
            kwargs["reasoning"] = {"effort": reasoning_effort}
        return create(**kwargs)
    raise AdapterError("direct typer provider client is not callable", code="direct_typer_provider_unavailable")


class ProviderDirectTyper:
    """Provider-backed raw-text direct typer, mirroring ``ProviderJudge``.

    Bypasses the observation-compression pipeline entirely: the request carries the respondent's
    full raw questionnaire text (never cached or logged by this class itself), and the response is
    a bare top-3 ranking -- this is the ceiling comparison for the observation-based judge, not a
    replacement runtime path.
    """

    def __init__(self, client: Any, *, model: str = "socionics-direct-typer", model_version: str | None = None) -> None:
        if client is None or isinstance(client, Mapping):
            raise SchemaError("direct typer client must be an injectable provider client")
        self.client = client
        self.model = model
        self.model_version = model_version or getattr(client, "model_version", model)
        self.requests: list[Mapping[str, Any]] = []

    @classmethod
    def from_env(cls, *, model: str | None = None) -> "ProviderDirectTyper":
        from socionics_agent.openai_adapter import _load_local_env

        _load_local_env()
        try:
            from openai import OpenAI
        except ImportError as exc:  # pragma: no cover - optional dependency
            raise AdapterError(
                "OpenAI SDK is required for the provider direct typer", code="provider_sdk_missing",
            ) from exc
        api_key = config.api_key()
        if not api_key:
            raise AdapterError(
                "OPENAI_API_KEY is required for the provider direct typer", code="provider_credentials_missing",
            )
        from socionics_agent.interview.extractor import _bounded_retry_count, _bounded_timeout_seconds

        kwargs: dict[str, Any] = {
            "api_key": api_key,
            "timeout": _bounded_timeout_seconds(),
            "max_retries": _bounded_retry_count(),
        }
        base_url = config.base_url()
        if base_url is not None:
            kwargs["base_url"] = base_url
        selected_model = config.model(model)
        return cls(OpenAI(**kwargs), model=selected_model, model_version=selected_model)

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        from socionics_agent.interview.extractor import _extract_response_text

        self.requests.append(request)
        reasoning_effort = config.reasoning_effort("judge")
        try:
            response = _call_direct_typer_provider(
                self.client, request, model=self.model, reasoning_effort=reasoning_effort,
            )
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(type(exc).__name__, code="direct_typer_provider_error") from exc
        return _extract_response_text(response)


class DeterministicDirectTyper:
    """Injectable fake direct typer for deterministic tests (mirrors ``DeterministicJudge``).

    Thread-safe (a lock guards ``requests``/``responses`` mutation) since
    ``direct_typing_side_by_side`` runs uncached calls through a worker pool, matching how a real
    provider client is shared across threads in production.
    """

    model_version = "fake-direct-typer.v1"

    def __init__(
        self,
        responses: Sequence[Mapping[str, Any] | str] | None = None,
        *,
        function: Any = None,
    ) -> None:
        import threading

        self.responses = list(responses or ())
        self.function = function
        self.requests: list[Mapping[str, Any]] = []
        self._lock = threading.Lock()

    def infer(self, request: Mapping[str, Any]) -> Mapping[str, Any] | str:
        with self._lock:
            self.requests.append(request)
            if self.function is not None:
                function = self.function
            elif self.responses:
                return self.responses.pop(0)
            else:
                raise SchemaError("deterministic direct typer has no configured response")
        return function(request)


def direct_cache_path(calibration_dir: str | Path, respondent_id: str, repeat_index: int = 0) -> Path:
    return Path(calibration_dir) / "24q_direct" / f"{respondent_id}.r{repeat_index}.json"


def load_direct_cached(
    calibration_dir: str | Path, respondent_id: str, repeat_index: int = 0,
) -> Mapping[str, Any] | None:
    path = direct_cache_path(calibration_dir, respondent_id, repeat_index)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_direct_cache(calibration_dir: str | Path, payload: Mapping[str, Any]) -> Path:
    """Write ``payload`` (respondent id, repeat index, and ``top3`` only -- never answer text)."""

    path = direct_cache_path(calibration_dir, payload["respondent_id"], payload.get("repeat_index", 0))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8",
    )
    os.replace(tmp_path, path)
    return path


def _process_one_direct_call(direct_typer: Any, request: Mapping[str, Any]) -> dict[str, Any]:
    """One provider call, off the main thread; never raises (result carries ``ok``/exception)."""

    started = time.monotonic()
    try:
        raw = direct_typer.infer(request)
        top3 = _validate_direct_typing(raw)
    except (SchemaError, ValidationError, AdapterError) as exc:
        return {"ok": False, "elapsed": time.monotonic() - started, "exc": exc}
    return {"ok": True, "elapsed": time.monotonic() - started, "top3": top3}


def direct_typing_side_by_side(
    records: Sequence[NormalizedRecord],
    *,
    direct_typer: Any,
    calibration_dir: str | Path,
    question_texts: Mapping[str, str] | None = None,
    repeats: int = 1,
    workers: int | None = None,
    stream: Any = None,
    judge_top1_by_respondent: Mapping[str, str] | None = None,
    prior_top1_by_respondent: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Type each respondent straight from their raw questionnaire text (PRD follow-up, 2026-09-20).

    This is a same-partition ceiling comparison for the observation-compressed
    ``theory_prior_baseline``/``judge_side_by_side`` pipeline: no element observations, no ledger --
    one provider call per (respondent, repeat) ranking the 16 types directly from the Chinese answer
    text. Cached per respondent x repeat under ``<calibration_dir>/24q_direct/`` (only type outputs
    and ids -- never answer text -- survive to disk or to this function's return value), so a re-run
    skips already-typed pairs; a validation/provider failure is counted and logged exactly like
    ``judge_side_by_side``'s, never cached (so it is retried on the next run) and never raised.
    Concurrency (``SOCIONICS_CORPUS_WORKERS``) only ever applies to the actual provider calls;
    already-cached pairs are read back synchronously.
    """

    out = stream if stream is not None else sys.stderr
    texts = question_texts if question_texts is not None else _load_question_bank_texts()
    worker_count = workers if workers is not None else config.corpus_workers()
    dataset = [record for record in unique_by_respondent(records) if record.reference_label]

    cached_hits: list[tuple[NormalizedRecord, int, tuple[tuple[str, float], ...]]] = []
    pending: list[tuple[NormalizedRecord, int, dict[str, Any]]] = []
    for record in dataset:
        answers = [
            (answer.question_id, texts.get(answer.question_id, ""), answer.text)
            for answer in record.answers
        ]
        request = build_direct_typing_request(record.respondent_id, answers)
        for repeat_index in range(max(1, repeats)):
            cached = load_direct_cached(calibration_dir, record.respondent_id, repeat_index)
            if cached is not None:
                top3 = tuple((item["type"], item["score"]) for item in cached["top3"])
                cached_hits.append((record, repeat_index, top3))
            else:
                pending.append((record, repeat_index, request))

    total = len(cached_hits) + len(pending)
    position = 0
    n_calls = 0
    n_failures = 0
    hit1 = hit3 = 0
    agree_judge = agree_judge_total = 0
    agree_prior = agree_prior_total = 0
    failures: list[dict[str, Any]] = []
    failure_counts: dict[str, int] = {}
    per_type_total: dict[str, int] = {}
    per_type_hit1: dict[str, int] = {}
    predicted_counts: dict[str, int] = {}
    per_respondent_top1s: dict[str, list[str]] = {}

    def _record_result(
        record: NormalizedRecord, top3: tuple[tuple[str, float], ...], elapsed: float, *, cached: bool,
    ) -> None:
        nonlocal position, n_calls, hit1, hit3, agree_judge, agree_judge_total, agree_prior, agree_prior_total
        position += 1
        top1 = top3[0][0]
        top3_types = {type_code for type_code, _ in top3}
        n_calls += 1
        predicted_counts[top1] = predicted_counts.get(top1, 0) + 1
        per_respondent_top1s.setdefault(record.respondent_id, []).append(top1)
        per_type_total[record.reference_label] = per_type_total.get(record.reference_label, 0) + 1
        if top1 == record.reference_label:
            hit1 += 1
            per_type_hit1[record.reference_label] = per_type_hit1.get(record.reference_label, 0) + 1
        if record.reference_label in top3_types:
            hit3 += 1
        judge_top1 = (judge_top1_by_respondent or {}).get(record.respondent_id)
        if judge_top1 is not None:
            agree_judge_total += 1
            if top1 == judge_top1:
                agree_judge += 1
        prior_top1 = (prior_top1_by_respondent or {}).get(record.respondent_id)
        if prior_top1 is not None:
            agree_prior_total += 1
            if top1 == prior_top1:
                agree_prior += 1
        suffix = " (cached)" if cached else ""
        print(
            f"[direct] {position}/{total} {record.respondent_id} ok {elapsed:.1f}s top1={top1}{suffix}",
            file=out,
        )

    def _record_failure(record: NormalizedRecord, exc: Exception, elapsed: float) -> None:
        nonlocal position, n_failures
        position += 1
        n_failures += 1
        failure = _describe_provider_failure(record.respondent_id, exc)
        failures.append(failure)
        failure_counts[failure["exception_class"]] = failure_counts.get(failure["exception_class"], 0) + 1
        print(
            f"[direct] {position}/{total} {record.respondent_id} FAIL "
            f"{elapsed:.1f}s {failure.get('code')} {failure['exception_class']}",
            file=out,
        )

    for record, _repeat_index, top3 in cached_hits:
        _record_result(record, top3, 0.0, cached=True)

    if pending:
        with ThreadPoolExecutor(max_workers=max(1, worker_count)) as pool:
            futures = {
                pool.submit(_process_one_direct_call, direct_typer, request): (record, repeat_index)
                for record, repeat_index, request in pending
            }
            for future in as_completed(futures):
                record, repeat_index = futures[future]
                outcome = future.result()
                if outcome["ok"]:
                    save_direct_cache(
                        calibration_dir,
                        {
                            "respondent_id": record.respondent_id,
                            "repeat_index": repeat_index,
                            "top3": [{"type": type_code, "score": score} for type_code, score in outcome["top3"]],
                        },
                    )
                    _record_result(record, outcome["top3"], outcome["elapsed"], cached=False)
                else:
                    _record_failure(record, outcome["exc"], outcome["elapsed"])

    result: dict[str, Any] = {
        "n_calls": n_calls,
        "n_failures": n_failures,
        "failures": failures,
        "failure_counts": failure_counts,
        "hit_at_1": (hit1 / n_calls) if n_calls else None,
        "hit_at_3": (hit3 / n_calls) if n_calls else None,
        "per_type_recall": {
            type_code: per_type_hit1.get(type_code, 0) / total_count
            for type_code, total_count in sorted(per_type_total.items())
        },
        "predicted_counts": predicted_counts,
    }
    if judge_top1_by_respondent is not None:
        result["agreement_at_1_with_judge"] = (agree_judge / agree_judge_total) if agree_judge_total else None
    if prior_top1_by_respondent is not None:
        result["agreement_at_1_with_prior"] = (agree_prior / agree_prior_total) if agree_prior_total else None
    if repeats > 1:
        per_respondent_stability = {
            respondent_id: Counter(top1s).most_common(1)[0][1] / len(top1s)
            for respondent_id, top1s in per_respondent_top1s.items()
        }
        result["per_respondent_stability"] = per_respondent_stability
        result["mean_stability"] = (
            sum(per_respondent_stability.values()) / len(per_respondent_stability)
            if per_respondent_stability
            else None
        )
    return result


def build_24q_report(
    records: Sequence[NormalizedRecord],
    *,
    calibration_dir: str | Path,
    confusion_path: str | Path = _DEFAULT_CONFUSION_PATH,
    do_fit: bool = True,
    judge_provider: Any = None,
    judge_repeats: int = 1,
    direct_typer: Any = None,
    direct_repeats: int = 1,
    direct_stream: Any = None,
) -> dict[str, Any]:
    """Build the full ``--source 24q`` report: never includes respondent text (PRD R11).

    ``direct_typer``, if given, adds a ``direct_raw_text`` block (the raw-questionnaire-text typing
    ceiling, ``direct_typing_side_by_side``) alongside the observation-compressed
    ``theory_prior_baseline``/``judge_side_by_side`` blocks -- it reads straight from ``records``'
    own answers, independent of the cached-observation ``dataset`` the other two blocks use.
    """

    dataset, missing = _gather_24q_dataset(records, calibration_dir)
    params = BayesParams(confusion=ConfusionModel.load(confusion_path))
    theory_prior_baseline = theory_prior_metrics(dataset, params)
    report: dict[str, Any] = {
        "source": "24q",
        "calibration_dir": str(calibration_dir),
        "n_records_in_partition": len(records),
        "n_respondents_with_cached_observations": len(dataset),
        "n_respondents_missing_cache": missing,
        "theory_prior_baseline": theory_prior_baseline,
    }
    attitude_observed, dimension_observed = observed_counts_24q(dataset)
    report["observed_counts"] = {
        "attitude_given_block": attitude_observed,
        "dimension_given_level": dimension_observed,
    }
    if do_fit and len(dataset) >= 2:
        report["leave_one_out_fit"] = leave_one_out_cv(dataset, confusion_path=confusion_path)
    judge_block: Mapping[str, Any] | None = None
    if judge_provider is not None:
        judge_block = judge_side_by_side(
            dataset, judge_provider=judge_provider, params=params, repeats=judge_repeats,
        )
        report["judge_side_by_side"] = judge_block
    if direct_typer is not None:
        report["direct_raw_text"] = direct_typing_side_by_side(
            records,
            direct_typer=direct_typer,
            calibration_dir=calibration_dir,
            repeats=direct_repeats,
            stream=direct_stream,
            judge_top1_by_respondent=(judge_block or {}).get("per_respondent_top1"),
            prior_top1_by_respondent=theory_prior_baseline.get("per_respondent_top1"),
        )
    return report


def render_24q_markdown(report: Mapping[str, Any]) -> str:
    """A short markdown summary table (PRD R11): baseline vs. fitted vs. judge."""

    def _row(label: str, metrics: Mapping[str, Any] | None) -> str:
        if not metrics:
            return f"| {label} | - | - | - |"
        n = metrics.get("n_respondents", metrics.get("n_calls", "-"))
        hit1 = metrics.get("hit_at_1")
        hit3 = metrics.get("hit_at_3")
        fmt = lambda v: "-" if v is None else f"{v:.3f}"  # noqa: E731
        return f"| {label} | {n} | {fmt(hit1)} | {fmt(hit3)} |"

    lines = [
        "# 24Q calibration report",
        "",
        f"- records in partition: {report.get('n_records_in_partition')}",
        f"- respondents with cached observations: {report.get('n_respondents_with_cached_observations')}",
        f"- respondents missing cache: {report.get('n_respondents_missing_cache')}",
        "",
        "| stage | n | hit@1 | hit@3 |",
        "| --- | --- | --- | --- |",
        _row("theory_prior_baseline", report.get("theory_prior_baseline")),
        _row("leave_one_out_fit", report.get("leave_one_out_fit")),
        _row("judge_side_by_side", report.get("judge_side_by_side")),
        _row("direct_raw_text", report.get("direct_raw_text")),
        "",
    ]

    def _failure_table(label: str, block: Mapping[str, Any]) -> list[str]:
        rows = [
            f"## {label} failures",
            "",
            f"- n_calls: {block.get('n_calls')}, n_failures: {block.get('n_failures')}",
            "",
            "| failure class | n |",
            "| --- | --- |",
        ]
        for exception_class, count in sorted(block["failure_counts"].items()):
            rows.append(f"| {exception_class} | {count} |")
        rows.append("")
        return rows

    judge_block = report.get("judge_side_by_side")
    if isinstance(judge_block, Mapping) and judge_block.get("failure_counts"):
        lines.extend(_failure_table("judge", judge_block))
    if isinstance(judge_block, Mapping) and judge_block.get("mean_stability") is not None:
        lines.append(f"- judge top-1 stability across repeats (mean): {judge_block['mean_stability']:.3f}")
        lines.append("")

    direct_block = report.get("direct_raw_text")
    if isinstance(direct_block, Mapping) and direct_block.get("failure_counts"):
        lines.extend(_failure_table("direct raw-text typer", direct_block))
    if isinstance(direct_block, Mapping):
        if direct_block.get("mean_stability") is not None:
            lines.append(f"- direct typer top-1 stability across repeats (mean): {direct_block['mean_stability']:.3f}")
            lines.append("")
        if direct_block.get("agreement_at_1_with_judge") is not None:
            lines.append(f"- direct vs judge top-1 agreement: {direct_block['agreement_at_1_with_judge']:.3f}")
            lines.append("")
        if direct_block.get("agreement_at_1_with_prior") is not None:
            lines.append(f"- direct vs Bayes prior top-1 agreement: {direct_block['agreement_at_1_with_prior']:.3f}")
            lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "directory", nargs="?", default=str(_DEFAULT_CALIBRATION_DIR),
        help="calibration export directory (default: data/calibration)",
    )
    parser.add_argument(
        "--source", choices=("interview", "24q"), default="interview",
        help="calibration data source: the interview shadow-export directory, or the labelled 24Q corpus",
    )
    parser.add_argument("--out", type=Path, default=None, help="write the JSON report here instead of stdout")
    parser.add_argument(
        "--frozen", action="store_true",
        help="(--source 24q only) evaluate the held-out 20 frozen records once, instead of development",
    )
    parser.add_argument(
        "--calibration-dir", type=Path, default=None,
        help="(--source 24q only) override the calibration directory holding cached observations/reports",
    )
    parser.add_argument(
        "--confusion-path", type=Path, default=_DEFAULT_CONFUSION_PATH,
        help="(--source 24q only) override the frozen confusion-table JSON used as the prior",
    )
    parser.add_argument(
        "--no-fit", action="store_true",
        help="(--source 24q only) skip the leave-one-out fitted-table cross-validation",
    )
    parser.add_argument(
        "--judge", action="store_true",
        help="(--source 24q only) also run the LLM judge side-by-side (requires OPENAI_API_KEY)",
    )
    parser.add_argument(
        "--judge-repeats", type=int, default=1,
        help="(--source 24q only, with --judge) repeat the judge call per respondent for variance",
    )
    parser.add_argument(
        "--direct", action="store_true",
        help=(
            "(--source 24q only) also run the raw-questionnaire-text direct-typing ceiling "
            "(requires OPENAI_API_KEY); cached per respondent under 24q_direct/"
        ),
    )
    parser.add_argument(
        "--direct-repeats", type=int, default=1,
        help="(--source 24q only, with --direct) repeat the direct-typing call per respondent for variance",
    )
    parser.add_argument(
        "--normalized-path", type=Path, default=None,
        help="(--source 24q only) override the normalized corpus JSONL path (mainly for tests)",
    )
    parser.add_argument(
        "--freeze-manifest-path", type=Path, default=None,
        help="(--source 24q only) override the freeze-manifest JSON path (mainly for tests)",
    )
    parser.add_argument(
        "--exclusions-path", type=Path, default=None,
        help="(--source 24q only) override the development-exclusions JSON path (mainly for tests)",
    )
    args = parser.parse_args(argv)

    if args.source == "24q":
        return _main_24q(args)

    report = build_report(args.directory)
    text = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


def _main_24q(args: argparse.Namespace) -> int:
    partitions = load_partitions(
        normalized_path=args.normalized_path or corpus_module.DEFAULT_NORMALIZED_PATH,
        freeze_manifest_path=args.freeze_manifest_path or corpus_module.DEFAULT_FREEZE_MANIFEST_PATH,
        exclusions_path=args.exclusions_path or corpus_module.DEFAULT_EXCLUSIONS_PATH,
    )
    records = partitions["frozen"] if args.frozen else partitions["development"]
    calibration_dir = args.calibration_dir if args.calibration_dir is not None else config.calibration_dir()

    judge_provider = None
    if args.judge:
        from socionics_agent.interview.judge import ProviderJudge

        judge_provider = ProviderJudge.from_env()

    direct_typer = None
    if args.direct:
        direct_typer = ProviderDirectTyper.from_env()
        print(
            f"[direct] model={direct_typer.model} effort={config.reasoning_effort('judge')} "
            f"timeout={config.timeout_seconds():.0f}s workers={config.corpus_workers()}",
            file=sys.stderr,
        )

    report = build_24q_report(
        records,
        calibration_dir=calibration_dir,
        confusion_path=args.confusion_path,
        do_fit=(not args.frozen) and (not args.no_fit),
        judge_provider=judge_provider,
        judge_repeats=args.judge_repeats,
        direct_typer=direct_typer,
        direct_repeats=args.direct_repeats,
    )
    markdown = render_24q_markdown(report)

    if args.out is not None:
        json_path = args.out
    else:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix = "-frozen" if args.frozen else ""
        json_path = Path(calibration_dir) / "reports" / f"{timestamp}-24q{suffix}.json"
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8",
    )
    markdown_path = json_path.with_suffix(".md")
    markdown_path.write_text(markdown, encoding="utf-8")

    print(json.dumps({"json_report": str(json_path), "markdown_report": str(markdown_path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
