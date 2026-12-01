#!/usr/bin/env python3
"""Extract element observations from the labelled 24Q calibration corpus.

One provider call per chunk of answers (PRD R9, ``09-20-bayes-24q-calibration``):
every answer is tagged with the question's ``primary_elements`` from the
theory-metadata sidecar and sent in a request; the response is one
``element``/``attitude``/``dimension_marker``/``evidence_span``/``confidence``
observation per answer that clearly expresses one, verified verbatim against
that answer's own text. The request shape, chunking-with-timeout-halving, and
verbatim-span validation live in
``socionics_agent.calibration.questionnaire_observations`` (moved there in
``09-26-questionnaire-import`` R1 so the product's live questionnaire-import
step can reuse them); this script keeps only its own per-respondent
caching, failure logging, and CLI/concurrency plumbing.

Results are cached per respondent under
``${SOCIONICS_CALIBRATION_DIR:-data/calibration}/24q/<respondent_id>.json``
(git-ignored, private -- see ``data/calibration/`` in ``.gitignore``; these
files carry verbatim evidence spans from respondent free text). Re-running
this script skips any respondent that already has a cache file.

A respondent's answers are split into chunks of at most
``SOCIONICS_CORPUS_CHUNK_ANSWERS`` answers (default 8) -- one provider call
per chunk, merged back together -- so a single request stays small enough to
avoid timing out; a chunk that still times out is halved and retried once
per level, down to a single answer, before the respondent is counted as
failed. Up to ``SOCIONICS_CORPUS_WORKERS`` respondents (default 2) are
processed concurrently. One line per respondent is printed to stderr as it
completes or fails; a failure also appends to
``<calibration_dir>/24q/_failures.jsonl`` (id/code/exception class/elapsed/
chunk sizes -- never respondent text).
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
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
from socionics_agent.calibration.corpus import (  # noqa: E402
    NormalizedRecord,
    load_partitions,
)
from socionics_agent.calibration.questionnaire_observations import (  # noqa: E402
    CORPUS_OBSERVATION_CONTRACT_VERSION,
    CORPUS_OBSERVATION_JSON_SCHEMA,
    DeterministicCorpusObservationExtractor,
    ProviderCorpusObservationExtractor,
    build_extraction_request,
    extract_tagged_observations,
)
from socionics_agent.errors import SchemaError  # noqa: E402
from socionics_agent.theory_metadata import TheoryMetadataRegistry, load_theory_metadata  # noqa: E402

__all__ = [
    "CORPUS_OBSERVATION_CONTRACT_VERSION",
    "CORPUS_OBSERVATION_JSON_SCHEMA",
    "DeterministicCorpusObservationExtractor",
    "ProviderCorpusObservationExtractor",
    "build_extraction_request",
    "cache_path",
    "extract_respondent_observations",
    "load_cached",
    "main",
    "run_extraction",
    "save_cache",
]


def extract_respondent_observations(
    extractor: Any,
    record: NormalizedRecord,
    metadata: TheoryMetadataRegistry,
    *,
    chunk_answers: int | None = None,
    chunk_sizes: list[int] | None = None,
) -> dict[str, Any]:
    """Extract observations for ``record``, chunked, and verify every span verbatim.

    A thin, corpus-specific wrapper around
    ``calibration.questionnaire_observations.extract_tagged_observations``:
    builds this record's ``(question_id, primary_elements, text)`` tuples
    from the theory-metadata sidecar, then packages the result as a
    cache-ready payload (``respondent_id``, ``reference_label``,
    ``quality_status``, ``observations``, ``dropped_non_verbatim``).
    """

    answers = [
        (answer.question_id, metadata.question(answer.question_id).primary_elements, answer.text)
        for answer in record.answers
    ]
    kept, dropped_non_verbatim = extract_tagged_observations(
        extractor, record.respondent_id, answers, chunk_answers=chunk_answers, chunk_sizes=chunk_sizes,
    )
    return {
        "respondent_id": record.respondent_id,
        "reference_label": record.reference_label,
        "quality_status": record.quality_status,
        "observations": kept,
        "dropped_non_verbatim": dropped_non_verbatim,
    }


def cache_path(calibration_dir: str | Path, respondent_id: str) -> Path:
    return Path(calibration_dir) / "24q" / f"{respondent_id}.json"


def load_cached(calibration_dir: str | Path, respondent_id: str) -> Mapping[str, Any] | None:
    path = cache_path(calibration_dir, respondent_id)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_cache(calibration_dir: str | Path, payload: Mapping[str, Any]) -> Path:
    """Write ``payload`` under its respondent's cache path.

    Writes to a per-respondent temp file first, then renames into place
    (``os.replace``, atomic on the same filesystem) so a worker-pool run
    (``SOCIONICS_CORPUS_WORKERS`` > 1) never leaves a half-written cache
    file visible to ``load_cached``.
    """

    path = cache_path(calibration_dir, payload["respondent_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8",
    )
    os.replace(tmp_path, path)
    return path


def _append_failure_log(calibration_dir: str | Path, outcome: Mapping[str, Any]) -> Path:
    """Append one failure entry to ``<calibration_dir>/24q/_failures.jsonl``.

    Never respondent text: only the respondent id, a safe failure code, the
    (possibly wrapped) exception's class name, elapsed seconds, and the
    chunk sizes attempted.
    """

    path = Path(calibration_dir) / "24q" / "_failures.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "respondent_id": outcome["respondent_id"],
        "code": outcome.get("code"),
        "exception_class": outcome.get("exception_class"),
        "elapsed_seconds": round(outcome["elapsed_seconds"], 1),
        "chunk_sizes": list(outcome.get("chunk_sizes", ())),
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    return path


def _process_one_respondent(
    extractor: Any,
    record: NormalizedRecord,
    metadata: TheoryMetadataRegistry,
    *,
    calibration_dir: str | Path,
    chunk_answers: int,
) -> dict[str, Any]:
    """Extract, verify, and cache one respondent; never raises.

    Returns a small diagnostics dict -- respondent id, ``ok``, elapsed
    seconds, and either observation/dropped counts or a safe failure code
    and exception class -- used for the progress line and, on failure, the
    failure log. Never includes respondent text.
    """

    started = time.monotonic()
    chunk_sizes: list[int] = []
    try:
        result = extract_respondent_observations(
            extractor, record, metadata, chunk_answers=chunk_answers, chunk_sizes=chunk_sizes,
        )
    except (AdapterError, SchemaError) as exc:
        elapsed = time.monotonic() - started
        code = getattr(exc, "code", None) or "corpus_extraction_failed"
        cause = exc.__cause__
        exception_class = type(cause).__name__ if cause is not None else type(exc).__name__
        return {
            "respondent_id": record.respondent_id,
            "ok": False,
            "elapsed_seconds": elapsed,
            "code": code,
            "exception_class": exception_class,
            "chunk_sizes": tuple(chunk_sizes),
        }
    elapsed = time.monotonic() - started
    save_cache(calibration_dir, result)
    return {
        "respondent_id": record.respondent_id,
        "ok": True,
        "elapsed_seconds": elapsed,
        "observations": len(result["observations"]),
        "dropped": result["dropped_non_verbatim"],
        "chunk_sizes": tuple(chunk_sizes),
    }


def run_extraction(
    extractor: Any,
    records: Sequence[NormalizedRecord],
    metadata: TheoryMetadataRegistry,
    *,
    calibration_dir: str | Path,
    chunk_answers: int | None = None,
    workers: int | None = None,
    stream: Any = None,
) -> dict[str, Any]:
    """Extract, verify, and cache every not-yet-cached respondent in ``records``.

    Runs up to ``workers`` respondents concurrently (default
    ``config.corpus_workers()``; a single shared ``extractor`` instance, the
    same way a real provider client is shared across threads). Prints one
    line per respondent to ``stream`` (default ``sys.stderr``) as it
    completes or fails -- ordered by completion, not submission, under
    concurrency -- and appends a failure to
    ``<calibration_dir>/24q/_failures.jsonl``. Returns
    ``{"total", "processed", "skipped_cached", "failed"}``.
    """

    out = stream if stream is not None else sys.stderr
    chunk_size = chunk_answers if chunk_answers is not None else config.corpus_chunk_answers()
    worker_count = workers if workers is not None else config.corpus_workers()

    pending: list[NormalizedRecord] = []
    skipped_cached = 0
    for record in records:
        if load_cached(calibration_dir, record.respondent_id) is not None:
            skipped_cached += 1
        else:
            pending.append(record)

    total = len(records)
    processed = 0
    failed = 0
    completed = 0

    def _run(record: NormalizedRecord) -> dict[str, Any]:
        return _process_one_respondent(
            extractor, record, metadata, calibration_dir=calibration_dir, chunk_answers=chunk_size,
        )

    with ThreadPoolExecutor(max_workers=max(1, worker_count)) as pool:
        futures = {pool.submit(_run, record): record for record in pending}
        for future in as_completed(futures):
            completed += 1
            outcome = future.result()
            position = skipped_cached + completed
            if outcome["ok"]:
                processed += 1
                print(
                    f"[24q] {position}/{total} {outcome['respondent_id']} ok "
                    f"{outcome['elapsed_seconds']:.1f}s obs={outcome['observations']} "
                    f"dropped={outcome['dropped']}",
                    file=out,
                )
            else:
                failed += 1
                _append_failure_log(calibration_dir, outcome)
                print(
                    f"[24q] {position}/{total} {outcome['respondent_id']} FAIL "
                    f"{outcome['elapsed_seconds']:.1f}s {outcome.get('code')} {outcome.get('exception_class')}",
                    file=out,
                )

    return {
        "total": total,
        "processed": processed,
        "skipped_cached": skipped_cached,
        "failed": failed,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--partition", choices=("development", "frozen", "all"), default="development",
        help="which corpus partition to extract from (default: development)",
    )
    parser.add_argument("--limit", type=int, default=None, help="extract at most this many respondents")
    parser.add_argument(
        "--calibration-dir", type=Path, default=None,
        help="override the calibration directory (default: SOCIONICS_CALIBRATION_DIR or data/calibration)",
    )
    parser.add_argument("--model", default=None, help="override the extraction model")
    args = parser.parse_args(argv)

    calibration_dir = args.calibration_dir if args.calibration_dir is not None else config.calibration_dir()
    partitions = load_partitions()
    if args.partition == "all":
        records: tuple[NormalizedRecord, ...] = partitions["development"] + partitions["frozen"]
    else:
        records = partitions[args.partition]
    if args.limit is not None:
        records = records[: args.limit]

    metadata = load_theory_metadata()
    extractor = ProviderCorpusObservationExtractor.from_env(model=args.model)

    chunk_answers = config.corpus_chunk_answers()
    workers = config.corpus_workers()
    effort = (
        extractor.reasoning_effort if extractor.reasoning_effort is not None
        else config.reasoning_effort("observation")
    )
    timeout = config.timeout_seconds()
    print(
        f"[24q] model={extractor.model} effort={effort} timeout={timeout:.0f}s "
        f"chunk_answers={chunk_answers} workers={workers}",
        file=sys.stderr,
    )

    summary = run_extraction(
        extractor, records, metadata,
        calibration_dir=calibration_dir, chunk_answers=chunk_answers, workers=workers,
    )

    print(
        json.dumps(
            {
                "partition": args.partition,
                "calibration_dir": str(calibration_dir),
                **summary,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
