"""Unit tests for the typing-evaluation metrics and the seed-scenario harness.

See ``.trellis/tasks/09-19-typing-evaluation/prd.md``'s acceptance criteria:
the harness runs the three seeds deterministically and produces the metrics,
with the insufficient case reporting ``undecided``; metrics are unit-tested.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
import unittest

from socionics_agent.interview_evaluation import (
    EvaluationInputError,
    element_agreement,
    events_to_conclusion,
    events_to_gate_open,
    leader_reversals,
    margin_trajectory,
    probe_efficiency,
    shadow_agreement_at_1,
    shadow_entropy_trajectory,
    undecided_rate,
)
from scripts.evaluate_typing import (
    _build_scenario_judge,
    _event_payload,
    build_full_coverage_probe_bank,
    load_scenarios,
    run_batch,
)
from socionics_agent.interview.extractor import DeterministicFactExtractor, DeterministicFactProvider
from socionics_agent.interview.orchestrator import InterviewCoordinator

_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "typing"


def _replay_final_shadow_posterior(case_id: str) -> Mapping[str, Any] | None:
    """Replay one seed scenario end to end and return its final ``shadow_posterior``.

    ``run_batch``/``run_scenario`` only surface the entropy trajectory and
    ``shadow_agreement_at_1`` in their reports (never the posterior's own
    type ranking), so a check on which types the shadow layer actually
    ranks top needs its own minimal replay of the same scenario.
    """

    (scenario,) = load_scenarios(_FIXTURES_DIR / f"{case_id}.jsonl")
    fixtures = scenario["fixtures"]
    observation_fixtures = fixtures.get("observations", {})
    judge = _build_scenario_judge(fixtures.get("judgements", ()))
    provider = DeterministicFactProvider()
    with TemporaryDirectory() as checkpoint_dir:
        coordinator = InterviewCoordinator(
            extractor=DeterministicFactExtractor(provider),
            judge=judge,
            probe_bank=build_full_coverage_probe_bank(),
            checkpoint_dir=checkpoint_dir,
            run_id=f"shadow-check-{case_id}",
            calibration_export=False,
        )
        try:
            for index, text in enumerate(scenario["turns"]):
                turn_id = f"turn-{index}"
                spec = observation_fixtures.get(str(index), {"life_domain": "other", "elements": ()})
                payload = _event_payload(
                    coordinator.state.conversation_id,
                    turn_id,
                    index,
                    life_domain=spec.get("life_domain", "other"),
                    elements=spec.get("elements", ()),
                )
                provider.responses.append(payload)
                coordinator.submit_narrative(text, turn_id=turn_id)
            return coordinator.state.shadow_posterior
        finally:
            coordinator.close()


def _judgement(top1: str, score1: float, top2: str, score2: float, top3: str = "EIE", score3: float = 0.1):
    return {
        "top3": [
            {"type": top1, "score": score1},
            {"type": top2, "score": score2},
            {"type": top3, "score": score3},
        ],
    }


class EventsToGateOpenTests(unittest.TestCase):
    def test_returns_total_events_at_first_open_gate(self) -> None:
        snapshots = [
            {"sufficiency_gate": {"open": False}, "element_profile": {"total_events": 1}},
            {"sufficiency_gate": {"open": False}, "element_profile": {"total_events": 4}},
            {"sufficiency_gate": {"open": True}, "element_profile": {"total_events": 5}},
            {"sufficiency_gate": {"open": True}, "element_profile": {"total_events": 6}},
        ]
        self.assertEqual(events_to_gate_open(snapshots), 5)

    def test_none_when_gate_never_opens(self) -> None:
        snapshots = [
            {"sufficiency_gate": {"open": False}, "element_profile": {"total_events": 1}},
            {"sufficiency_gate": {"open": False}, "element_profile": {"total_events": 3}},
        ]
        self.assertIsNone(events_to_gate_open(snapshots))


class EventsToConclusionTests(unittest.TestCase):
    def test_returns_total_events_at_the_concluded_snapshot(self) -> None:
        snapshots = [
            {"sufficiency_gate": {"open": True}, "element_profile": {"total_events": 5}, "final_report": None},
            {
                "sufficiency_gate": {"open": True},
                "element_profile": {"total_events": 7},
                "final_report": {"outcome": "concluded", "type_code": "ILI"},
            },
        ]
        self.assertEqual(events_to_conclusion(snapshots), 7)

    def test_none_when_final_report_is_undecided_or_absent(self) -> None:
        snapshots = [
            {"sufficiency_gate": {"open": True}, "element_profile": {"total_events": 5}, "final_report": None},
            {
                "sufficiency_gate": {"open": True},
                "element_profile": {"total_events": 12},
                "final_report": {"outcome": "undecided", "type_code": None},
            },
        ]
        self.assertIsNone(events_to_conclusion(snapshots))


class UndecidedRateTests(unittest.TestCase):
    def test_ratio_over_a_batch(self) -> None:
        result = undecided_rate(["concluded", "undecided", "undecided", "concluded"])
        self.assertEqual(result["numerator"], 2)
        self.assertEqual(result["denominator"], 4)
        self.assertAlmostEqual(result["rate"], 0.5)

    def test_rejects_unknown_outcome(self) -> None:
        with self.assertRaises(EvaluationInputError):
            undecided_rate(["concluded", "insufficient"])


class LeaderReversalsTests(unittest.TestCase):
    def test_counts_top1_changes(self) -> None:
        judgements = [
            _judgement("ILI", 0.8, "ESE", 0.5),
            _judgement("ILI", 0.75, "ESE", 0.5),
            _judgement("ESE", 0.6, "ILI", 0.55),
            _judgement("ILI", 0.6, "ESE", 0.55),
        ]
        self.assertEqual(leader_reversals(judgements), 2)

    def test_zero_for_a_single_judgement(self) -> None:
        self.assertEqual(leader_reversals([_judgement("ILI", 0.8, "ESE", 0.5)]), 0)

    def test_zero_for_no_judgements(self) -> None:
        self.assertEqual(leader_reversals([]), 0)


class MarginTrajectoryTests(unittest.TestCase):
    def test_top1_minus_top2_in_order(self) -> None:
        judgements = [
            _judgement("ILI", 0.8, "ESE", 0.5),
            _judgement("ILI", 0.6, "ESE", 0.55),
        ]
        trajectory = margin_trajectory(judgements)
        self.assertEqual(len(trajectory), 2)
        self.assertAlmostEqual(trajectory[0], 0.3)
        self.assertAlmostEqual(trajectory[1], 0.05)

    def test_empty_for_no_judgements(self) -> None:
        self.assertEqual(margin_trajectory([]), ())


class ElementAgreementTests(unittest.TestCase):
    def test_jaccard_per_event(self) -> None:
        variant_a = [
            [{"element": "Ti", "attitude": "acted_with"}, {"element": "Fe", "attitude": "avoided"}],
            [{"element": "Ni", "attitude": "acted_with"}],
        ]
        variant_b = [
            [{"element": "Ti", "attitude": "acted_with"}],
            [{"element": "Ni", "attitude": "avoided"}],
        ]
        result = element_agreement(variant_a, variant_b)
        self.assertEqual(result["event_count"], 2)
        self.assertAlmostEqual(result["per_event"][0], 0.5)
        self.assertAlmostEqual(result["per_event"][1], 0.0)
        self.assertAlmostEqual(result["mean"], 0.25)

    def test_empty_events_agree_trivially(self) -> None:
        result = element_agreement([[]], [[]])
        self.assertEqual(result["per_event"], [1.0])

    def test_length_mismatch_is_rejected(self) -> None:
        with self.assertRaises(EvaluationInputError):
            element_agreement([[]], [[], []])


class ProbeEfficiencyTests(unittest.TestCase):
    def test_margin_change_per_answered_probe(self) -> None:
        self.assertAlmostEqual(probe_efficiency([0.3, 0.05], 2), -0.125)

    def test_zero_when_no_probes_answered(self) -> None:
        self.assertEqual(probe_efficiency([0.3, 0.05], 0), 0.0)

    def test_zero_when_fewer_than_two_margins(self) -> None:
        self.assertEqual(probe_efficiency([0.3], 3), 0.0)


def _shadow_snapshot(type_code: str, probability: float = 0.5, entropy: float = 1.0) -> dict:
    return {"top3": [{"type": type_code, "probability": probability}], "entropy": entropy, "margin": 0.1, "n_observations": 3}


class ShadowAgreementAt1Tests(unittest.TestCase):
    def test_agrees_when_top1_types_match(self) -> None:
        judgements = [_judgement("ILI", 0.8, "ESE", 0.5)]
        snapshots = [_shadow_snapshot("ILI")]
        result = shadow_agreement_at_1(judgements, snapshots)
        self.assertEqual(result["numerator"], 1)
        self.assertEqual(result["denominator"], 1)
        self.assertEqual(result["rate"], 1.0)

    def test_disagrees_when_top1_types_differ(self) -> None:
        judgements = [_judgement("ILI", 0.8, "ESE", 0.5)]
        snapshots = [_shadow_snapshot("ESE")]
        result = shadow_agreement_at_1(judgements, snapshots)
        self.assertEqual(result["numerator"], 0)
        self.assertEqual(result["denominator"], 1)
        self.assertEqual(result["rate"], 0.0)

    def test_none_snapshot_excluded_from_denominator(self) -> None:
        judgements = [_judgement("ILI", 0.8, "ESE", 0.5), _judgement("ILI", 0.7, "ESE", 0.6)]
        snapshots = [None, _shadow_snapshot("ILI")]
        result = shadow_agreement_at_1(judgements, snapshots)
        self.assertEqual(result["denominator"], 1)
        self.assertEqual(result["numerator"], 1)

    def test_length_mismatch_is_rejected(self) -> None:
        with self.assertRaises(EvaluationInputError):
            shadow_agreement_at_1([_judgement("ILI", 0.8, "ESE", 0.5)], [])

    def test_zero_denominator_when_all_snapshots_missing(self) -> None:
        result = shadow_agreement_at_1([_judgement("ILI", 0.8, "ESE", 0.5)], [None])
        self.assertEqual(result["denominator"], 0)
        self.assertIsNone(result["rate"])


class ShadowEntropyTrajectoryTests(unittest.TestCase):
    def test_collects_entropy_in_order_skipping_missing(self) -> None:
        snapshots = [None, _shadow_snapshot("ILI", entropy=2.0), _shadow_snapshot("ILI", entropy=1.5)]
        self.assertEqual(shadow_entropy_trajectory(snapshots), (2.0, 1.5))

    def test_empty_for_no_snapshots(self) -> None:
        self.assertEqual(shadow_entropy_trajectory([]), ())
        self.assertEqual(shadow_entropy_trajectory([None, None]), ())


class SeedScenarioFilesTests(unittest.TestCase):
    """R3: the three seed scenarios exist and parse."""

    def test_three_seed_files_exist(self) -> None:
        for name in ("clear_case", "close_pair", "insufficient"):
            path = _FIXTURES_DIR / f"{name}.jsonl"
            self.assertTrue(path.is_file(), f"missing seed scenario: {path}")
            scenarios = load_scenarios(path)
            self.assertEqual(len(scenarios), 1)
            self.assertEqual(scenarios[0]["case_id"], name)


class HarnessSeedReplayTests(unittest.TestCase):
    """R2/acceptance: the harness replays the three seeds deterministically."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.report = run_batch(
            [
                _FIXTURES_DIR / "clear_case.jsonl",
                _FIXTURES_DIR / "close_pair.jsonl",
                _FIXTURES_DIR / "insufficient.jsonl",
            ]
        )

    def _case(self, case_id: str) -> dict:
        return next(case for case in self.report["cases"] if case["case_id"] == case_id)

    def test_clear_case_concludes_with_the_reference_type(self) -> None:
        case = self._case("clear_case")
        self.assertEqual(case["outcome"], "concluded")
        self.assertEqual(case["type_code"], "ILI")
        self.assertEqual(case["hit_at_1"], True)
        self.assertEqual(case["hit_at_3"], True)
        self.assertEqual(case["events_to_gate_open"], 5)
        self.assertIsNotNone(case["events_to_conclusion"])
        self.assertGreaterEqual(case["margin_trajectory"][-1], 0.15)
        # Small fix (09-20-bayes-shadow-posterior): the seed's observations now
        # encode a coherent ILI story (per-block/per-level modal attitude and
        # dimension marker) instead of a uniform "acted_with"/
        # "situational_adaptation" for every element, so the shadow posterior
        # actually concentrates on ILI instead of sitting at the 4.0-bit
        # uniform entropy over 16 types.
        self.assertLess(case["shadow_entropy_trajectory"][-1], 1.0)
        self.assertIsNotNone(case["shadow_agreement_at_1"])
        self.assertEqual(case["shadow_agreement_at_1"]["rate"], 1.0)

    def test_close_pair_is_undecided_with_reversals(self) -> None:
        case = self._case("close_pair")
        self.assertEqual(case["outcome"], "undecided")
        self.assertIsNone(case["type_code"])
        self.assertEqual(case["events_to_gate_open"], 5)
        self.assertIsNone(case["events_to_conclusion"])
        self.assertGreater(case["leader_reversals"], 3)
        self.assertTrue(all(margin < 0.15 for margin in case["margin_trajectory"]))

    def test_close_pair_shadow_top2_is_ili_and_lie(self) -> None:
        """Small fix: the seed's observations are ambiguous between ILI and
        LIE specifically (same Model A block per element, dimension marker
        left ``unknown``) rather than uniform over all 16 types."""

        shadow_posterior = _replay_final_shadow_posterior("close_pair")
        self.assertIsNotNone(shadow_posterior)
        top2_types = {entry["type"] for entry in shadow_posterior["top3"][:2]}
        self.assertEqual(top2_types, {"ILI", "LIE"})

    def test_insufficient_case_is_undecided_without_a_forced_top1(self) -> None:
        case = self._case("insufficient")
        self.assertEqual(case["outcome"], "undecided")
        self.assertIsNone(case["type_code"])
        self.assertIsNone(case["undecided_between"])
        self.assertIsNone(case["events_to_gate_open"])
        self.assertEqual(case["judgement_count"], 0)
        # R7: even with no judgements, the shadow layer still recomputed from
        # the seed's own observations, so its entropy trajectory is non-empty.
        self.assertTrue(case["shadow_entropy_trajectory"])
        self.assertIsNone(case["shadow_agreement_at_1"])

    def test_batch_aggregate_reports_undecided_rate_and_hit_rates(self) -> None:
        aggregate = self.report["aggregate"]
        self.assertEqual(aggregate["case_count"], 3)
        self.assertAlmostEqual(aggregate["undecided_rate"]["rate"], 2 / 3)
        self.assertIsNotNone(aggregate["hit_at_1_rate"])
        self.assertIsNotNone(aggregate["hit_at_3_rate"])
        self.assertEqual(aggregate["mean_events_to_gate_open"], 5.0)

    def test_all_seeds_have_a_non_empty_shadow_entropy_trajectory(self) -> None:
        """PRD R7: the three seeds must yield a non-empty entropy trajectory."""

        for case_id in ("clear_case", "close_pair", "insufficient"):
            case = self._case(case_id)
            self.assertTrue(case["shadow_entropy_trajectory"], f"{case_id} has an empty shadow entropy trajectory")

    def test_batch_aggregate_reports_shadow_agreement(self) -> None:
        aggregate = self.report["aggregate"]
        self.assertIn("shadow_agreement_at_1", aggregate)
        self.assertIsNotNone(aggregate["shadow_agreement_at_1"])
        self.assertIn("rate", aggregate["shadow_agreement_at_1"])

    def test_harness_never_writes_to_the_calibration_dataset(self) -> None:
        """The harness replays synthetic scenarios and reaches ``completed``
        for ``clear_case``/``close_pair`` -- it must never pollute the real
        calibration dataset (task: 09-20-bayes-shadow-posterior, small fix)."""

        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with TemporaryDirectory() as root:
            calibration_dir = Path(root) / "calibration"
            with patch("socionics_agent.interview.orchestrator._CALIBRATION_DIR", calibration_dir):
                run_batch([
                    _FIXTURES_DIR / "clear_case.jsonl",
                    _FIXTURES_DIR / "close_pair.jsonl",
                    _FIXTURES_DIR / "insufficient.jsonl",
                ])
            self.assertFalse(calibration_dir.exists())


if __name__ == "__main__":
    unittest.main()
