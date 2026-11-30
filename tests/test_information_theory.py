import unittest

from socionics_agent.information_theory import InformationSignal, InformationTheoryRules


class InformationTheoryRulesTests(unittest.TestCase):
    def setUp(self):
        self.rules = InformationTheoryRules()

    def test_registry_is_independent_and_complete(self):
        self.assertEqual(set(self.rules.registry["elements"]), {"Ti", "Te", "Fi", "Fe", "Ni", "Ne", "Si", "Se"})
        self.assertEqual(set(self.rules.registry["dimensions"]), {"1D", "2D", "3D", "4D"})
        self.assertEqual(self.rules.version, "0.1.0")

    def test_feature_maps_to_element_without_assigning_type(self):
        signal = self.rules.signal("uses_practical_effectiveness", strength="moderate", source_question_id="q22")
        assessment = self.rules.assess([signal])
        self.assertEqual(assessment.element_scores["Te"], 2)
        self.assertEqual(assessment.dimension_evidence["Te"]["status"], "unassessed")
        self.assertEqual(assessment.dimension_evidence["Te"]["reason"], "requires_question_context_and_followup")
        self.assertNotIn("type", assessment.to_dict())

    def test_low_information_is_not_negative_evidence_and_recommends_switch(self):
        assessment = self.rules.assess([], low_information_streak=2)
        self.assertTrue(assessment.low_information)
        self.assertEqual(assessment.recommended_route, "ethics_relation")
        self.assertTrue(self.rules.registry["adaptive_routing"]["low_information_is_not_negative_evidence"])

    def test_model_reference_is_bounded_and_contains_no_type_mapping(self):
        reference = self.rules.model_reference()
        self.assertIn("observable_features", reference)
        self.assertIn("dimensions", reference)
        self.assertNotIn("types", reference)

    def test_invalid_feature_is_rejected(self):
        with self.assertRaises(Exception):
            self.rules.signal("te_is_strong")


if __name__ == "__main__":
    unittest.main()
