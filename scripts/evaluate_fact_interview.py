#!/usr/bin/env python3
"""Run the independent, local fact-interview evaluation."""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
import json
from pathlib import Path
import sys
import tempfile

if __package__ in {None, ""}:  # Allow ``python scripts/evaluate_fact_interview.py``.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from socionics_agent.interview_evaluation import (  # noqa: E402
    EvaluationInputError,
    evaluate_records,
    load_evaluation_records,
    synthetic_fixture,
    write_evaluation_report,
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate fact accuracy, inference stability, and expression contracts locally."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--input", type=Path, help="JSON evaluation records (or explicit .jsonl).")
    source.add_argument(
        "--fixture",
        choices=("synthetic",),
        help="Use a built-in no-network fixture marked synthetic.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Report path. Without it, a temporary JSON path is created.",
    )
    return parser


def _temporary_output_path() -> Path:
    descriptor, name = tempfile.mkstemp(prefix="fact-interview-evaluation-", suffix=".json")
    # The report writer will replace this path atomically.  Closing here keeps
    # the descriptor from being inherited while preserving the user-visible
    # temporary path for the command result.
    import os

    os.close(descriptor)
    return Path(name)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.input is not None:
            value = load_evaluation_records(args.input)
        else:
            value = synthetic_fixture()
        report = evaluate_records(value)
        output = args.output or _temporary_output_path()
        written = write_evaluation_report(output, report)
    except (EvaluationInputError, OSError, TypeError, ValueError) as exc:
        print(f"evaluation_error: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    print(f"report_path: {written}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
