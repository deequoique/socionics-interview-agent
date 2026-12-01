#!/usr/bin/env python3
"""Typing-evaluation harness: replays JSONL scenarios through the interview
coordinator and reports convergence/element metrics.

See ``.trellis/tasks/09-19-typing-evaluation/prd.md`` (R2, R3) and
``.trellis/tasks/09-19-element-evidence-typing/design.md`` SS6 for the turn
data flow this replays. This module never imports test-only fixtures (it
builds its own small full-coverage probe bank, mirroring but independent of
``tests/probe_bank_fixtures.py``) so it stays runnable outside the test tree.

Scenario schema (one JSON object per line of the input ``.jsonl`` file)::

    {
      "case_id": "clear_case",
      "reference_type": "ILI",              // optional
      "turns": ["用户叙述1...", ...],         // one per user turn
      "finish": true,                        // optional, default true
      "fixtures": {
        "observations": {                    // turn index (as a string) -> event spec
          "0": {"life_domain": "work", "elements": ["Ti", "Te"]}
        },
        "candidates": {                       // turn index (as a string) -> full override
          "0": { ...FACT_EXTRACTION_OUTPUT payload... }
        },
        "judgements": [                       // consumed in order; last spec repeats
          {"top1": "ILI", "top2": "LII", "top3": "EIE",
           "top1_score": 0.8, "top2_score": 0.5, "top3_score": 0.2}
        ]
      }
    }

Each ``elements`` entry may be an element code string (defaults filled in
matching ``tests/test_deferred_judge_planner.py``'s fixture shape) or a full
``{"element", "attitude", "dimension_marker", "evidence_span", "confidence"}``
mapping. Every referenced ``evidence_span`` must be a verbatim substring of
its turn's text (the acceptance path silently drops any span that is not).
"""

from __future__ import annotations

import os
# Evaluation data is Chinese; keep prompts/placeholders comparable with earlier runs.
# Run with SOCIONICS_LANGUAGE=en to evaluate the English path instead.
os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")

import argparse
from collections.abc import Mapping, Sequence
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from socionics_agent import model_a  # noqa: E402
from socionics_agent.adapters import AdapterError  # noqa: E402
from socionics_agent.interview.extractor import (  # noqa: E402
    DeterministicFactExtractor,
    DeterministicFactProvider,
    FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION,
)
from socionics_agent.interview.judge import DeterministicJudge  # noqa: E402
from socionics_agent.interview.orchestrator import InterviewCoordinator  # noqa: E402
from socionics_agent.interview_evaluation import (  # noqa: E402
    events_to_conclusion,
    events_to_gate_open,
    leader_reversals,
    margin_trajectory,
    probe_efficiency,
    shadow_agreement_at_1,
    shadow_entropy_trajectory,
    undecided_rate,
    write_evaluation_report,
)
from socionics_agent.probe_bank import ProbeBank  # noqa: E402

TYPING_EVALUATION_SCHEMA_VERSION = "typing-evaluation.v1"
_ELEMENTS_ORDER = ("Ti", "Te", "Fi", "Fe", "Ni", "Ne", "Si", "Se")


class ScenarioError(ValueError):
    """Raised for a malformed scenario file or record."""


# --------------------------------------------------------------------------
# Self-contained full-coverage probe bank (mirrors tests/probe_bank_fixtures.py
# so this script has no dependency on the tests package).
# --------------------------------------------------------------------------


def _probe_source() -> dict[str, Any]:
    return {
        "origin": "authored",
        "original_id": None,
        "original_lang": "zh",
        "original_text_en": None,
        "licence": "internal",
        "adapted": False,
    }


def _probe_review() -> dict[str, Any]:
    return {"status": "reviewed", "reviewer": "evaluate_typing", "notes": None}


def _element_probe_item(item_id: str, element: str, *, prompt_zh: str) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "role": "element_probe",
        "element": element,
        "contrast": None,
        "attitude_contrast": None,
        "dimension_contrast": None,
        "dimension_note": None,
        "prompt_zh": prompt_zh,
        "prompt_style": "situational_open",
        "expected_observations": {"markers": ["示例标记"]},
        "demands": [],
        "targets_relations": [],
        "source": _probe_source(),
        "review": _probe_review(),
    }


