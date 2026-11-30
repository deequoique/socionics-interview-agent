"""Deterministic sufficiency gate over a synthetic :class:`ElementProfile`.

See ``.trellis/tasks/09-19-element-observation-ledger/design.md`` §5 and
``.trellis/tasks/09-19-typing-evaluation/prd.md``'s defect fix for the
``top2_contrast`` clause (mirror/extinguishment pairs can never satisfy a
strict strong/weak position split).
"""

from __future__ import annotations

import unittest

from socionics_agent.interview.observations import ElementProfile, ElementStats
from socionics_agent.interview.sufficiency import GateParams, gate
from socionics_agent.theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS


def _empty_stats() -> ElementStats:
    return ElementStats(
        attitude_counts=dict.fromkeys(ATTITUDES, 0),
        dimension_counts=dict.fromkeys(DIMENSION_MARKERS, 0),
        event_count=0,
        probe_count=0,
        mean_confidence=0.0,
        evidence_spans=(),
    )


def _covered_stats(*, probe_count: int = 0, attitude: str = "acted_with") -> ElementStats:
    attitude_counts = dict.fromkeys(ATTITUDES, 0)
    if attitude is not None:
        attitude_counts[attitude] = 1
    return ElementStats(
        attitude_counts=attitude_counts,
        dimension_counts=dict.fromkeys(DIMENSION_MARKERS, 0),
        event_count=1 if attitude is not None else 0,
        probe_count=probe_count,
        mean_confidence=0.7,
        evidence_spans=("示例证据",),
    )


def _profile(*, total_events: int, distinct_domains: int, by_element) -> ElementProfile:
    return ElementProfile(
        total_events=total_events,
        distinct_domains=distinct_domains,
        by_element=by_element,
        profile_digest="fixture-digest",
    )


def _all_covered_by_element():
    return {element: _covered_stats() for element in ELEMENTS}


class _Judgement:
    def __init__(self, top1: str, top2: str) -> None:
        self.top1 = top1
        self.top2 = top2


class _StubContrastLookup:
    """A fixed ``model_a.contrast``-shaped ordering, for tests that don't
    want to depend on the real Model A registry's actual position layout."""

    def __init__(self, contrasts: tuple[tuple[str, str, str], ...]) -> None:
        self._contrasts = contrasts

    def contrast(self, type_a: str, type_b: str) -> tuple[tuple[str, str, str], ...]:
        return self._contrasts


# A mirror-pair-shaped ordering (all entries carry a genuine position
# difference, as any real ``model_a.contrast()`` output would, but the exact
# labels are fixture-only): Ti is the single top entry.
_MIRROR_LIKE_CONTRASTS = (
    ("Ti", "leading", "demonstrative"),
    ("Te", "demonstrative", "leading"),
    ("Fi", "creative", "ignoring"),
)


