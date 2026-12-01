#!/usr/bin/env python3
"""Per-answer element-signal labeler runner (``10-06-element-signal-labeler``,
PRD R1, R5-R7, AC4, AC6).

Reads every development-partition 24Q answer whose question has theory
metadata (``socionics_agent.calibration.corpus.load_partitions()``, never the
frozen or excluded partitions), labels each answer's question-element
strength/value/EX-NR-ST-TM presence with
``socionics_agent.calibration.signal_labeling``, and caches one run file per
``(rubric version, variant, respondent, question, repeat)`` under
``socionics_agent.calibration.signal_cache``'s layout -- resumable, so a
re-run only fills in missing cells.

Three owner-approved stages (PRD R6), one per invocation:

- ``pilot``: 10 development respondents (at most one per type, seeded
  selection), all their answers, variant ``base``, ``SOCIONICS_SIGNAL_REPEATS``
  repeats each.
- ``full``: every development answer, variant ``base``, same repeat count
  (reuses any pilot runs already cached under the same rubric version).
- ``perturb``: a seeded, question-stratified 300-answer subset, 3 repeats of
  each perturbation variant (reworded rubric, reordered rubric, paraphrased
  answer text, second model) -- the last skipped with a note when
  ``SOCIONICS_SIGNAL_ALT_MODEL`` is unset.

``--fake`` swaps in the deterministic labeler/paraphraser for an offline
smoke run (no network, no credential); every cached run/paraphrase payload is
stamped ``"fake": true`` and reports the fake labeler's own ``model_version``
(never the configured provider model name), so a fake run can never be
mistaken for real provider data downstream. Configuration is env-only (repeat
count, reasoning effort, second model) -- this script takes no other flags.
Progress goes to stderr; one JSON summary line goes to stdout.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent import config  # noqa: E402
from socionics_agent.adapters import AdapterError  # noqa: E402
from socionics_agent.calibration import corpus  # noqa: E402
from socionics_agent.calibration import signal_cache  # noqa: E402
from socionics_agent.calibration.corpus import NormalizedRecord  # noqa: E402
from socionics_agent.calibration.signal_labeling import (  # noqa: E402
    SIGNAL_LABELING_CONTRACT_VERSION,
    DeterministicSignalLabeler,
    ProviderSignalLabeler,
    build_labeling_request,
    derive_dimension,
    request_id_for,
    validate_labeling_response,
)
from socionics_agent.calibration.signal_paraphrase import (  # noqa: E402
    ANSWER_PARAPHRASE_CONTRACT_VERSION,
    DeterministicAnswerParaphraser,
    ProviderAnswerParaphraser,
    build_paraphrase_request,
    paraphrase_request_id_for,
    validate_paraphrase,
)
from socionics_agent.calibration.signal_rubric import (  # noqa: E402
    DEFAULT_RUBRIC_PATH,
    SignalRubric,
    load_rubric,
    prompt_digest as compute_prompt_digest,
    render_system_prompt,
)
from socionics_agent.context.build_questionnaire import load_question_bank  # noqa: E402
from socionics_agent.errors import SchemaError, ValidationError  # noqa: E402
from socionics_agent.theory_metadata import TheoryMetadataRegistry, load_theory_metadata  # noqa: E402

__all__ = [
    "PERTURB_REPEATS",
    "PERTURB_TOTAL_UNITS",
    "PERTURB_VARIANTS",
    "PILOT_SIZE",
    "SELECTION_SEED",
    "STAGES",
    "AnswerUnit",
    "collect_units",
    "main",
    "run_stage",
    "select_perturb_units",
    "select_pilot_respondents",
]

STAGES = ("pilot", "full", "perturb")

# Fixed (PRD R6/R7): never read from the environment -- these shape the
# labeled dataset itself, not a per-invocation operational knob.
SELECTION_SEED = "element-signal-probe.v1"
PILOT_SIZE = 10
PERTURB_TOTAL_UNITS = 300
PERTURB_REPEATS = 3
PERTURB_VARIANTS = ("alt_wording", "reordered", "paraphrased", "alt_model")

_PROGRESS_EVERY = 25


@dataclass(frozen=True, slots=True)
class AnswerUnit:
    """One labelable (respondent, question) answer.

    ``reference_label`` is used only by pilot selection's stratification
    (``select_pilot_respondents``) -- it is never read by anything that
    builds a provider request.
    """

    respondent_id: str
    question_id: str
    element: str
    explicit_demands: tuple[str, ...]
    text: str
    reference_label: str | None


@dataclass(frozen=True, slots=True)
class _LabelingJob:
    variant: str
    unit: AnswerUnit
    repeat: int
    labeled_text: str


def collect_units(
    records: Sequence[NormalizedRecord], metadata: TheoryMetadataRegistry,
) -> tuple[tuple[AnswerUnit, ...], int]:
    """Build one :class:`AnswerUnit` per non-blank answer whose question has
    theory metadata (PRD R1). Returns ``(units, skipped_blank_count)``."""

    units: list[AnswerUnit] = []
    skipped_blank = 0
    for record in records:
        for answer in record.answers:
            try:
                question_meta = metadata.question(answer.question_id)
            except ValidationError:
                continue
            if not question_meta.primary_elements:
                continue
            if not answer.text.strip():
                skipped_blank += 1
                continue
            units.append(
                AnswerUnit(
                    respondent_id=record.respondent_id,
                    question_id=answer.question_id,
                    element=question_meta.primary_elements[0],
                    explicit_demands=question_meta.explicit_demands,
                    text=answer.text,
                    reference_label=record.reference_label,
                )
            )
    return tuple(units), skipped_blank


def _sort_digest(*parts: str) -> str:
    return hashlib.sha256("".join(parts).encode("utf-8")).hexdigest()


def select_pilot_respondents(
    records: Sequence[NormalizedRecord], *, seed: str = SELECTION_SEED, size: int = PILOT_SIZE,
) -> tuple[str, ...]:
    """Seeded pilot selection (PRD R6/design.md "Unit selection and stages"):
    respondents sorted by ``sha256(seed + respondent_id)``, the first
    respondent of each not-yet-taken ``reference_label`` until ``size``."""

    ordered = sorted(records, key=lambda record: _sort_digest(seed, record.respondent_id))
    chosen: list[str] = []
    seen_labels: set[Any] = set()
    for record in ordered:
        if record.reference_label in seen_labels:
            continue
        seen_labels.add(record.reference_label)
        chosen.append(record.respondent_id)
        if len(chosen) >= size:
            break
    return tuple(chosen)


def select_perturb_units(
    units: Sequence[AnswerUnit], *, seed: str = SELECTION_SEED, total: int = PERTURB_TOTAL_UNITS,
) -> tuple[AnswerUnit, ...]:
    """Seeded, question-stratified perturb selection: for each question id
    (sorted), that question's units sorted by
    ``sha256(seed + respondent_id + question_id)``; the total is distributed
    as evenly as possible across questions, earlier question ids (by sorted
    id) taking the one-unit remainder first -- 24 questions and ``total=300``
    gives the documented 12 questions at 13 units, 12 at 12."""

    by_question: dict[str, list[AnswerUnit]] = {}
    for unit in units:
        by_question.setdefault(unit.question_id, []).append(unit)
    question_ids = sorted(by_question)
    n_questions = len(question_ids)
    if n_questions == 0:
        return ()
    base_take, remainder = divmod(total, n_questions)

    selected: list[AnswerUnit] = []
    for index, question_id in enumerate(question_ids):
        take = base_take + 1 if index < remainder else base_take
        candidates = sorted(
            by_question[question_id], key=lambda unit: _sort_digest(seed, unit.respondent_id, question_id),
        )
        selected.extend(candidates[:take])
    return tuple(selected)


def _load_or_build_pilot_manifest(
    calibration_dir: str | Path, records: Sequence[NormalizedRecord],
) -> tuple[str, ...]:
    existing = signal_cache.load_manifest(calibration_dir, "pilot")
    if existing is not None:
        return tuple(existing["respondent_ids"])
    respondent_ids = select_pilot_respondents(records)
    signal_cache.save_manifest(
        calibration_dir, "pilot",
        {"seed": SELECTION_SEED, "size": PILOT_SIZE, "respondent_ids": list(respondent_ids)},
    )
    return respondent_ids


def _load_or_build_perturb_manifest(
    calibration_dir: str | Path, units: Sequence[AnswerUnit],
) -> tuple[tuple[str, str], ...]:
    existing = signal_cache.load_manifest(calibration_dir, "perturb")
    if existing is not None:
        return tuple((item["respondent_id"], item["question_id"]) for item in existing["units"])
    selected = select_perturb_units(units)
    keys = tuple((unit.respondent_id, unit.question_id) for unit in selected)
    signal_cache.save_manifest(
        calibration_dir, "perturb",
        {
            "seed": SELECTION_SEED,
            "total": len(keys),
            "units": [{"respondent_id": rid, "question_id": qid} for rid, qid in keys],
        },
    )
    return keys


def _build_labelers(
    rubric: SignalRubric,
    parameter_definitions: Mapping[str, str],
    *,
    fake: bool,
    needed_variants: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Build one labeler entry per cache variant actually needed this run.

    Each entry: ``labeler``, ``prompt_variant``, ``prompt_digest``, ``model``,
    ``reasoning_effort``, ``fake`` -- the reasoning effort captured once so
    every run payload this invocation writes reports the exact value used,
    independent of what the labeler itself would separately resolve at call
    time. ``model`` is the configured model name (``config.signal_model()``
    for every variant except ``alt_model``, which always uses
    ``config.signal_alt_model()`` -- owner decision 2026-10-06: the pilot
    runs under a dedicated model while the rest of the product keeps
    ``SOCIONICS_OPENAI_MODEL``); the run payload itself instead reports
    ``labeler.model_version`` (identical to ``model`` for a real labeler, the
    fixed fake-labeler constant for ``--fake`` -- see ``_process_job``), so a
    fake run is never mistaken for a real one.
    """

    effort = config.reasoning_effort("signal")
    default_model = config.signal_model()
    alt_model = config.signal_alt_model()

    labelers: dict[str, dict[str, Any]] = {}
    for variant in needed_variants:
        if variant == "alt_model":
            if alt_model is None:
                continue
            model_name = alt_model
        else:
            model_name = default_model
        prompt_variant = signal_cache.PROMPT_VARIANT_FOR[variant]
        system_prompt = render_system_prompt(rubric, prompt_variant, parameter_definitions)
        digest = compute_prompt_digest(system_prompt)
        if fake:
            labeler: Any = DeterministicSignalLabeler()
        else:
            labeler = ProviderSignalLabeler.from_env(system_prompt=system_prompt, model=model_name)
        labelers[variant] = {
            "labeler": labeler,
            "prompt_variant": prompt_variant,
            "prompt_digest": digest,
            "model": model_name,
            "reasoning_effort": effort,
            "fake": fake,
        }
    return labelers