_LEADING_CREATIVE_DIMENSION = {"leading": "temporal_framing", "creative": "situational_adaptation"}


def _contrast_probe_item(item_id: str, element: str, position_a: str, position_b: str) -> dict[str, Any]:
    is_leading_creative = frozenset((position_a, position_b)) == frozenset(_LEADING_CREATIVE_DIMENSION)
    dimension_contrast = (
        {"a": _LEADING_CREATIVE_DIMENSION[position_a], "b": _LEADING_CREATIVE_DIMENSION[position_b]}
        if is_leading_creative
        else None
    )
    return {
        "item_id": item_id,
        "role": "contrast_probe",
        "element": element,
        "contrast": {"position_a": position_a, "position_b": position_b},
        "attitude_contrast": None if is_leading_creative else {"a": "acted_with", "b": "sought_from_others"},
        "dimension_contrast": dimension_contrast,
        "dimension_note": None,
        "prompt_zh": "遇到类似情况，你通常是自己决定还是找人商量？",
        "prompt_style": "situational_open",
        "expected_observations": {
            "a": {"attitude": "acted_with", "markers": ["示例标记a"]},
            "b": {"attitude": "sought_from_others", "markers": ["示例标记b"]},
        },
        "demands": [],
        "targets_relations": [],
        "source": _probe_source(),
        "review": _probe_review(),
    }


def build_full_coverage_probe_bank() -> ProbeBank:
    """A self-contained bank with every element and every contrast key covered."""

    from socionics_agent.probe_bank import CONTRAST_POSITION_PAIRS

    items = [
        _element_probe_item(f"elem_{element}_{n}", element, prompt_zh=f"最近有没有遇到类似的事{n}？")
        for element in _ELEMENTS_ORDER
        for n in (1, 2)
    ]
    items += [
        _contrast_probe_item(f"contrast_{element}_{position_a}_{position_b}", element, position_a, position_b)
        for element in _ELEMENTS_ORDER
        for position_a, position_b in CONTRAST_POSITION_PAIRS
    ]
    return ProbeBank.from_dict(
        {
            "registry_id": "evaluate-typing-probe-bank",
            "version": "evaluate-typing.v1",
            "status": "fixture",
            "language": "zh",
            "items": items,
        }
    )


# --------------------------------------------------------------------------
# Scenario -> deterministic fact-candidate payload
# --------------------------------------------------------------------------


def _event_observation_dict(index: int, item: Any) -> dict[str, Any]:
    if isinstance(item, str):
        return {
            "element": item,
            "attitude": "acted_with",
            "dimension_marker": "situational_adaptation",
            "evidence_span": f"证据{index}{item}",
            "confidence": 0.8,
        }
    if isinstance(item, Mapping):
        return dict(item)
    raise ScenarioError(f"observation entry must be a string or object: {item!r}")


def _event_payload(
    conversation_id: str, turn_id: str, index: int, *, life_domain: str, elements: Sequence[Any],
) -> dict[str, Any]:
    observations = [_event_observation_dict(index, item) for item in elements]
    return {
        "schema_version": FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION,
        "conversation_id": conversation_id,
        "extraction_version": "evaluate_typing.v1",
        "candidates": [
            {
                "candidate_id": f"cand-{index}",
                "candidate_kind": "event_fact",
                "fact": {
                    "event_id": f"event-{index}",
                    "situation": f"情境{index}",
                    "actual_action": f"行动{index}",
                    "decision_factors": ["因素"],
                    "outcome": f"结果{index}",
                    "source_turns": [turn_id],
                    "conversation_id": conversation_id,
                    "verification_status": "candidate",
                    "alternative_explanations": [],
                    "counterevidence": [],
                    "evidence_grade": "ungraded",
                    "raw_narrative": None,
                },
                "missing_fields": [],
                "conflict_hints": [],
                "field_confidence": [],
                "confirmation_questions": [],
                "extraction_confidence": 0.9,
                "auxiliary_signals": None,
                "life_domain": life_domain,
                "element_observations": observations,
            }
        ],
        "auxiliary_signals": None,
    }


# --------------------------------------------------------------------------
# Scenario -> deterministic judge
# --------------------------------------------------------------------------


