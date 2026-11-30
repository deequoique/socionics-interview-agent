"""Pure convergence rule, probe planner core, and final report.

See ``.trellis/tasks/09-19-deferred-judge-planner/prd.md`` acceptance criteria
and ``implement.md``'s test-list mapping.
"""

from __future__ import annotations

from dataclasses import dataclass
import unittest

from socionics_agent import model_a
from socionics_agent.interview.convergence import (
    ConvergenceParams,
    build_final_report,
    decide,
    probe_available_for_top2,
    select_probe,
)
from socionics_agent.interview.judge import Judgement, PairwiseNote
from socionics_agent.interview.observations import ElementProfile, ElementStats
from socionics_agent.interview.sufficiency import GateResult
from socionics_agent.theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS

from tests.probe_bank_fixtures import contrast_probe_for_pair, full_coverage_bank


def _pairwise(a: str, b: str) -> PairwiseNote:
    element, pos_a, pos_b = model_a.contrast(a, b)[0]
    return PairwiseNote(a=a, b=b, distinguishing_element=element, contrast=(pos_a, pos_b),
                         evidence_observation_ids=("obs-1",))


def _judgement(top1: str, top2: str, top3: str, *, top1_score: float = 0.7, top2_score: float = 0.5,
               undecided_between=None) -> Judgement:
    return Judgement(
        judgement_id=f"judgement-{top1}-{top2}-{top1_score}-{top2_score}",
        top3=((top1, top1_score), (top2, top2_score), (top3, 0.2)),
        pairwise=(_pairwise(top1, top2), _pairwise(top2, top3)),
        confidence=0.6, undecided_between=undecided_between, cited_observation_ids=("obs-1",),
        notes_zh="示例判断", source_profile_digest="digest",
    )


def _empty_stats() -> ElementStats:
    return ElementStats(
        attitude_counts=dict.fromkeys(ATTITUDES, 0), dimension_counts=dict.fromkeys(DIMENSION_MARKERS, 0),
        event_count=0, probe_count=0, mean_confidence=0.0, evidence_spans=(),
    )


def _profile(total_events: int = 5, by_element=None) -> ElementProfile:
    return ElementProfile(
        total_events=total_events, distinct_domains=3,
        by_element=by_element or {element: _empty_stats() for element in ELEMENTS},
        profile_digest="fixture-digest",
    )


class DecideTests(unittest.TestCase):
    def test_continue_when_fewer_than_two_judgements(self) -> None:
        self.assertEqual(decide((), _profile(), probe_available=False), "continue")
        self.assertEqual(
            decide((_judgement("ILI", "LII", "EIE"),), _profile(), probe_available=False), "continue",
        )

    def test_concluded_two_identical_leaders_with_a_wide_margin_and_no_probe(self) -> None:
        judgements = (
            _judgement("ILI", "LII", "EIE", top1_score=0.7, top2_score=0.5),
            _judgement("ILI", "LII", "EIE", top1_score=0.7, top2_score=0.5),
        )
        outcome = decide(judgements, _profile(), probe_available=False)
        self.assertEqual(outcome, "concluded")

    def test_concluded_when_probe_available_but_margin_barely_moved(self) -> None:
        judgements = (
            _judgement("ILI", "LII", "EIE", top1_score=0.7, top2_score=0.5),
            _judgement("ILI", "LII", "EIE", top1_score=0.71, top2_score=0.5),
        )
        outcome = decide(judgements, _profile(), probe_available=True, margin_delta=0.01)
        self.assertEqual(outcome, "concluded")

    def test_continue_when_probe_available_and_margin_moved_a_lot(self) -> None:
        judgements = (
            _judgement("ILI", "LII", "EIE", top1_score=0.7, top2_score=0.5),
            _judgement("ILI", "LII", "EIE", top1_score=0.9, top2_score=0.5),
        )
        outcome = decide(judgements, _profile(), probe_available=True, margin_delta=0.2)
        self.assertEqual(outcome, "continue")

    def test_continue_when_margin_is_too_narrow(self) -> None:
        judgements = (
            _judgement("ILI", "LII", "EIE", top1_score=0.55, top2_score=0.5),
            _judgement("ILI", "LII", "EIE", top1_score=0.55, top2_score=0.5),
        )
        outcome = decide(judgements, _profile(), probe_available=False)
        self.assertEqual(outcome, "continue")

    def test_undecided_when_leader_flips_more_than_max_reversals(self) -> None:
        sequence = ["ILI", "LII", "ILI", "LII", "ILI"]
        judgements = tuple(_judgement(leader, "EIE", "SEI") for leader in sequence)
        outcome = decide(judgements, _profile(), probe_available=False)
        self.assertEqual(outcome, "undecided")

    def test_undecided_when_max_events_reached_without_conclusion(self) -> None:
        judgements = (
            _judgement("ILI", "LII", "EIE", top1_score=0.55, top2_score=0.5),
            _judgement("ILI", "LII", "EIE", top1_score=0.55, top2_score=0.5),
        )
        outcome = decide(judgements, _profile(total_events=12), probe_available=False)
        self.assertEqual(outcome, "undecided")

    def test_params_are_overridable(self) -> None:
        judgements = (
            _judgement("ILI", "LII", "EIE", top1_score=0.6, top2_score=0.5),
            _judgement("ILI", "LII", "EIE", top1_score=0.6, top2_score=0.5),
        )
        outcome = decide(judgements, _profile(), probe_available=False, params=ConvergenceParams(margin=0.05))
        self.assertEqual(outcome, "concluded")