def _process_job(
    job: _LabelingJob,
    *,
    rubric: SignalRubric,
    labelers: Mapping[str, Mapping[str, Any]],
    calibration_dir: str | Path,
    question_texts: Mapping[str, str],
) -> dict[str, Any]:
    """Run one labeling call; never raises. Returns a diagnostics dict used
    for progress/failure logging -- never includes answer or paraphrase text."""

    entry = labelers[job.variant]
    request_id = request_id_for(job.unit.respondent_id, job.unit.question_id, job.variant, job.repeat)
    request = build_labeling_request(
        request_id, question_texts[job.unit.question_id], job.unit.element, job.labeled_text,
    )
    started = time.monotonic()
    try:
        raw_result, usage = entry["labeler"].label_with_usage(request)
        label = validate_labeling_response(raw_result, job.labeled_text)
    except (AdapterError, SchemaError) as exc:
        elapsed = time.monotonic() - started
        code = getattr(exc, "code", None) or "signal_label_failed"
        cause = exc.__cause__
        exception_class = type(cause).__name__ if cause is not None else type(exc).__name__
        return {
            "ok": False,
            "respondent_id": job.unit.respondent_id,
            "question_id": job.unit.question_id,
            "variant": job.variant,
            "repeat": job.repeat,
            "elapsed_seconds": elapsed,
            "code": code,
            "exception_class": exception_class,
        }

    elapsed = time.monotonic() - started
    payload = {
        "contract": SIGNAL_LABELING_CONTRACT_VERSION,
        "rubric_version": rubric.version,
        "rubric_digest": rubric.digest,
        "prompt_variant": entry["prompt_variant"],
        "prompt_digest": entry["prompt_digest"],
        "variant": job.variant,
        # The labeler's own ``model_version`` -- identical to the configured
        # model for a real labeler, but the fixed fake-labeler constant under
        # ``--fake`` -- so a fake run can never report a real model name
        # (known defect: fake runs were otherwise indistinguishable from real
        # ones once the variant's configured model name was stamped in).
        "model": entry["labeler"].model_version,
        "fake": entry["fake"],
        "reasoning_effort": entry["reasoning_effort"],
        "repeat": job.repeat,
        "respondent_id": job.unit.respondent_id,
        "question_id": job.unit.question_id,
        "element": job.unit.element,
        "explicit_demands": list(job.unit.explicit_demands),
        "elapsed_seconds": elapsed,
        "usage": usage,
        "raw_response": raw_result if isinstance(raw_result, (Mapping, str)) else None,
        "label": label.to_dict(),
        "dimension_raw": derive_dimension(label.parameters),
        "dimension_strict": derive_dimension(label.parameters, ignore=job.unit.explicit_demands),
    }
    signal_cache.save_run(
        calibration_dir, rubric.version, job.variant, job.unit.respondent_id, job.unit.question_id, job.repeat, payload,
    )
    return {
        "ok": True,
        "respondent_id": job.unit.respondent_id,
        "question_id": job.unit.question_id,
        "variant": job.variant,
        "repeat": job.repeat,
        "elapsed_seconds": elapsed,
        "usage": usage,
    }