def _pairwise_note(a: str, b: str, observation_id: str) -> dict[str, Any]:
    element, pos_a, pos_b = model_a.contrast(a, b)[0]
    return {
        "a": a,
        "b": b,
        "distinguishing_element": element,
        "contrast": {"pos_a": pos_a, "pos_b": pos_b},
        "evidence_observation_ids": [observation_id],
    }


def _judgement_response_from_spec(request: Mapping[str, Any], spec: Mapping[str, Any]) -> dict[str, Any]:
    observation_ids = [
        observation["observation_id"]
        for info in request["element_profile"].values()
        for observation in info["observations"]
    ]
    observation_id = observation_ids[0] if observation_ids else "no-observation"
    top1, top2, top3 = spec["top1"], spec["top2"], spec["top3"]
    return {
        "top3": [
            {"type": top1, "score": spec["top1_score"]},
            {"type": top2, "score": spec["top2_score"]},
            {"type": top3, "score": spec["top3_score"]},
        ],
        "pairwise": [
            _pairwise_note(top1, top2, observation_id),
            _pairwise_note(top2, top3, observation_id),
        ],
        "confidence": spec.get("confidence", 0.6),
        "undecided_between": spec.get("undecided_between"),
        "cited_observation_ids": [observation_id],
        "notes_zh": spec.get("notes_zh", "示例判断"),
    }


def _build_scenario_judge(judgement_specs: Sequence[Mapping[str, Any]]) -> DeterministicJudge:
    remaining = list(judgement_specs)

    def _infer(request: Mapping[str, Any]) -> dict[str, Any]:
        if not remaining:
            raise ScenarioError("scenario judge was called with no configured judgement fixture")
        spec = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return _judgement_response_from_spec(request, spec)

    return DeterministicJudge(function=_infer)


# --------------------------------------------------------------------------
# Scenario loading and replay
# --------------------------------------------------------------------------


def load_scenarios(path: str | Path) -> list[dict[str, Any]]:
    """Load one JSONL scenario file into a list of scenario records."""

    source = Path(path)
    scenarios: list[dict[str, Any]] = []
    for line_number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ScenarioError(f"invalid scenario JSON at {source.name}:{line_number}") from exc
        if not isinstance(record, Mapping):
            raise ScenarioError(f"scenario at {source.name}:{line_number} must be a JSON object")
        scenarios.append(dict(record))
    return scenarios


def _shadow_snapshots_for_judgements(
    turn_snapshots: Sequence[Mapping[str, Any]], judgement_count: int,
) -> list[Mapping[str, Any] | None]:
    """Align one shadow-posterior snapshot to each judgement (shadow metrics, R7).

    For judgement index ``i`` (0-based), returns the ``shadow_posterior``
    snapshot from the earliest turn whose ``judgement_count`` first reaches
    ``i + 1`` -- "what the shadow layer believed when that judgement
    landed". ``None`` when no turn reaches that count yet (should not
    happen for a judgement that is known to exist, but kept defensive).
    """

    aligned: list[Mapping[str, Any] | None] = []
    for index in range(judgement_count):
        snapshot = next(
            (
                turn.get("shadow_posterior")
                for turn in turn_snapshots
                if turn.get("judgement_count", 0) >= index + 1
            ),
            None,
        )
        aligned.append(snapshot)
    return aligned


