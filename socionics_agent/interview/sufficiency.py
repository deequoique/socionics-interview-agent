"""Deterministic sufficiency gate over an :class:`ElementProfile`.

See ``.trellis/tasks/09-19-element-observation-ledger/design.md`` §5 for the
frozen contract this module implements. Planner integration (using
``GateResult`` to decide what to ask next) is out of this child's scope.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Protocol

from .. import model_a
from ..theory_vocab import ELEMENTS
from .observations import ElementProfile


@dataclass(frozen=True, slots=True)
class GateParams:
    min_events: int = 5
    min_domains: int = 3


@dataclass(frozen=True, slots=True)
class GateResult:
    open: bool
    missing: tuple[str, ...]
    next_probe_targets: tuple[str, ...]


class PositionLookup(Protocol):
    def position_of(self, type_code: str, element: str) -> str: ...


class ContrastLookup(Protocol):
    def contrast(self, type_a: str, type_b: str) -> tuple[tuple[str, str, str], ...]: ...


class PreviousJudgementLike(Protocol):
    top1: str
    top2: str


def _has_informative_observation(profile: ElementProfile, element: str) -> bool:
    stats = profile.by_element.get(element)
    if stats is None:
        return False
    if any(count > 0 for attitude, count in stats.attitude_counts.items() if attitude != "unclear"):
        return True
    return any(count > 0 for marker, count in stats.dimension_counts.items() if marker != "unknown")


def gate(
    profile: ElementProfile,
    params: GateParams = GateParams(),
    last_judgement: PreviousJudgementLike | None = None,
    *,
    position_lookup: PositionLookup | None = model_a,
    asked_probe_counts: Mapping[str, int] | None = None,
    contrast_lookup: ContrastLookup | None = model_a,
    asked_contrast_keys: Collection[str] | None = None,
) -> GateResult:
    """Evaluate the four sufficiency clauses from parent design §3.

    ``top2_contrast_covered`` is only evaluated when ``last_judgement`` is
    supplied. ``position_lookup`` defaults to the frozen
    ``socionics_agent.model_a`` registry module and, together with
    ``contrast_lookup`` (same default), gates whether the ``top2_contrast``
    clause can be evaluated at all: passing either as ``None`` explicitly
    (e.g. from a test) makes the clause **fail** (not skipped)
    conservatively, so the gate never opens on an unverifiable claim.

    Defect fix: the previous ``top2_contrast_covered`` clause required an
    element that is strong for one of the top-2 types and weak for the
    other. For mirror, quasi-identical and extinguishment (and similar
    confusable) relations the strong/weak sets are identical, so that
    clause was unsatisfiable and the gate could never reopen for a second
    judgement. The practitioner rule is "compare an element whose POSITION
    differs" -- ``model_a.contrast(top1, top2)`` already returns the eight
    elements ordered by discriminative power (attitude flip first, then
    dimension distance), so the clause now looks at the first three
    entries of that ordering: it is satisfied when EITHER (a) at least one
    of those three elements already carries a live observation whose
    attitude is not ``unclear`` or whose dimension marker is not
    ``unknown``, OR (b) ``asked_contrast_keys`` shows a contrast probe was
    asked for the single top contrast entry (``contrast_lookup``'s first
    result). An empty ``contrast()`` result (identical types -- never
    happens for two distinct type codes) is treated as satisfied.

    ``asked_probe_counts`` (defect fix: "probed twice counts as covered" must
    count probes actually *asked* for an element, via
    ``progress.asked_probe_ids`` mapped through the probe bank -- not
    reflective observations recorded on that element, which is what
    ``ElementStats.probe_count`` counts). When supplied, it replaces
    ``stats.probe_count`` for the ``elements_covered`` alternative clause.
    When omitted (``None``), the previous ``stats.probe_count``-based
    fallback is kept so existing callers/tests are unaffected.

    ``asked_contrast_keys`` is the set of ``ProbeItem.contrast_key`` values
    (``"<element>:<position_a>_vs_<position_b>"``, canonical order) for
    contrast probes actually asked so far (see the coordinator's
    ``_asked_probe_counts``-adjacent bookkeeping). When omitted (``None``),
    clause (b) above is simply unavailable and only (a) can satisfy the
    ``top2_contrast`` clause.
    """

    missing: list[str] = []

    if profile.total_events < params.min_events:
        missing.append("min_events")
    if profile.distinct_domains < params.min_domains:
        missing.append("min_domains")

    next_probe_targets: list[str] = []
    for element in ELEMENTS:
        stats = profile.by_element.get(element)
        has_clear_observation = stats is not None and any(
            count > 0 for attitude, count in stats.attitude_counts.items() if attitude != "unclear"
        )
        if asked_probe_counts is not None:
            has_probe_coverage = asked_probe_counts.get(element, 0) >= 2
        else:
            has_probe_coverage = stats is not None and stats.probe_count >= 2
        if not (has_clear_observation or has_probe_coverage):
            next_probe_targets.append(element)
            missing.append(f"element:{element}")

    if last_judgement is not None:
        if position_lookup is None or contrast_lookup is None:
            missing.append("top2_contrast:position_lookup_unavailable")
        else:
            top1 = last_judgement.top1
            top2 = last_judgement.top2
            contrasts = contrast_lookup.contrast(top1, top2)
            if contrasts:
                candidates = contrasts[:3]
                covered = any(_has_informative_observation(profile, element) for element, _, _ in candidates)
                if not covered and asked_contrast_keys is not None:
                    top_element, top_pos_a, top_pos_b = contrasts[0]
                    top_keys = {
                        f"{top_element}:{top_pos_a}_vs_{top_pos_b}",
                        f"{top_element}:{top_pos_b}_vs_{top_pos_a}",
                    }
                    covered = bool(top_keys & set(asked_contrast_keys))
                if not covered:
                    first_element = candidates[0][0]
                    missing.append(f"top2_contrast:{first_element}")
                    if first_element not in next_probe_targets:
                        next_probe_targets.append(first_element)
            # else: contrasts is empty (identical types) -- unreachable for
            # two distinct type codes, treated as satisfied.

    return GateResult(
        open=not missing,
        missing=tuple(missing),
        next_probe_targets=tuple(next_probe_targets),
    )


__all__ = ["ContrastLookup", "GateParams", "GateResult", "PositionLookup", "PreviousJudgementLike", "gate"]