def _plan_jobs(
    calibration_dir: str | Path,
    rubric: SignalRubric,
    variant: str,
    units: Sequence[AnswerUnit],
    repeats: int,
    *,
    labeled_text_fn: Any,
    expected_model: str,
    expected_fake: bool,
    expected_reasoning_effort: str,
) -> tuple[list[_LabelingJob], int]:
    """Enumerate every ``(unit, repeat)`` cell for ``variant``: already-cached
    cells are digest-checked and counted (AC4: a mismatch raises here, never
    silently reused); a unit whose ``labeled_text_fn`` returns ``None`` (e.g.
    no paraphrase yet) contributes no cell at all.

    A cached cell whose stored ``model``/``fake``/``reasoning_effort`` does
    not match ``expected_model``/``expected_fake``/``expected_reasoning_effort``
    (the labeler that would produce this variant right now -- its
    ``model_version`` and the effort captured for it, the same values a
    fresh run would stamp into the payload) also raises, before any new call
    is made -- a stale cache from a different ``SOCIONICS_SIGNAL_MODEL``,
    a different ``SOCIONICS_SIGNAL_REASONING_EFFORT``, or a previous
    ``--fake`` run must never be silently reused
    (``signal_cache.check_run_matches_labeler``).
    """

    jobs: list[_LabelingJob] = []
    cached = 0
    for unit in units:
        labeled_text = labeled_text_fn(unit)
        if labeled_text is None:
            continue
        for repeat in range(repeats):
            path = signal_cache.run_path(
                calibration_dir, rubric.version, variant, unit.respondent_id, unit.question_id, repeat,
            )
            if path.exists():
                payload = signal_cache.load_run(path, rubric_digest=rubric.digest)
                signal_cache.check_run_matches_labeler(
                    payload, variant=variant, expected_model=expected_model, expected_fake=expected_fake,
                    expected_reasoning_effort=expected_reasoning_effort,
                )
                cached += 1
                continue
            jobs.append(_LabelingJob(variant=variant, unit=unit, repeat=repeat, labeled_text=labeled_text))
    return jobs, cached