class SufficiencyGateTests(unittest.TestCase):
    def test_gate_stays_closed_below_min_events(self) -> None:
        profile = _profile(total_events=4, distinct_domains=3, by_element=_all_covered_by_element())
        result = gate(profile)
        self.assertFalse(result.open)
        self.assertIn("min_events", result.missing)

    def test_gate_opens_at_min_events_with_domains_and_coverage(self) -> None:
        profile = _profile(total_events=5, distinct_domains=3, by_element=_all_covered_by_element())
        result = gate(profile)
        self.assertTrue(result.open)
        self.assertEqual(result.missing, ())
        self.assertEqual(result.next_probe_targets, ())

    def test_gate_names_uncovered_elements_and_feeds_next_probe_targets(self) -> None:
        by_element = _all_covered_by_element()
        by_element["Ne"] = _empty_stats()
        by_element["Se"] = _empty_stats()
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        result = gate(profile)
        self.assertFalse(result.open)
        self.assertIn("element:Ne", result.missing)
        self.assertIn("element:Se", result.missing)
        self.assertEqual(set(result.next_probe_targets), {"Ne", "Se"})

    def test_probe_count_can_satisfy_elements_covered_without_a_clear_attitude(self) -> None:
        by_element = _all_covered_by_element()
        by_element["Ne"] = _covered_stats(probe_count=2, attitude=None)
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        result = gate(profile)
        self.assertTrue(result.open)

    def test_asked_probe_counts_replaces_reflective_probe_count_when_supplied(self) -> None:
        # Two reflective observations recorded on Ne (stats.probe_count=2)
        # must NOT satisfy elements_covered once asked_probe_counts is
        # supplied and shows the element was never actually probed twice.
        by_element = _all_covered_by_element()
        by_element["Ne"] = _covered_stats(probe_count=2, attitude=None)
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        result = gate(profile, asked_probe_counts={})
        self.assertFalse(result.open)
        self.assertIn("element:Ne", result.missing)

    def test_asked_probe_counts_satisfies_elements_covered_when_asked_twice(self) -> None:
        by_element = _all_covered_by_element()
        by_element["Ne"] = _empty_stats()
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        result = gate(profile, asked_probe_counts={"Ne": 2})
        self.assertTrue(result.open)

    def test_asked_probe_counts_of_one_is_not_enough(self) -> None:
        by_element = _all_covered_by_element()
        by_element["Ne"] = _empty_stats()
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        result = gate(profile, asked_probe_counts={"Ne": 1})
        self.assertFalse(result.open)
        self.assertIn("element:Ne", result.missing)

    def test_gate_stays_closed_below_min_domains(self) -> None:
        profile = _profile(total_events=6, distinct_domains=2, by_element=_all_covered_by_element())
        result = gate(profile)
        self.assertFalse(result.open)
        self.assertIn("min_domains", result.missing)

    def test_top2_contrast_not_evaluated_without_a_judgement(self) -> None:
        profile = _profile(total_events=5, distinct_domains=3, by_element=_all_covered_by_element())
        result = gate(profile, last_judgement=None, position_lookup=None)
        self.assertTrue(result.open)
        self.assertFalse(any(entry.startswith("top2_contrast") for entry in result.missing))

    def test_top2_contrast_fails_conservatively_without_a_position_lookup(self) -> None:
        profile = _profile(total_events=5, distinct_domains=3, by_element=_all_covered_by_element())
        judgement = _Judgement(top1="ILE", top2="LII")
        result = gate(profile, last_judgement=judgement, position_lookup=None)
        self.assertFalse(result.open)
        self.assertIn("top2_contrast:position_lookup_unavailable", result.missing)

    def test_top2_contrast_fails_conservatively_without_a_contrast_lookup(self) -> None:
        profile = _profile(total_events=5, distinct_domains=3, by_element=_all_covered_by_element())
        judgement = _Judgement(top1="ILE", top2="LII")
        result = gate(profile, last_judgement=judgement, contrast_lookup=None)
        self.assertFalse(result.open)
        self.assertIn("top2_contrast:position_lookup_unavailable", result.missing)

    def test_top2_contrast_satisfied_by_a_strong_weak_pair(self) -> None:
        # A "normal" (non-confusable) pair must keep working under the new
        # contrast()-ordered clause: the real Model A registry's top contrast
        # entry for ILE/LII is Fe, and it already has a live observation.
        by_element = _all_covered_by_element()
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        judgement = _Judgement(top1="ILE", top2="LII")
        result = gate(profile, last_judgement=judgement)
        self.assertTrue(result.open)

    def test_top2_contrast_fails_when_no_top_contrast_element_has_evidence_or_an_asked_probe(self) -> None:
        by_element = _all_covered_by_element()
        # Fe/Fi/Ne are the first three ``model_a.contrast("ILE", "LII")``
        # entries; strip their coverage down to bare probe-count-only so
        # neither elements_covered's clear-attitude check nor top2_contrast's
        # live-observation check can pass for them.
        for element in ("Fe", "Fi", "Ne"):
            by_element[element] = _covered_stats(probe_count=2, attitude=None)
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        judgement = _Judgement(top1="ILE", top2="LII")
        result = gate(profile, last_judgement=judgement, asked_probe_counts={"Fe": 2, "Fi": 2, "Ne": 2})
        self.assertFalse(result.open)
        self.assertIn("top2_contrast:Fe", result.missing)
        self.assertIn("Fe", result.next_probe_targets)

    def test_top2_contrast_opens_for_a_mirror_pair_with_a_covered_top_element(self) -> None:
        """Defect fix: mirror pairs (identical strong/weak sets) must open once
        their top-ranked contrast element carries a live observation --
        the old strict strong/weak clause was unsatisfiable here."""

        by_element = _all_covered_by_element()
        by_element["Ti"] = _covered_stats()
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        judgement = _Judgement(top1="ILI", top2="LII")
        result = gate(
            profile, last_judgement=judgement, contrast_lookup=_StubContrastLookup(_MIRROR_LIKE_CONTRASTS),
        )
        self.assertTrue(result.open)

    def test_top2_contrast_stays_closed_for_a_mirror_pair_without_coverage(self) -> None:
        by_element = _all_covered_by_element()
        for element in ("Ti", "Te", "Fi"):
            by_element[element] = _covered_stats(probe_count=2, attitude=None)
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        judgement = _Judgement(top1="ILI", top2="LII")
        result = gate(
            profile,
            last_judgement=judgement,
            asked_probe_counts={"Ti": 2, "Te": 2, "Fi": 2},
            contrast_lookup=_StubContrastLookup(_MIRROR_LIKE_CONTRASTS),
        )
        self.assertFalse(result.open)
        self.assertIn("top2_contrast:Ti", result.missing)

    def test_top2_contrast_opens_via_an_asked_contrast_probe_for_the_top_key(self) -> None:
        """Defect fix: extinguishment pairs (e.g. ILI/LIE, the live smoke's
        actual top-2) also have identical strong/weak sets. Once a contrast
        probe was actually asked for the top contrast entry, the clause opens
        even with no informative observation on any of the top-3 elements."""

        by_element = _all_covered_by_element()
        for element in ("Ti", "Te", "Fi"):
            by_element[element] = _covered_stats(probe_count=2, attitude=None)
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        judgement = _Judgement(top1="ILI", top2="LIE")
        result = gate(
            profile,
            last_judgement=judgement,
            asked_probe_counts={"Ti": 2, "Te": 2, "Fi": 2},
            contrast_lookup=_StubContrastLookup(_MIRROR_LIKE_CONTRASTS),
            asked_contrast_keys={"Ti:leading_vs_demonstrative"},
        )
        self.assertTrue(result.open)

    def test_top2_contrast_treated_as_satisfied_when_contrast_lookup_returns_empty(self) -> None:
        by_element = _all_covered_by_element()
        profile = _profile(total_events=5, distinct_domains=3, by_element=by_element)
        judgement = _Judgement(top1="ILE", top2="LII")
        result = gate(profile, last_judgement=judgement, contrast_lookup=_StubContrastLookup(()))
        self.assertTrue(result.open)
        self.assertFalse(any(entry.startswith("top2_contrast") for entry in result.missing))

    def test_gate_params_are_overridable(self) -> None:
        profile = _profile(total_events=2, distinct_domains=1, by_element=_all_covered_by_element())
        result = gate(profile, GateParams(min_events=2, min_domains=1))
        self.assertTrue(result.open)


if __name__ == "__main__":
    unittest.main()