class SelectProbeTests(unittest.TestCase):
    def test_element_probe_offered_when_gate_names_a_target(self) -> None:
        bank = full_coverage_bank()
        gate_result = GateResult(open=False, missing=("element:Ti",), next_probe_targets=("Ti",))
        probe = select_probe(gate_result, None, "continue", bank, ())
        self.assertIsNotNone(probe)
        self.assertEqual(probe.role, "element_probe")
        self.assertEqual(probe.element, "Ti")

    def test_element_probe_respects_exclude(self) -> None:
        bank = full_coverage_bank()
        gate_result = GateResult(open=False, missing=("element:Ti",), next_probe_targets=("Ti",))
        excluded = tuple(item.item_id for item in bank.select("element_probe", element="Ti"))
        probe = select_probe(gate_result, None, "continue", bank, excluded)
        self.assertIsNone(probe)

    def test_contrast_probe_offered_for_top2_when_gate_is_open_and_not_concluded(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE")
        bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair("ILI", "LII")])
        gate_result = GateResult(open=True, missing=(), next_probe_targets=())
        probe = select_probe(gate_result, judgement, "continue", bank, ())
        self.assertIsNotNone(probe)
        self.assertEqual(probe.role, "contrast_probe")

    def test_no_probe_offered_once_concluded(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE")
        bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair("ILI", "LII")])
        gate_result = GateResult(open=True, missing=(), next_probe_targets=())
        probe = select_probe(gate_result, judgement, "concluded", bank, ())
        self.assertIsNone(probe)

    def test_none_when_bank_is_exhausted(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE")
        bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair("ILI", "LII")])
        excluded = ("contrast_top2",)
        gate_result = GateResult(open=True, missing=(), next_probe_targets=())
        probe = select_probe(gate_result, judgement, "continue", bank, excluded)
        self.assertIsNone(probe)

    def test_situational_open_item_is_preferred_over_reflective_open(self) -> None:
        from tests.probe_bank_fixtures import build_probe_bank, element_probe_item

        bank = build_probe_bank([
            element_probe_item("elem_Ti_reflective", "Ti", prompt_style="reflective_open"),
            element_probe_item("elem_Ti_situational", "Ti", prompt_style="situational_open"),
        ])
        gate_result = GateResult(open=False, missing=("element:Ti",), next_probe_targets=("Ti",))
        probe = select_probe(gate_result, None, "continue", bank, ())
        self.assertEqual(probe.item_id, "elem_Ti_situational")

    def test_reflective_open_offered_when_no_situational_item_remains(self) -> None:
        from tests.probe_bank_fixtures import build_probe_bank, element_probe_item

        bank = build_probe_bank([
            element_probe_item("elem_Ti_reflective", "Ti", prompt_style="reflective_open"),
        ])
        gate_result = GateResult(open=False, missing=("element:Ti",), next_probe_targets=("Ti",))
        probe = select_probe(gate_result, None, "continue", bank, ())
        self.assertEqual(probe.item_id, "elem_Ti_reflective")