def run_scenario(scenario: Mapping[str, Any], *, probe_bank: ProbeBank) -> dict[str, Any]:
    """Replay one deterministic scenario and return its per-case report."""

    case_id = scenario.get("case_id")
    if not isinstance(case_id, str) or not case_id:
        raise ScenarioError("scenario.case_id is required")
    turns = scenario.get("turns", ())
    if not isinstance(turns, Sequence) or isinstance(turns, (str, bytes)):
        raise ScenarioError(f"{case_id}: scenario.turns must be a list")
    fixtures = scenario.get("fixtures", {})
    if not isinstance(fixtures, Mapping):
        raise ScenarioError(f"{case_id}: scenario.fixtures must be an object")
    observation_fixtures = fixtures.get("observations", {})
    candidate_fixtures = fixtures.get("candidates", {})
    judgement_specs = fixtures.get("judgements", ())
    reference_type = scenario.get("reference_type")
    finish = scenario.get("finish", True)

    judge = _build_scenario_judge(judgement_specs)
    provider = DeterministicFactProvider()
    checkpoint_dir = TemporaryDirectory()
    coordinator = InterviewCoordinator(
        extractor=DeterministicFactExtractor(provider),
        judge=judge,
        probe_bank=probe_bank,
        checkpoint_dir=checkpoint_dir.name,
        run_id=f"typing-eval-{case_id}",
        # This harness replays synthetic scenarios; it must never write to
        # the real calibration dataset (the deterministic extractor already
        # defaults to no export, but this stays explicit and immune to a
        # future default change).
        calibration_export=False,
    )
    try:
        turn_snapshots: list[dict[str, Any]] = [coordinator.state.to_safe_dict()]
        for index, text in enumerate(turns):
            turn_id = f"turn-{index}"
            key = str(index)
            if key in candidate_fixtures:
                payload = candidate_fixtures[key]
            elif key in observation_fixtures:
                spec = observation_fixtures[key]
                payload = _event_payload(
                    coordinator.state.conversation_id,
                    turn_id,
                    index,
                    life_domain=spec.get("life_domain", "other"),
                    elements=spec.get("elements", ()),
                )
            else:
                payload = _event_payload(
                    coordinator.state.conversation_id, turn_id, index, life_domain="other", elements=(),
                )
            provider.responses.append(payload)
            result = coordinator.submit_narrative(text, turn_id=turn_id)
            if result.error_code is not None:
                raise ScenarioError(f"{case_id}: turn {index} failed with {result.error_code}")
            turn_snapshots.append(result.state.to_safe_dict())

        if finish:
            finished = coordinator.handle_user_input(":finish")
            if finished.error_code is not None:
                raise ScenarioError(f"{case_id}: :finish failed with {finished.error_code}")
            turn_snapshots.append(finished.state.to_safe_dict())
            if finished.state.status == "awaiting_final_review":
                closed = coordinator.handle_user_input("是的")
                if closed.error_code is not None:
                    raise ScenarioError(f"{case_id}: closing assent failed with {closed.error_code}")
                turn_snapshots.append(closed.state.to_safe_dict())

        final_state = coordinator.state
        final_snapshot = turn_snapshots[-1]
        final_report = final_snapshot.get("final_report")
        judgements = [item.to_dict() for item in final_state.judgements]
        margins = list(margin_trajectory(judgements)) if judgements else []
        answered_contrast_probes = sum(
            1
            for item_id in final_state.progress.answered_probe_ids
            for item in probe_bank.items
            if item.item_id == item_id and item.role == "contrast_probe"
        )
        outcome = final_report.get("outcome") if final_report else None
        type_code = final_report.get("type_code") if final_report else None
        undecided_between = final_report.get("undecided_between") if final_report else None
        last_judgement_types = {t for t, _ in final_state.judgements[-1].top3} if judgements else set()
        hit_at_1 = None if reference_type is None else bool(outcome == "concluded" and type_code == reference_type)
        hit_at_3 = None if reference_type is None or not judgements else reference_type in last_judgement_types

        entropy_trajectory = shadow_entropy_trajectory(
            [snapshot.get("shadow_posterior") for snapshot in turn_snapshots]
        )
        shadow_snapshots_for_judgements = _shadow_snapshots_for_judgements(turn_snapshots, len(judgements))
        shadow_agreement = (
            shadow_agreement_at_1(judgements, shadow_snapshots_for_judgements) if judgements else None
        )

        return {
            "case_id": case_id,
            "status": final_state.status,
            "outcome": outcome,
            "type_code": type_code,
            "undecided_between": undecided_between,
            "reference_type": reference_type,
            "hit_at_1": hit_at_1,
            "hit_at_3": hit_at_3,
            "events_to_gate_open": events_to_gate_open(turn_snapshots),
            "events_to_conclusion": events_to_conclusion(turn_snapshots),
            "judgement_count": len(judgements),
            "leader_reversals": leader_reversals(judgements) if judgements else 0,
            "margin_trajectory": margins,
            "probe_efficiency": probe_efficiency(margins, answered_contrast_probes),
            "answered_contrast_probe_count": answered_contrast_probes,
            "shadow_entropy_trajectory": list(entropy_trajectory),
            "shadow_agreement_at_1": shadow_agreement,
        }
    finally:
        coordinator.close()
        checkpoint_dir.cleanup()


