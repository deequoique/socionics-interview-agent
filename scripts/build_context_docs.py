#!/usr/bin/env python3
"""Build context documents for the 24Q calibration corpus (PRD R7, R8).

Reads the corpus partitions via ``socionics_agent.calibration.corpus``,
builds one :class:`~socionics_agent.context.document.SubjectDocument` per
respondent with :func:`~socionics_agent.context.build_questionnaire.from_normalized_record`,
and writes each under
``${SOCIONICS_CALIBRATION_DIR:-data/calibration}/context/<respondent_id>.json``
(git-ignored, private -- these files carry the respondent's own answer
text). Re-running the script overwrites existing files (unlike
``extract_24q_observations.py``'s cache, a context document is cheap and
deterministic to rebuild, so there is no need to skip already-built ones).

Only counts are ever printed; no respondent or answer text reaches stdout
unless ``--inspect <respondent_id>`` is given, which renders and prints
exactly that one respondent's document for local review.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent import config  # noqa: E402
from socionics_agent.calibration.corpus import NormalizedRecord, load_partitions  # noqa: E402
from socionics_agent.context.build_questionnaire import from_normalized_record, load_question_bank  # noqa: E402
from socionics_agent.context.document import SubjectDocument  # noqa: E402
from socionics_agent.context.render import render_full  # noqa: E402
from socionics_agent.errors import ValidationError  # noqa: E402
from socionics_agent.theory_metadata import load_theory_metadata  # noqa: E402


def document_cache_path(calibration_dir: str | Path, respondent_id: str) -> Path:
    return Path(calibration_dir) / "context" / f"{respondent_id}.json"


def write_document(calibration_dir: str | Path, document: SubjectDocument) -> Path:
    """Write ``document`` atomically (temp file + ``os.replace``) so a
    reader never observes a half-written file."""

    path = document_cache_path(calibration_dir, document.subject_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.{os.getpid()}.tmp")
    tmp_path.write_text(
        json.dumps(document.to_dict(), ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8",
    )
    os.replace(tmp_path, path)
    return path


def _find_record(records: Sequence[NormalizedRecord], respondent_id: str) -> NormalizedRecord | None:
    return next((record for record in records if record.respondent_id == respondent_id), None)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--partition", choices=("development", "frozen", "all"), default="development",
        help="which corpus partition to build from (default: development)",
    )
    parser.add_argument("--limit", type=int, default=None, help="build at most this many respondents")
    parser.add_argument("--label-policy", choices=("mask", "keep"), default="mask")
    parser.add_argument(
        "--inspect", default=None, metavar="RESPONDENT_ID",
        help="render and print exactly this respondent's document to stdout; never written or batch-processed",
    )
    args = parser.parse_args(argv)

    # Configuration (calibration directory, render budget) lives in
    # environment variables, not CLI flags -- set SOCIONICS_CALIBRATION_DIR /
    # SOCIONICS_CONTEXT_BUDGET_CHARS instead of overriding them per-invocation.
    calibration_dir = config.calibration_dir()
    budget_chars = config.context_budget_chars()

    partitions = load_partitions()
    metadata = load_theory_metadata()
    bank = load_question_bank()

    if args.inspect:
        all_records = partitions["development"] + partitions["frozen"] + partitions["excluded"]
        record = _find_record(all_records, args.inspect)
        if record is None:
            print(f"respondent not found: {args.inspect}", file=sys.stderr)
            return 1
        document = from_normalized_record(record, metadata=metadata, bank=bank)
        rendered = render_full(document, label_policy=args.label_policy, budget_chars=budget_chars)
        print(rendered.text)
        return 0

    if args.partition == "all":
        records: tuple[NormalizedRecord, ...] = partitions["development"] + partitions["frozen"]
    else:
        records = partitions[args.partition]
    if args.limit is not None:
        records = records[: args.limit]

    built = 0
    errors = 0
    for record in records:
        try:
            document = from_normalized_record(record, metadata=metadata, bank=bank)
            write_document(calibration_dir, document)
        except ValidationError:
            errors += 1
            continue
        built += 1

    print(
        json.dumps(
            {
                "partition": args.partition,
                "calibration_dir": str(calibration_dir),
                "considered": len(records),
                "built": built,
                "errors": errors,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