class ProbeAvailableForTop2Tests(unittest.TestCase):
    def test_false_without_a_judgement(self) -> None:
        bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair("ILI", "LII")])
        self.assertFalse(probe_available_for_top2(None, bank, ()))

    def test_true_when_an_unused_contrast_probe_exists(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE")
        bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair("ILI", "LII")])
        self.assertTrue(probe_available_for_top2(judgement, bank, ()))

    def test_false_once_exhausted(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE")
        bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair("ILI", "LII")])
        self.assertFalse(probe_available_for_top2(judgement, bank, ("contrast_top2",)))


@dataclass(frozen=True, slots=True)
class _StubProgress:
    asked_probe_ids: tuple = ()
    answered_probe_ids: tuple = ()


@dataclass(frozen=True, slots=True)
class _StubConfirmedFacts:
    def active_facts(self):
        return ()

    def all_facts(self):
        return ()

    denied_candidate_ids: tuple = ()
    superseded_confirmation_ids: tuple = ()


@dataclass(frozen=True, slots=True)
class _StubState:
    element_observations: tuple = ()
    event_life_domains: dict = None
    confirmed_facts: _StubConfirmedFacts = None
    judgements: tuple = ()
    progress: _StubProgress = None

    def __post_init__(self):
        if self.event_life_domains is None:
            object.__setattr__(self, "event_life_domains", {})
        if self.confirmed_facts is None:
            object.__setattr__(self, "confirmed_facts", _StubConfirmedFacts())
        if self.progress is None:
            object.__setattr__(self, "progress", _StubProgress())


class BuildFinalReportTests(unittest.TestCase):
    def test_concluded_report_names_the_type_and_no_uncovered_answered_contrasts(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE", top1_score=0.8, top2_score=0.5)
        state = _StubState(judgements=(judgement, judgement))
        contrast_item = contrast_probe_for_pair("ILI", "LII")
        bank = full_coverage_bank(extra_contrasts=[contrast_item])
        report = build_final_report(state, bank=bank)
        self.assertEqual(report.outcome, "concluded")
        self.assertEqual(report.type_code, "ILI")
        self.assertIsNone(report.undecided_between)
        self.assertEqual(report.judgement_count, 2)
        contrast_key = next(item for item in bank.items if item.item_id == "contrast_top2").contrast_key
        self.assertIn(contrast_key, report.uncovered_contrasts)  # not yet answered

    def test_undecided_report_after_twelve_events_without_conclusion(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE", top1_score=0.55, top2_score=0.5)
        stats = _empty_stats()
        by_element = {element: stats for element in ELEMENTS}
        state = _StubState(judgements=(judgement, judgement))
        bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair("ILI", "LII")])

        # build_final_report computes total_events from the (stub) confirmed
        # facts ledger, which is empty here; pin the >=12-events branch of
        # decide() itself directly against a profile with 12 events, and
        # separately confirm the report still maps "not concluded" to
        # "undecided" end-to-end when nothing concluded.
        profile = ElementProfile(total_events=12, distinct_domains=3, by_element=by_element, profile_digest="d")
        outcome = decide((judgement, judgement), profile, probe_available=False)
        self.assertEqual(outcome, "undecided")
        report = build_final_report(state, bank=bank)
        self.assertEqual(report.outcome, "undecided")
        self.assertEqual(report.undecided_between, ("ILI", "LII"))

    def test_no_judgements_yields_undecided_with_no_undecided_between(self) -> None:
        state = _StubState()
        bank = full_coverage_bank()
        report = build_final_report(state, bank=bank)
        self.assertEqual(report.outcome, "undecided")
        self.assertIsNone(report.type_code)
        self.assertIsNone(report.undecided_between)

    def test_answered_contrast_probe_id_is_excluded_from_uncovered_contrasts(self) -> None:
        judgement = _judgement("ILI", "LII", "EIE", top1_score=0.8, top2_score=0.5)
        progress = _StubProgress(answered_probe_ids=("contrast_top2",))
        state = _StubState(judgements=(judgement, judgement), progress=progress)
        contrast_item = contrast_probe_for_pair("ILI", "LII")
        bank = full_coverage_bank(extra_contrasts=[contrast_item])
        report = build_final_report(state, bank=bank)
        contrast_key = next(item for item in bank.items if item.item_id == "contrast_top2").contrast_key
        self.assertNotIn(contrast_key, report.uncovered_contrasts)


if __name__ == "__main__":
    unittest.main()