def _execute_jobs(
    jobs: Sequence[_LabelingJob],
    *,
    rubric: SignalRubric,
    labelers: Mapping[str, Mapping[str, Any]],
    calibration_dir: str | Path,
    question_texts: Mapping[str, str],
    workers: int,
    stream: Any,
) -> tuple[int, int, dict[str, int]]:
    completed = 0
    failed = 0
    usage_totals = {"input_tokens": 0, "output_tokens": 0, "cached_input_tokens": 0, "reasoning_tokens": 0}
    total = len(jobs)
    if total == 0:
        return 0, 0, usage_totals

    def _run(job: _LabelingJob) -> dict[str, Any]:
        return _process_job(
            job, rubric=rubric, labelers=labelers, calibration_dir=calibration_dir, question_texts=question_texts,
        )

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(_run, job) for job in jobs]
        for index, future in enumerate(as_completed(futures), start=1):
            outcome = future.result()
            if outcome["ok"]:
                completed += 1
                usage = outcome.get("usage")
                if usage:
                    for key in usage_totals:
                        value = usage.get(key)
                        if isinstance(value, (int, float)):
                            usage_totals[key] += value
            else:
                failed += 1
                signal_cache.append_failure(
                    calibration_dir,
                    {
                        "respondent_id": outcome["respondent_id"],
                        "question_id": outcome["question_id"],
                        "variant": outcome["variant"],
                        "repeat": outcome["repeat"],
                        "code": outcome["code"],
                        "exception_class": outcome["exception_class"],
                        "elapsed_seconds": round(outcome["elapsed_seconds"], 3),
                    },
                )
            if index % _PROGRESS_EVERY == 0 or index == total:
                print(f"[signal] {index}/{total} completed={completed} failed={failed}", file=stream)

    return completed, failed, usage_totals