def run_batch(scenario_paths: Sequence[str | Path], *, adapter: str = "deterministic") -> dict[str, Any]:
    """Run every scenario in ``scenario_paths`` and return one aggregate report."""

    if adapter == "openai":
        # Fail fast and clearly: this harness never falls back to the offline
        # fixtures silently once a live adapter was explicitly requested.
        from socionics_agent.interview.extractor import ProviderFactExtractor
        from socionics_agent.interview.judge import ProviderJudge
        from socionics_agent.interview.observation_extractor import ProviderObservationExtractor

        try:
            ProviderFactExtractor.from_env()
            ProviderJudge.from_env()
            ProviderObservationExtractor.from_env()
        except AdapterError as exc:
            raise SystemExit(f"--adapter openai requires OPENAI_API_KEY: {exc}") from exc
        raise SystemExit(
            "--adapter openai is not implemented for scripted scenario replay "
            "(scenario fixtures are deterministic-only); rerun without --adapter."
        )
    if adapter != "deterministic":
        raise SystemExit(f"unknown --adapter: {adapter!r}")

    probe_bank = build_full_coverage_probe_bank()
    cases: list[dict[str, Any]] = []
    for path in scenario_paths:
        for scenario in load_scenarios(path):
            cases.append(run_scenario(scenario, probe_bank=probe_bank))

    outcomes = [case["outcome"] for case in cases if case["outcome"] is not None]
    gate_open_values = [case["events_to_gate_open"] for case in cases if case["events_to_gate_open"] is not None]
    reference_cases = [case for case in cases if case["reference_type"] is not None]
    hit1_values = [case["hit_at_1"] for case in reference_cases if case["hit_at_1"] is not None]
    hit3_values = [case["hit_at_3"] for case in reference_cases if case["hit_at_3"] is not None]
    shadow_agreement_cases = [
        case["shadow_agreement_at_1"] for case in cases if case["shadow_agreement_at_1"] is not None
    ]
    shadow_agreement_numerator = sum(item["numerator"] for item in shadow_agreement_cases)
    shadow_agreement_denominator = sum(item["denominator"] for item in shadow_agreement_cases)

    aggregate = {
        "case_count": len(cases),
        "undecided_rate": undecided_rate(outcomes) if outcomes else None,
        "mean_events_to_gate_open": (
            sum(gate_open_values) / len(gate_open_values) if gate_open_values else None
        ),
        "hit_at_1_rate": (
            {"numerator": sum(hit1_values), "denominator": len(hit1_values),
             "rate": sum(hit1_values) / len(hit1_values)}
            if hit1_values
            else None
        ),
        "hit_at_3_rate": (
            {"numerator": sum(hit3_values), "denominator": len(hit3_values),
             "rate": sum(hit3_values) / len(hit3_values)}
            if hit3_values
            else None
        ),
        "shadow_agreement_at_1": (
            {
                "numerator": shadow_agreement_numerator,
                "denominator": shadow_agreement_denominator,
                "rate": (
                    shadow_agreement_numerator / shadow_agreement_denominator
                    if shadow_agreement_denominator
                    else None
                ),
                "unit": "judgement",
            }
            if shadow_agreement_cases
            else None
        ),
    }
    return {
        "schema_version": TYPING_EVALUATION_SCHEMA_VERSION,
        "adapter": adapter,
        "cases": cases,
        "aggregate": aggregate,
    }


_DEFAULT_SEED_DIR = _REPO_ROOT / "tests" / "fixtures" / "typing"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "scenarios", nargs="*", help="scenario .jsonl files (default: the three seeds under tests/fixtures/typing)",
    )
    parser.add_argument("--adapter", default="deterministic", choices=("deterministic", "openai"))
    parser.add_argument("--out", default=None, help="write the JSON report here instead of stdout")
    args = parser.parse_args(argv)

    paths = args.scenarios or sorted(str(p) for p in _DEFAULT_SEED_DIR.glob("*.jsonl"))
    if not paths:
        parser.error("no scenario files given and none found under tests/fixtures/typing")

    report = run_batch(paths, adapter=args.adapter)
    if args.out:
        write_evaluation_report(args.out, report)
    else:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
