#!/usr/bin/env python3
"""Panel ablation on the 24Q corpus (task 11-27-panel-ablation-eval).

Runs the single-model vote and the review panel on the same documents, twice,
and writes aggregate-only results (``panel-ablation.v2.json`` and ``.md``).
Raw per-respondent outputs stay under ``<SOCIONICS_CALIBRATION_DIR>/panel-ablation``.
Re-running resumes without repeating completed calls.

Live mode calls real providers and needs the owner's approval; ``--fake`` uses
synthetic records and scripted fakes (cache in a temporary directory).
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from datetime import date
import json
from pathlib import Path
import sys
import tempfile

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent import config  # noqa: E402
from socionics_agent.calibration import panel_ablation as ablation  # noqa: E402
from socionics_agent.calibration import panel_ablation_fakes as fakes  # noqa: E402
from socionics_agent.context.build_questionnaire import load_question_bank  # noqa: E402
from socionics_agent.theory_metadata import load_theory_metadata  # noqa: E402

DEFAULT_OUT = _REPO_ROOT / "docs" / "results"


def _log(message: str) -> None:
    print(message, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--subset", choices=("frozen", "all"), default="frozen")
    parser.add_argument("--runs", type=int, default=2, help="independent runs (stability needs at least 2)")
    parser.add_argument("--workers", type=int, default=2, help="documents processed in parallel (panel concurrency)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--fake", action="store_true", help="synthetic records and fakes; no network, no corpus")
    args = parser.parse_args(argv)
    if args.runs < 1 or args.workers < 1:
        parser.error("--runs and --workers must be positive")

    metadata, bank = load_theory_metadata(), load_question_bank()
    run_names = [f"run-{i + 1}" for i in range(args.runs)]
    min_share = config.report_min_share()
    budget = config.context_budget_chars()
    temp = None
    if args.fake:
        records = fakes.synthetic_records(6)
        labels = fakes.synthetic_labels(records)
        typer_factory, panelists_factory = fakes.FakeTyper, fakes.fake_panelists
        temp = tempfile.TemporaryDirectory()
        cache_root = Path(temp.name)
        subset = "synthetic"
    else:
        config.load_local_env()
        from socionics_agent.report.document_typer import ProviderDocumentTyper
        from socionics_agent.report.panel.client import PanelistClient
        from socionics_agent.report.panel.slots import panel_slots

        panelists = [PanelistClient(slot) for slot in panel_slots()]
        if len(panelists) < 2:
            print("fewer than two panel slots have an API key set", file=sys.stderr)
            return 2
        typer = ProviderDocumentTyper.from_env()
        typer_factory = lambda run, rid: typer  # noqa: E731 - clients are shared across documents
        panelists_factory = lambda run, rid: panelists  # noqa: E731
        records, labels = ablation.load_real_corpus(args.subset)
        cache_root = config.calibration_dir() / "panel-ablation"
        subset = args.subset

    documents = ablation.build_documents(records, metadata=metadata, bank=bank, budget_chars=budget)
    _log(f"{len(documents)} documents, runs {run_names}")
    counts = ablation.run_ablation(
        documents, cache_root=cache_root, run_names=run_names, typer_factory=typer_factory,
        panelists_factory=panelists_factory, workers=args.workers, log=_log,
    )
    _log(f"finished: {counts}")
    result = ablation.aggregate(
        documents, labels, cache_root=cache_root, run_names=run_names, min_share=min_share,
        subset=subset, generated_on=date.today().isoformat(),
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "panel-ablation.v2.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (args.out / "panel-ablation.v2.md").write_text(ablation.render_markdown(result), encoding="utf-8")
    if temp is not None:
        temp.cleanup()
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