def _ensure_paraphrases(
    paraphraser: Any,
    calibration_dir: str | Path,
    units: Sequence[AnswerUnit],
    *,
    fake: bool,
    workers: int,
    stream: Any,
) -> tuple[dict[tuple[str, str], str], list[dict[str, Any]]]:
    """Ensure every unit's V3 paraphrase is cached (PRD R7: one call per
    answer, shared across repeats, independent of the rubric version).
    Returns ``((respondent_id, question_id) -> paraphrase_text, failures)``."""

    paraphrase_map: dict[tuple[str, str], str] = {}
    pending: list[AnswerUnit] = []
    for unit in units:
        cached = signal_cache.load_paraphrase(calibration_dir, unit.respondent_id, unit.question_id)
        if cached is not None:
            paraphrase_map[(unit.respondent_id, unit.question_id)] = cached["paraphrase"]
        else:
            pending.append(unit)

    if not pending:
        return paraphrase_map, []

    def _generate(unit: AnswerUnit) -> tuple[AnswerUnit, str | None, dict[str, Any] | None]:
        started = time.monotonic()
        try:
            request_id = paraphrase_request_id_for(unit.respondent_id, unit.question_id)
            request = build_paraphrase_request(request_id, unit.text)
            raw_result, usage = paraphraser.paraphrase_with_usage(request)
            paraphrase_text = validate_paraphrase(raw_result)
        except (AdapterError, SchemaError) as exc:
            elapsed = time.monotonic() - started
            code = getattr(exc, "code", None) or "signal_paraphrase_failed"
            cause = exc.__cause__
            exception_class = type(cause).__name__ if cause is not None else type(exc).__name__
            return (
                unit,
                None,
                {
                    "respondent_id": unit.respondent_id,
                    "question_id": unit.question_id,
                    "variant": "paraphrased",
                    "repeat": 0,
                    "code": code,
                    "exception_class": exception_class,
                    "elapsed_seconds": round(elapsed, 3),
                },
            )
        payload = {
            "contract": ANSWER_PARAPHRASE_CONTRACT_VERSION,
            "respondent_id": unit.respondent_id,
            "question_id": unit.question_id,
            "paraphrase": paraphrase_text,
            "usage": usage,
            "fake": fake,
            # Paraphrases are inputs, not labels (never model-guarded like a
            # labeling run), but the model that produced them is still worth
            # recording for later auditing.
            "model": paraphraser.model_version,
        }
        signal_cache.save_paraphrase(calibration_dir, unit.respondent_id, unit.question_id, payload)
        return unit, paraphrase_text, None

    failures: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for unit, paraphrase_text, failure in pool.map(_generate, pending):
            if failure is not None:
                failures.append(failure)
            else:
                paraphrase_map[(unit.respondent_id, unit.question_id)] = paraphrase_text

    print(f"[signal] paraphrase: {len(pending) - len(failures)}/{len(pending)} generated", file=stream)
    return paraphrase_map, failures


