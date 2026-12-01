#!/usr/bin/env python3
"""Smoke test for the review panel: one round-0 call per configured slot.

Builds a tiny synthetic panel document with the real document/render code,
makes one round-0 call per slot whose API key is set, and prints vendor,
model, valid/abstained (with error code), whether a repair was needed and the
latency. Nothing is stored. Exits non-zero when fewer than 2 slots validate.

Live mode calls the providers and needs the owner's approval; ``--fake`` uses
scripted offline panelists. See ``.trellis/tasks/11-27-review-panel/design.md``.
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

from socionics_agent.context import document, render  # noqa: E402
from socionics_agent.report.panel.client import PanelistAbstained, PanelistClient  # noqa: E402
from socionics_agent.report.panel.fake import ABSTAIN, FakePanelist  # noqa: E402
from socionics_agent.report.panel.protocol import ROUND0_SYSTEM  # noqa: E402
from socionics_agent.report.panel.schemas import round0_schema, validate_round0  # noqa: E402
from socionics_agent.report.panel.slots import panel_slots  # noqa: E402

SUBJECT_KEY = "run_smoke_synthetic"
TURNS = (
    ("最近工作上有什么让你印象深的事？", "项目临时改了方向，我先把新的计划写下来，再一项项排优先级。"),
    ("同事有分歧的时候你怎么办？", "我会先听完每个人的想法，再说出我觉得最可行的那一个。"),
)


def synthetic_document() -> document.SubjectDocument:
    segments = tuple(
        document.Segment.create(
            subject_key=SUBJECT_KEY, order=order, role="user_turn", text=answer,
            anchors={"turn_id": f"t{order}"},
            meta={"turn_kind": "narrative", "turn_sequence": order, "question_text": question},
        )
        for order, (question, answer) in enumerate(TURNS)
    )
    return document.SubjectDocument(
        schema_version=document.SCHEMA_VERSION, subject_key=SUBJECT_KEY, source_kind="interview",
        provenance=document.Provenance(
            question_bank_version="core_24q.v1", theory_metadata_digest="smoke", probe_bank_digest=None,
            render_version=document.RENDER_VERSION,
        ),
        segments=segments, labels={},
    )


def _fake_panelists() -> list:
    output = {
        "top3": [{"type": "LII", "probability": 0.5}, {"type": "ILE", "probability": 0.3}, {"type": "LSI", "probability": 0.1}],
        "reasons": [{"type": "LII", "claim_zh": "先写计划再行动", "quotes": [TURNS[0][1]]}],
        "notes_zh": "",
    }
    return [
        FakePanelist("gpt", "fake-gpt", [output]),
        FakePanelist("claude", "fake-claude", [output]),
        FakePanelist("gemini", "fake-gemini", [ABSTAIN]),
    ]


def run_smoke(panelists: list) -> list[dict]:
    text = render.render_panel(synthetic_document(), budget_chars=4000).text
    user = f"文档如下：\n\n{text}"
    rows = []
    for panelist in panelists:
        slot = getattr(panelist, "slot", panelist)
        row = {"vendor": slot.vendor, "model": slot.model, "valid": False, "error_code": None, "repaired": False, "elapsed_ms": 0, "detail": ""}
        try:
            result = panelist.call(ROUND0_SYSTEM, user, round0_schema(), "panel_round0", semantic_validator=validate_round0)
            row.update(valid=True, repaired=result.repaired, elapsed_ms=result.elapsed_ms)
        except PanelistAbstained as exc:
            row["error_code"] = exc.error_code
            # Provider/validation detail for diagnosis; truncated, and never carries keys (not in the message).
            row["detail"] = (exc.detail or "")[:200]
        rows.append(row)
    return rows


def main(argv: list[str] | None = None, *, panelists: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fake", action="store_true", help="use scripted offline panelists (no network)")
    args = parser.parse_args(argv)
    if panelists is None:
        if not args.fake:
            # Like every CLI subcommand: read the local .env without overriding exported variables.
            from socionics_agent import config

            config.load_local_env()
        panelists = _fake_panelists() if args.fake else [PanelistClient(slot) for slot in panel_slots()]
    if not panelists:
        print("no panel slot has an API key set", file=sys.stderr)
        return 2
    rows = run_smoke(panelists)
    for row in rows:
        status = "valid" if row["valid"] else f"abstained ({row['error_code']})"
        print(f"{row['vendor']:<7} {row['model']:<22} {status:<32} repaired={row['repaired']} {row['elapsed_ms']} ms")
        if row["detail"]:
            print(f"        detail: {row['detail']}")
    valid = sum(1 for row in rows if row["valid"])
    print(f"{valid}/{len(rows)} slots validated")
    return 0 if valid >= 2 else 1


if __name__ == "__main__":
    sys.exit(main())
