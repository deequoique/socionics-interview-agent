#!/usr/bin/env python3
"""Compare the intent router with and without dynamic few-shot examples.

Runs every case of ``data/fewshot/route_eval.v1.jsonl`` through two
``ProviderConversationPolicy`` instances on one client: zero-shot
(``examples=None``, the pre-few-shot product) and few-shot (the shipped bank).
Outputs hold aggregates and misclassified case ids only, never case text.

Live mode builds the client from the environment and calls the provider; it
needs the owner's approval. ``--fake`` uses a scripted offline client.
See ``.trellis/tasks/11-27-route-fewshot/design.md``.
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent.interview.conversation_provider import ProviderConversationPolicy  # noqa: E402
from socionics_agent.interview.route_examples import (  # noqa: E402
    DEFAULT_EVAL_PATH, RouteExample, load_records, RouteExampleBank,
)

ARMS = ("zero_shot", "few_shot")


class _Progress:
    topic = None
    recent_candidate_id = None

    def __init__(self, requested_field: str | None, presented: bool) -> None:
        self.requested_field = requested_field
        self.confirmation = object() if presented else None

    @staticmethod
    def to_dict() -> dict[str, Any]:
        return {"draft": None}


class _Context:
    @staticmethod
    def to_dict() -> dict[str, Any]:
        return {}


class _Facts:
    def __init__(self, recent_facts: list[dict[str, Any]]) -> None:
        # Context lists newest first; the ledger stores oldest first.
        self._items = [
            SimpleNamespace(fact=SimpleNamespace(**{k: v for k, v in fact.items() if k != "index"}))
            for fact in reversed(recent_facts)
        ]

    def active_facts(self) -> list[Any]:
        return list(self._items)


def build_state(case: RouteExample) -> Any:
    ctx = case.context
    return SimpleNamespace(
        turns=(), progress=_Progress(ctx["requested_field"], ctx["has_presented_target"]),
        conversation_context=_Context(), confirmed_facts=_Facts(ctx["recent_facts"]),
        status="awaiting_final_review" if ctx["in_final_review"] else "awaiting_narrative",
    )


class FakeClient:
    """Offline scripted client: the oracle route, except the zero-shot arm
    (no ``examples`` in the request) answers ``conversation`` for every 5th case."""

    def __init__(self, cases: tuple[RouteExample, ...]) -> None:
        self._by_text = {case.user_text: (index, case) for index, case in enumerate(cases)}

    def conversation(self, request: dict[str, Any]) -> dict[str, Any]:
        index, case = self._by_text[request["user_text"]]
        if "examples" not in request and index % 5 == 0 and case.kind != "conversation":
            return {"kind": "conversation", "new_event": False, "correction_field": None,
                    "correction_value": None, "factual_text": None, "conversation_text": None,
                    "target_index": None}
        return dict(case.route)


def run_arm(policy: ProviderConversationPolicy, cases: tuple[RouteExample, ...]) -> dict[str, Any]:
    outcomes, latencies = [], []
    for case in cases:
        started = time.perf_counter()
        predicted, error = None, None
        try:
            route = policy.route(case.user_text, build_state(case))
            predicted = asdict(route)
        except Exception as exc:  # invalid output or provider failure scores as wrong
            error = type(exc).__name__
        latencies.append(time.perf_counter() - started)
        outcomes.append({"id": case.id, "kind": case.kind, "predicted": predicted, "error": error,
                         "kind_ok": predicted is not None and predicted["kind"] == case.kind,
                         "exact_ok": predicted == case.route})
    return {"outcomes": outcomes, "latencies": latencies}


def summarise(cases: tuple[RouteExample, ...], raw: dict[str, Any]) -> dict[str, Any]:
    outcomes = raw["outcomes"]
    kinds = sorted({case.kind for case in cases})
    per_kind: dict[str, dict[str, Any]] = {}
    confusion: dict[str, Counter] = defaultdict(Counter)
    for item in outcomes:
        confusion[item["kind"]][item["predicted"]["kind"] if item["predicted"] else "invalid"] += 1
    for kind in kinds:
        rows = [o for o in outcomes if o["kind"] == kind]
        per_kind[kind] = {"cases": len(rows), "kind_accuracy": sum(o["kind_ok"] for o in rows) / len(rows)}
    total = len(outcomes)
    return {
        "cases": total, "calls": total,
        "kind_accuracy": sum(o["kind_ok"] for o in outcomes) / total,
        "exact_route_accuracy": sum(o["exact_ok"] for o in outcomes) / total,
        "mean_latency_seconds": sum(raw["latencies"]) / total,
        "invalid_outputs": dict(Counter(o["error"] for o in outcomes if o["error"])),
        "per_kind": per_kind,
        "confusion": {kind: dict(sorted(row.items())) for kind, row in sorted(confusion.items())},
        "misclassified_ids": [o["id"] for o in outcomes if not o["kind_ok"]],
    }


def render_markdown(report: dict[str, Any]) -> str:
    lines = ["# Route few-shot evaluation (v1)", "",
             f"Mode: {report['mode']}; model: {report.get('model', 'unknown')}; cases: {report['cases']}", "",
             "| Arm | Kind accuracy | Exact-route accuracy | Mean latency (s) | Calls | Invalid |",
             "|---|---|---|---|---|---|"]
    for arm in ARMS:
        r = report[arm]
        lines.append(f"| {arm} | {r['kind_accuracy']:.3f} | {r['exact_route_accuracy']:.3f} | "
                     f"{r['mean_latency_seconds']:.3f} | {r['calls']} | {sum(r['invalid_outputs'].values())} |")
    lines += ["", "## Per-kind accuracy", "", "| Kind | Zero-shot | Few-shot |", "|---|---|---|"]
    for kind in report[ARMS[0]]["per_kind"]:
        lines.append(f"| {kind} | {report['zero_shot']['per_kind'][kind]['kind_accuracy']:.3f} | "
                     f"{report['few_shot']['per_kind'][kind]['kind_accuracy']:.3f} |")
    for arm in ARMS:
        lines += ["", f"## Confusion ({arm}; rows expected, columns predicted)", ""]
        for kind, row in report[arm]["confusion"].items():
            lines.append(f"- {kind}: " + ", ".join(f"{k}={v}" for k, v in row.items()))
        lines += ["", f"Misclassified ids ({arm}): " + (", ".join(report[arm]["misclassified_ids"]) or "none")]
    return "\n".join(lines) + "\n"


def build_report(cases: tuple[RouteExample, ...], client: Any, model: str, mode: str) -> dict[str, Any]:
    zero = ProviderConversationPolicy(client, model=model, examples=None)
    few = ProviderConversationPolicy(client, model=model, examples=RouteExampleBank.load())
    return {"mode": mode, "model": model, "cases": len(cases),
            "zero_shot": summarise(cases, run_arm(zero, cases)),
            "few_shot": summarise(cases, run_arm(few, cases))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fake", action="store_true", help="offline scripted client (no provider calls)")
    parser.add_argument("--limit", type=int, default=None, help="evaluate only the first N cases")
    parser.add_argument("--out", type=Path, default=_REPO_ROOT / "docs" / "results")
    args = parser.parse_args(argv)
    cases = load_records(DEFAULT_EVAL_PATH)
    if args.limit is not None:
        cases = cases[: args.limit]
    if args.fake:
        client, model = FakeClient(cases), "fake"
    else:
        from socionics_agent.interview.extractor import ProviderFactExtractor
        extractor = ProviderFactExtractor.from_env()
        client, model = extractor.client, extractor.model
    report = build_report(cases, client, model, "fake" if args.fake else "live")
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "route-fewshot.v1.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (args.out / "route-fewshot.v1.md").write_text(render_markdown(report), encoding="utf-8")
    print(f"wrote {args.out}/route-fewshot.v1.{{json,md}}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
