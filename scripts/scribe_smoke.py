#!/usr/bin/env python3
"""Smoke test for the report scribe: one scribe run on a synthetic verdict.

Prints each MCP tool call (name, arguments, returned passage IDs, latency),
whether the validated output came back, and the total latency. Nothing is
stored. Live mode calls a provider and needs the owner's approval; ``--fake``
drives the real MCP server with a scripted model. See
``.trellis/tasks/11-27-report-scribe/design.md``.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent.report.reasons import Quote, Reason  # noqa: E402
from socionics_agent.report.sampling import Verdict  # noqa: E402
from socionics_agent.report.scribe import FakeScribe, LiveScribe, build_scribe_input  # noqa: E402


def synthetic_input() -> dict:
    reasons = (
        Reason("先写计划再行动，偏好把想法结构化", (Quote("我先把新的计划写下来，再一项项排优先级。", None),)),
        Reason("倾向先听完各方想法再提出可行方案", (Quote("我会先听完每个人的想法。", None),)),
    )
    return build_scribe_input(Verdict(kind="judged", type_code="ILE", share=0.6), reasons)


def main(argv: list[str] | None = None, *, scribe=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fake", action="store_true", help="scripted offline model (still uses the real MCP server)")
    args = parser.parse_args(argv)
    if scribe is None:
        if not args.fake:
            from socionics_agent import config

            config.load_local_env()
        scribe = FakeScribe() if args.fake else LiveScribe()
    result = scribe.run(synthetic_input())
    print(f"status={result.status} reason={result.reason} vendor={result.vendor} model={result.model}")
    for call in result.tool_calls:
        print(f"  {call['name']} {call['arguments']} -> {call['passage_ids']} ({call['elapsed_ms']} ms)")
    if result.output is not None:
        for item in result.output["theory_basis"]:
            print(f"  claim: {item['claim_zh']} {item['passage_ids']}")
    for dropped in result.dropped_checked_claims:
        print(f"  dropped checked_claim: {dropped['reason']} {dropped['item']}")
    print(f"total {result.elapsed_ms} ms; citations validated: {result.status == 'ok'}")
    return 0 if result.status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
