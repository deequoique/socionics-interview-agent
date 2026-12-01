"""Print the probe bank's coverage report (per-element and per-contrast-key counts).

Thin CLI wrapper: ``load_probe_bank()`` then print ``coverage_report()``.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from pathlib import Path

from socionics_agent.probe_bank import DEFAULT_PROBE_BANK_PATH, load_probe_bank


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=DEFAULT_PROBE_BANK_PATH)
    args = parser.parse_args()
    bank = load_probe_bank(args.path, expected_digest=None)
    report = bank.coverage_report()
    print(report.render())
    if report.under_covered_elements or report.under_covered_contrasts:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
