import unittest

from socionics_agent.knowledge import tools


class ToolsTest(unittest.TestCase):
    def test_search_deterministic_and_clamped(self):
        first = tools.search_theory("Ni 在创造位")
        self.assertEqual(first, tools.search_theory("Ni 在创造位"))
        self.assertEqual(len(first["passages"]), 5)
        self.assertEqual(len(tools.search_theory("元素", k=99)["passages"]), 10)
        self.assertEqual(len(tools.search_theory("元素", k=0)["passages"]), 1)
        self.assertEqual(tools.search_theory("")["passages"], [])

    def test_chinese_position_query(self):
        ids = [p["id"] for p in tools.search_theory("Ni 在创造位")["passages"]]
        self.assertTrue(any(i == "rules:model-a/position/creative" or i.startswith("type:") for i in ids), ids)

    def test_get_element(self):
        ids = [p["id"] for p in tools.get_element("Ti")["passages"]]
        self.assertEqual(ids[0], "rules:information-theory/element/Ti")
        self.assertEqual(len(ids), 2)
        self.assertIn("error", tools.get_element("Xx"))

    def test_get_position(self):
        self.assertEqual(tools.get_model_a_position("leading")["passages"][0]["id"], "rules:model-a/position/leading")
        self.assertIn("error", tools.get_model_a_position("first"))

    def test_get_type(self):
        text = tools.get_type_profile("EIE")["passages"][0]["text"]
        self.assertIn("leading（主导）: Fe", text)
        self.assertIn("error", tools.get_type_profile("ZZZ"))


if __name__ == "__main__":
    unittest.main()

    def test_probe_intents_never_return_prompt_wording(self):
        from socionics_agent.probe_bank import load_probe_bank

        bank = load_probe_bank()
        result = tools.probe_intents(element="Ne", limit=10)
        self.assertTrue(result["intents"])
        text = str(result)
        for item in bank.items:
            self.assertNotIn(item.prompt_zh, text)
        for entry in result["intents"]:
            self.assertEqual(entry["element"], "Ne")
            self.assertTrue(entry["markers"])
            self.assertNotIn("prompt_zh", entry)

    def test_probe_intents_filters_and_validates(self):
        contrast = tools.probe_intents(contrast="Ti:vulnerable_vs_suggestive")["intents"]
        self.assertTrue(contrast)
        self.assertTrue(all(i["contrast"] == "Ti:vulnerable_vs_suggestive" for i in contrast))
        self.assertEqual(len(tools.probe_intents(limit=99)["intents"]), 10)
        self.assertIn("error", tools.probe_intents(element="Xx"))
        self.assertIn("error", tools.probe_intents(contrast="nope"))
        self.assertIn("error", tools.probe_intents(limit="x"))
