import json
from pathlib import Path
import unittest

from socionics_agent import model_a
from socionics_agent.constants import SOCIONICS_TYPES
from socionics_agent.knowledge.corpus import ALLOWED_SOURCES, build_corpus, corpus_digest

ROOT = Path(__file__).resolve().parents[1]


class CorpusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.passages = build_corpus()

    def test_sources_allowlisted_and_ids_unique(self):
        for p in self.passages:
            self.assertIn(p.source, ALLOWED_SOURCES)
            self.assertNotIn("question-banks/sources", p.source)
        ids = [p.id for p in self.passages]
        self.assertEqual(len(ids), len(set(ids)))

    def test_no_probe_prompt_or_original_text(self):
        bank = json.loads((ROOT / "data/question-banks/probes.v0.1.json").read_text(encoding="utf-8"))
        blob = "\n".join(p.text for p in self.passages)
        checked = 0
        for item in bank["items"]:
            for text in (item["prompt_zh"], item["source"].get("original_text_en")):
                if text:
                    checked += 1
                    self.assertNotIn(text, blob)
        self.assertGreater(checked, 0)

    def test_no_provenance_fields(self):
        for p in self.passages:
            if p.source.startswith("data/rules/"):
                for key in ("source_document", "source_class", "type_membership_source"):
                    self.assertNotIn(key, p.text)
                self.assertNotIn("docx", p.text)

    def test_digest_stable(self):
        self.assertEqual(corpus_digest(build_corpus()), corpus_digest(build_corpus()))

    def test_type_profiles_match_model_a(self):
        profiles = {p.id: p for p in self.passages if p.id.startswith("type:")}
        self.assertEqual(len(profiles), 16)
        for code in SOCIONICS_TYPES:
            text = profiles[f"type:{code}"].text
            for position, element in zip(model_a.POSITIONS, model_a.stack(code)):
                self.assertIn(f"{position}（", text)
                self.assertRegex(text, rf"{position}（[^）]+）: {element}\n|{position}（[^）]+）: {element}$")


if __name__ == "__main__":
    unittest.main()
