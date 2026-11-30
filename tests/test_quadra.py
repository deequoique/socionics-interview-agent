from __future__ import annotations

import unittest

from socionics_agent.quadra import QuadraRules, QuadraSignal
from socionics_agent.errors import ValidationError


class QuadraRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = QuadraRules()

    def test_registry_contains_all_four_quadras_and_all_types(self) -> None:
        self.assertEqual(
            self.rules.registry["type_membership"],
            {
                "Alpha": ["ILE", "LII", "ESE", "SEI"],
                "Beta": ["EIE", "LSI", "SLE", "IEI"],
                "Gamma": ["LIE", "ILI", "SEE", "ESI"],
                "Delta": ["LSE", "SLI", "EII", "IEE"],
            },
        )
        self.assertEqual(self.rules.quadra_for_type("EIE"), "Beta")
        self.assertEqual(self.rules.quadra_for_type("SLI"), "Delta")

    def test_three_axis_signals_produce_high_confidence_alpha(self) -> None:
        signals = [
            QuadraSignal("quadra.object_vs_relation", "positive", "strong", "q01"),
            QuadraSignal("quadra.affect_atmosphere", "positive", "moderate", "q02"),
            QuadraSignal("quadra.decision_tempo", "positive", "moderate", "q03"),
        ]
        result = self.rules.evaluate(signals, candidate_ranking=["ILE"])
        self.assertEqual(result.top_quadra, "Alpha")
        self.assertEqual(result.candidate_quadra, "Alpha")
        self.assertEqual(result.confidence, "high")
        self.assertEqual(result.status, "consistent")
        self.assertTrue(result.consistent)

    def test_language_and_type_quadra_conflict_is_explicit(self) -> None:
        signals = [
            QuadraSignal("quadra.object_vs_relation", "negative", "strong", "q01"),
            QuadraSignal("quadra.affect_atmosphere", "positive", "strong", "q02"),
            QuadraSignal("quadra.decision_tempo", "negative", "strong", "q03"),
        ]
        result = self.rules.evaluate(signals, candidate_ranking=["ILE"])
        self.assertEqual(result.top_quadra, "Beta")
        self.assertEqual(result.candidate_quadra, "Alpha")
        self.assertEqual(result.status, "conflict")
        self.assertFalse(result.consistent)
        self.assertFalse(result.gate_eligible)
        self.assertIn("top_type_quadra_disagrees_with_language_quadra", result.conflict_reasons)

    def test_single_axis_or_single_question_stays_low_confidence(self) -> None:
        result = self.rules.evaluate(
            [QuadraSignal("quadra.affect_atmosphere", "positive", "strong", "q01")],
            candidate_ranking=["EIE"],
        )
        self.assertEqual(result.confidence, "low")
        self.assertEqual(result.status, "provisional")
        self.assertIsNone(result.consistent)

    def test_unknown_and_unregistered_signals_do_not_create_a_conclusion(self) -> None:
        result = self.rules.evaluate(
            [
                QuadraSignal("quadra.affect_atmosphere", "unknown", "strong", "q01"),
                {"axis_id": "future.axis", "polarity": "positive", "source_question_id": "q02"},
            ]
        )
        self.assertEqual(result.status, "insufficient_evidence")
        self.assertIsNone(result.top_quadra)
        self.assertIn("unregistered_axis:future.axis", result.conflict_reasons)

    def test_opposed_axis_evidence_prevents_high_confidence(self) -> None:
        result = self.rules.evaluate(
            [
                QuadraSignal("quadra.object_vs_relation", "positive", "strong", "q01"),
                QuadraSignal("quadra.object_vs_relation", "negative", "strong", "q02"),
                QuadraSignal("quadra.affect_atmosphere", "positive", "strong", "q03"),
                QuadraSignal("quadra.decision_tempo", "positive", "strong", "q04"),
            ],
            candidate_ranking=["ILE"],
        )
        self.assertEqual(result.status, "conflict")
        self.assertNotEqual(result.confidence, "high")
        self.assertTrue(result.gate_eligible)
        self.assertIn("opposed_axis_evidence:quadra.object_vs_relation", result.conflict_reasons)

    def test_registry_rejects_incomplete_type_mapping(self) -> None:
        registry = dict(self.rules.registry)
        registry["type_membership"] = dict(registry["type_membership"])
        registry["type_membership"]["Alpha"] = ["ILE"]
        with self.assertRaises(ValidationError):
            QuadraRules(registry=registry)


if __name__ == "__main__":
    unittest.main()