def _run_base_stage(
    *,
    calibration_dir: str | Path,
    rubric: SignalRubric,
    parameter_definitions: Mapping[str, str],
    units: Sequence[AnswerUnit],
    fake: bool,
    workers: int,
    stream: Any,
    question_texts: Mapping[str, str],
) -> dict[str, Any]:
    repeats = config.signal_repeats()
    labelers = _build_labelers(rubric, parameter_definitions, fake=fake, needed_variants=["base"])
    entry = labelers["base"]
    jobs, cached = _plan_jobs(
        calibration_dir, rubric, "base", units, repeats, labeled_text_fn=lambda unit: unit.text,
        expected_model=entry["labeler"].model_version, expected_fake=entry["fake"],
        expected_reasoning_effort=entry["reasoning_effort"],
    )
    # The model *actually used* -- the labeler's own ``model_version``, which
    # is the fixed fake-labeler constant under ``--fake`` rather than the
    # configured model name (see ``_build_labelers``/``_process_job``).
    print(
        f"[signal] model={entry['labeler'].model_version} effort={entry['reasoning_effort']} k={repeats} "
        f"workers={workers} rubric={rubric.version}:{rubric.digest[:12]} units={len(units)} "
        f"planned={len(jobs)} cached={cached}",
        file=stream,
    )
    completed, failed, usage_totals = _execute_jobs(
        jobs, rubric=rubric, labelers=labelers, calibration_dir=calibration_dir,
        question_texts=question_texts, workers=workers, stream=stream,
    )
    return {
        "repeats": repeats,
        "planned": len(jobs),
        "cached": cached,
        "completed": completed,
        "failed": failed,
        "usage_totals": usage_totals,
    }


def _run_perturb_stage(
    *,
    calibration_dir: str | Path,
    rubric: SignalRubric,
    parameter_definitions: Mapping[str, str],
    units: Sequence[AnswerUnit],
    fake: bool,
    workers: int,
    stream: Any,
    question_texts: Mapping[str, str],
) -> dict[str, Any]:
    alt_model = config.signal_alt_model()
    variants_to_run = list(PERTURB_VARIANTS)
    skipped_variants: list[str] = []
    if alt_model is None:
        variants_to_run.remove("alt_model")
        skipped_variants.append("alt_model")
        print("[signal] skipping variant=alt_model: SOCIONICS_SIGNAL_ALT_MODEL is unset", file=stream)

    labelers = _build_labelers(rubric, parameter_definitions, fake=fake, needed_variants=variants_to_run)

    paraphrase_map: dict[tuple[str, str], str] = {}
    paraphrase_failures: list[dict[str, Any]] = []
    if "paraphrased" in variants_to_run:
        paraphraser: Any = (
            DeterministicAnswerParaphraser() if fake else ProviderAnswerParaphraser.from_env(model=config.signal_model())
        )
        paraphrase_map, paraphrase_failures = _ensure_paraphrases(
            paraphraser, calibration_dir, units, fake=fake, workers=workers, stream=stream,
        )

    def _text_for(variant: str, unit: AnswerUnit) -> str | None:
        if variant == "paraphrased":
            # None when a unit's paraphrase generation failed above: _plan_jobs
            # then contributes no cell for it this run (retried next time).
            return paraphrase_map.get((unit.respondent_id, unit.question_id))
        return unit.text

    all_jobs: list[_LabelingJob] = []
    cached_total = 0
    for variant in variants_to_run:
        entry = labelers[variant]
        jobs, cached = _plan_jobs(
            calibration_dir, rubric, variant, units, PERTURB_REPEATS,
            labeled_text_fn=lambda unit, _variant=variant: _text_for(_variant, unit),
            expected_model=entry["labeler"].model_version, expected_fake=entry["fake"],
            expected_reasoning_effort=entry["reasoning_effort"],
        )
        all_jobs.extend(jobs)
        cached_total += cached

    # The model actually used per variant -- each labeler's own
    # ``model_version`` (the fixed fake-labeler constant under ``--fake``,
    # otherwise the configured model), not the raw configured name.
    models_used = {variant: labelers[variant]["labeler"].model_version for variant in variants_to_run}
    print(
        f"[signal] perturb variants={variants_to_run} models={models_used} repeats={PERTURB_REPEATS} "
        f"workers={workers} rubric={rubric.version}:{rubric.digest[:12]} units={len(units)} "
        f"planned={len(all_jobs)} cached={cached_total} skipped_variants={skipped_variants}",
        file=stream,
    )

    completed, failed, usage_totals = _execute_jobs(
        all_jobs, rubric=rubric, labelers=labelers, calibration_dir=calibration_dir,
        question_texts=question_texts, workers=workers, stream=stream,
    )

    for failure in paraphrase_failures:
        signal_cache.append_failure(calibration_dir, failure)
    failed += len(paraphrase_failures)

    return {
        "perturb_repeats": PERTURB_REPEATS,
        "planned": len(all_jobs),
        "cached": cached_total,
        "completed": completed,
        "failed": failed,
        "skipped_variants": skipped_variants,
        "usage_totals": usage_totals,
    }


