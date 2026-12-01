#!/usr/bin/env python3
"""Element-signal labeler reliability report (``10-06-element-signal-labeler``
PRD R8, AC9).

Thin I/O over ``socionics_agent.calibration.signal_reliability_report``: reads
every cached run under the loaded rubric's ``base`` and perturbation
variants (``signal_cache``), the pilot/perturb selection manifests, and the
failure log, then writes ``<calibration_dir>/reports/<UTC timestamp>-element-
signal-reliability.{json,md}``. All statistics live in the pure aggregation
module; this script contains no business logic beyond assembling its inputs.

``scope`` is ``pilot`` (overview/per-question restricted to the pilot
manifest's respondents) or ``full`` (every cached ``base`` run). The
perturbation section is independent of ``scope`` and is included whenever any
perturbation variant has cached runs for the perturb-manifest units.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent import config  # noqa: E402
from socionics_agent.calibration import signal_cache  # noqa: E402
from socionics_agent.calibration.signal_labeling import SIGNAL_LABELING_CONTRACT_VERSION  # noqa: E402
from socionics_agent.calibration.signal_reliability_report import (  # noqa: E402
    RubricDigestMismatch,
    build_report,
    render_markdown,
)
from socionics_agent.calibration.signal_rubric import DEFAULT_RUBRIC_PATH, load_rubric  # noqa: E402

__all__ = ["main", "run_report"]

_SCOPES = ("pilot", "full")


def _load_failures(calibration_dir: str | Path) -> list[dict[str, Any]]:
    path = signal_cache.failures_path(calibration_dir)
    if not path.exists():
        return []
    entries: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            entries.append(json.loads(line))
    return entries


def run_report(
    scope: str,
    *,
    calibration_dir: str | Path,
    rubric_path: str | Path = DEFAULT_RUBRIC_PATH,
) -> tuple[dict[str, Any], str]:
    """Assemble and build the report; returns ``(json_report, markdown)``.

    Raises :class:`RubricDigestMismatch` (AC4/AC9) and
    :class:`ValueError` (``scope="pilot"`` with no pilot manifest cached yet)
    rather than printing -- ``main`` owns turning those into a clear,
    text-free stderr message and a non-zero exit.
    """

    if scope not in _SCOPES:
        raise ValueError(f"unknown scope: {scope!r}; expected one of {_SCOPES}")

    rubric = load_rubric(rubric_path)

    scope_respondent_ids: list[str] | None = None
    if scope == "pilot":
        manifest = signal_cache.load_manifest(calibration_dir, "pilot")
        if manifest is None:
            raise ValueError(
                "no pilot selection manifest cached yet -- run `label_element_signals.py pilot` first"
            )
        scope_respondent_ids = list(manifest["respondent_ids"])

    base_runs = list(signal_cache.iter_runs(calibration_dir, rubric.version, "base"))

    perturb_runs = {
        variant: list(signal_cache.iter_runs(calibration_dir, rubric.version, variant))
        for variant in signal_cache.VARIANTS
        if variant != "base"
    }
    perturb_manifest = signal_cache.load_manifest(calibration_dir, "perturb")
    perturb_manifest_keys = (
        [(item["respondent_id"], item["question_id"]) for item in perturb_manifest["units"]]
        if perturb_manifest is not None
        else None
    )

    failures = _load_failures(calibration_dir)
    generated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    report = build_report(
        contract_version=SIGNAL_LABELING_CONTRACT_VERSION,
        rubric_version=rubric.version,
        rubric_digest=rubric.digest,
        scope=scope,
        base_runs=base_runs,
        scope_respondent_ids=scope_respondent_ids,
        perturb_runs=perturb_runs,
        perturb_manifest_keys=perturb_manifest_keys,
        failures=failures,
        generated_at=generated_at,
    )
    markdown = render_markdown(report)
    return report, markdown


def main(argv: Sequence[str] | None = None) -> int:
    # Load .env before any configuration is read (idempotent, never overrides
    # an already-exported shell variable) -- this script never makes a
    # provider call itself, so without this, a value set only in .env (e.g.
    # SOCIONICS_CALIBRATION_DIR) would never be picked up at all. See
    # config.load_local_env.
    config.load_local_env()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scope", choices=_SCOPES, help="pilot (manifest respondents only) or full (every base run)")
    args = parser.parse_args(argv)

    calibration_dir = config.calibration_dir()
    try:
        report, markdown = run_report(args.scope, calibration_dir=calibration_dir)
    except RubricDigestMismatch as exc:
        print(f"[element-signal-reliability] error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"[element-signal-reliability] error: {exc}", file=sys.stderr)
        return 1

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    reports_dir = Path(calibration_dir) / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    json_path = reports_dir / f"{timestamp}-element-signal-reliability.json"
    markdown_path = json_path.with_suffix(".md")

    json_path.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    markdown_path.write_text(markdown, encoding="utf-8")

    print(json.dumps({"json_report": str(json_path), "markdown_report": str(markdown_path)}, ensure_ascii=False))
    print(f"verdict: {report['reliability_verdict']}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
