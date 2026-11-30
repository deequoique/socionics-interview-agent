"""Convergence rule, probe planner core, and the final report.

See ``.trellis/tasks/09-19-deferred-judge-planner/design.md`` §4, §5 (planner
priority), §6 (final report). Pure functions only: no ``InterviewState``/
``orchestrator`` import, so this stays fixture-testable without a coordinator.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from .. import model_a
from ..probe_bank import CONTRAST_KEYS, ProbeBank, ProbeItem
from .judge import Judgement
from .observations import ElementProfile
from .sufficiency import GateResult

__all__ = [
    "ConvergenceParams",
    "FinalReport",
    "build_final_report",
    "decide",
    "select_probe",
]

Outcome = Literal["concluded", "undecided", "continue"]


@dataclass(frozen=True, slots=True)
class ConvergenceParams:
    margin: float = 0.15
    probe_margin_delta: float = 0.03
    max_events: int = 12
    max_reversals: int = 3


def decide(
    judgements: Sequence[Judgement],
    profile: ElementProfile,
    *,
    probe_available: bool,
    margin_delta: float | None = None,
    params: ConvergenceParams = ConvergenceParams(),
) -> Outcome:
    """Decide whether the interview has converged, per parent design §5."""

    if len(judgements) < 2:
        return "continue"
    last, previous = judgements[-1], judgements[-2]
    same_leader = last.top1 == previous.top1
    margin = last.top3[0][1] - last.top3[1][1]
    if same_leader and margin >= params.margin and (
        not probe_available or (margin_delta is not None and abs(margin_delta) < params.probe_margin_delta)
    ):
        return "concluded"
    reversals = sum(1 for a, b in zip(judgements, judgements[1:]) if a.top1 != b.top1)
    if profile.total_events >= params.max_events or reversals > params.max_reversals:
        return "undecided"
    return "continue"


def select_probe(
    gate_result: GateResult,
    last_judgement: Judgement | None,
    outcome: Outcome,
    bank: ProbeBank,
    excluded: Sequence[str],
) -> ProbeItem | None:
    """Planner core: element probe for the gate, else a contrast probe for top-2.

    Among the available items for a targeted element, a ``situational_open``
    item is always preferred over a ``reflective_open`` one (defect 3): a
    situated question anchored in a real event reads far more naturally than
    an abstract reflective one, so reflective items are only offered once no
    situational item remains for that element.
    """

    for element in gate_result.next_probe_targets:
        found = bank.select("element_probe", element=element, exclude=excluded)
        if found:
            situational = tuple(item for item in found if item.prompt_style == "situational_open")
            return (situational or found)[0]
    if last_judgement is not None and outcome != "concluded":
        element, pos_a, pos_b = model_a.contrast(last_judgement.top1, last_judgement.top2)[0]
        found = bank.select("contrast_probe", element=element, contrast=(pos_a, pos_b), exclude=excluded)
        if found:
            return found[0]
    return None


def probe_available_for_top2(last_judgement: Judgement | None, bank: ProbeBank, excluded: Sequence[str]) -> bool:
    """Whether an unused contrast probe still exists for the current top-2."""

    if last_judgement is None:
        return False
    element, pos_a, pos_b = model_a.contrast(last_judgement.top1, last_judgement.top2)[0]
    return bool(bank.select("contrast_probe", element=element, contrast=(pos_a, pos_b), exclude=excluded))


@dataclass(frozen=True, slots=True)
class FinalReport:
    outcome: Literal["concluded", "undecided"]
    type_code: str | None
    undecided_between: tuple[str, ...] | None
    by_element: Mapping[str, Mapping[str, Any]]
    uncovered_contrasts: tuple[str, ...]
    judgement_count: int
    event_count: int
    shadow_posterior: Mapping[str, Any] | None = None
    judge_vs_shadow: Mapping[str, Any] | None = None
    shadow_top2: tuple[str, ...] | None = None
    shadow_entropy: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "outcome": self.outcome,
            "type_code": self.type_code,
            "undecided_between": list(self.undecided_between) if self.undecided_between is not None else None,
            "by_element": {element: dict(stats) for element, stats in self.by_element.items()},
            "uncovered_contrasts": list(self.uncovered_contrasts),
            "judgement_count": self.judgement_count,
            "event_count": self.event_count,
            "shadow_posterior": dict(self.shadow_posterior) if self.shadow_posterior is not None else None,
            "judge_vs_shadow": dict(self.judge_vs_shadow) if self.judge_vs_shadow is not None else None,
            "shadow_top2": list(self.shadow_top2) if self.shadow_top2 is not None else None,
            "shadow_entropy": self.shadow_entropy,
        }


def build_final_report(state: Any, *, bank: ProbeBank) -> FinalReport:
    """Build the closing summary. ``state`` is duck-typed, like ``judge.build_request``."""

    from .observations import build_profile

    profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
    judgements = tuple(state.judgements)
    excluded = tuple(getattr(state.progress, "asked_probe_ids", ()))
    last = judgements[-1] if judgements else None
    margin_delta = None
    if len(judgements) >= 2:
        previous = judgements[-2]
        margin_delta = (
            (last.top3[0][1] - last.top3[1][1]) - (previous.top3[0][1] - previous.top3[1][1])
        )
    raw_outcome = decide(
        judgements,
        profile,
        probe_available=probe_available_for_top2(last, bank, excluded),
        margin_delta=margin_delta,
    )
    outcome: Literal["concluded", "undecided"] = "concluded" if raw_outcome == "concluded" else "undecided"

    if outcome == "concluded":
        type_code = last.top1
        undecided_between: tuple[str, ...] | None = None
    else:
        type_code = None
        if last is not None and last.undecided_between:
            undecided_between = last.undecided_between
        elif last is not None:
            undecided_between = (last.top1, last.top2)
        else:
            undecided_between = None

    by_element = {
        element: {
            "attitude_counts": dict(stats.attitude_counts),
            "dimension_counts": dict(stats.dimension_counts),
        }
        for element, stats in profile.by_element.items()
    }

    answered_ids = set(getattr(state.progress, "answered_probe_ids", ()))
    answered_contrast_keys = {
        item.contrast_key
        for item in bank.items
        if item.role == "contrast_probe" and item.item_id in answered_ids and item.contrast_key is not None
    }
    uncovered_contrasts = tuple(key for key in CONTRAST_KEYS if key not in answered_contrast_keys)

    # Shadow posterior additions (design SS3/PRD R5): read only the plain
    # dict snapshot the coordinator already computed and stored on ``state``
    # -- this module never imports ``bayes`` itself (shadow guarantee).
    shadow_posterior = getattr(state, "shadow_posterior", None)
    judge_vs_shadow = None
    shadow_top2: tuple[str, ...] | None = None
    shadow_entropy: float | None = None
    if shadow_posterior is not None:
        shadow_top3 = tuple(entry["type"] for entry in shadow_posterior.get("top3", ()))
        if last is not None and shadow_top3:
            judge_top3 = tuple(t for t, _ in last.top3)
            agreement_at_1 = 1.0 if last.top1 == shadow_top3[0] else 0.0
            overlap = len(set(judge_top3) & set(shadow_top3))
            agreement_at_3 = overlap / 3.0
            judge_vs_shadow = {
                "agreement_at_1": agreement_at_1,
                "agreement_at_3": agreement_at_3,
            }
        if outcome == "undecided":
            from .. import config

            try:
                mode = config.posterior_mode()
            except Exception:
                mode = None
            if mode == "advisory":
                shadow_top2 = shadow_top3[:2] if shadow_top3 else None
                shadow_entropy = shadow_posterior.get("entropy")

    return FinalReport(
        outcome=outcome,
        type_code=type_code,
        undecided_between=undecided_between,
        by_element=by_element,
        uncovered_contrasts=uncovered_contrasts,
        judgement_count=len(judgements),
        event_count=profile.total_events,
        shadow_posterior=shadow_posterior,
        judge_vs_shadow=judge_vs_shadow,
        shadow_top2=shadow_top2,
        shadow_entropy=shadow_entropy,
    )