def run_stage(
    stage: str,
    *,
    calibration_dir: str | Path,
    fake: bool = False,
    rubric_path: str | Path = DEFAULT_RUBRIC_PATH,
    workers: int | None = None,
    normalized_path: str | Path = corpus.DEFAULT_NORMALIZED_PATH,
    freeze_manifest_path: str | Path = corpus.DEFAULT_FREEZE_MANIFEST_PATH,
    exclusions_path: str | Path = corpus.DEFAULT_EXCLUSIONS_PATH,
    question_bank_path: str | Path | None = None,
    stream: Any = None,
) -> dict[str, Any]:
    """Run one stage end to end; returns the JSON-ready summary dict.

    ``normalized_path``/``freeze_manifest_path``/``exclusions_path``/
    ``question_bank_path`` default to the real project files but are
    overridable so tests can inject a small synthetic corpus (AC6) without
    touching ``data/``. Only the development partition is ever loaded here --
    this function never reads ``partitions["frozen"]``/``partitions["excluded"]``.
    """

    if stage not in STAGES:
        raise ValueError(f"unknown stage: {stage!r}; expected one of {STAGES}")
    out = stream if stream is not None else sys.stderr
    calibration_dir = Path(calibration_dir)
    worker_count = workers if workers is not None else config.corpus_workers()

    metadata = load_theory_metadata()
    question_bank = load_question_bank(question_bank_path) if question_bank_path else load_question_bank()
    question_texts = {question.question_id: question.text for question in question_bank.questions}

    partitions = corpus.load_partitions(
        normalized_path=normalized_path, freeze_manifest_path=freeze_manifest_path, exclusions_path=exclusions_path,
    )
    development_records = corpus.unique_by_respondent(partitions["development"])
    units, skipped_blank = collect_units(development_records, metadata)

    rubric = load_rubric(rubric_path)
    parameter_definitions = dict(metadata.parameter_definitions)

    if stage == "pilot":
        respondent_ids = set(_load_or_build_pilot_manifest(calibration_dir, development_records))
        stage_units = tuple(unit for unit in units if unit.respondent_id in respondent_ids)
    elif stage == "full":
        stage_units = units
    else:
        keys = _load_or_build_perturb_manifest(calibration_dir, units)
        by_key = {(unit.respondent_id, unit.question_id): unit for unit in units}
        stage_units = tuple(by_key[key] for key in keys if key in by_key)

    if stage in ("pilot", "full"):
        stage_summary = _run_base_stage(
            calibration_dir=calibration_dir, rubric=rubric, parameter_definitions=parameter_definitions,
            units=stage_units, fake=fake, workers=worker_count, stream=out, question_texts=question_texts,
        )
    else:
        stage_summary = _run_perturb_stage(
            calibration_dir=calibration_dir, rubric=rubric, parameter_definitions=parameter_definitions,
            units=stage_units, fake=fake, workers=worker_count, stream=out, question_texts=question_texts,
        )

    stage_summary.update(
        {
            "stage": stage,
            "calibration_dir": str(calibration_dir),
            "rubric_version": rubric.version,
            "rubric_digest": rubric.digest[:12],
            "fake": fake,
            "workers": worker_count,
            "units": len(stage_units),
            "skipped_blank_answers": skipped_blank,
        }
    )
    return stage_summary


def main(argv: Sequence[str] | None = None) -> int:
    # Load .env before any configuration is read (idempotent, never overrides
    # an already-exported shell variable): without this, a value set only in
    # .env (e.g. SOCIONICS_SIGNAL_MODEL) was silently ignored, because the
    # provider adapters' own `from_env` only loads .env much later (or, under
    # --fake, never) -- see config.load_local_env.
    config.load_local_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", choices=STAGES, help="which stage to run")
    parser.add_argument(
        "--fake", action="store_true",
        help="use the deterministic labeler/paraphraser instead of a provider call (offline smoke run)",
    )
    args = parser.parse_args(argv)

    calibration_dir = config.calibration_dir()
    summary = run_stage(args.stage, calibration_dir=calibration_dir, fake=args.fake)
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
