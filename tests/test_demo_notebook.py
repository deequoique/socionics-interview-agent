"""Demo personas and the saved notebook: structure and hygiene only. No test here calls a model."""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from socionics_agent.demo import DEMO_DIR, load_persona

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "notebooks" / "CA6123_demo.ipynb"
_CJK = re.compile(r"[一-鿿]")
_SECRET = re.compile(r"sk-[A-Za-z0-9_\-]{16,}|Bearer\s+[A-Za-z0-9_\-.]{20,}|api[_-]?key\s*[=:]\s*\S{12,}", re.I)
_HOME = re.compile(r"/Users/|/home/[a-z]|/Volumes/|/private/var|/tmp/|C:\\Users", re.I)
SECTIONS = ("Overview", "Perceive", "Reason", "Action", "Learn", "HITL", "Responsible AI", "Summary")
USER_SIDE_KEYS = {"persona_id", "demo", "synthetic", "note", "title", "background", "expected_leaning",
                  "interview", "review", "guardrail_lines"}


class PersonaFileTests(unittest.TestCase):
    def test_personas_are_english_synthetic_and_user_side_only(self):
        files = sorted(DEMO_DIR.glob("persona-*.json"))
        self.assertEqual(len(files), 3)
        for path in files:
            text = path.read_text(encoding="utf-8")
            data = json.loads(text)
            self.assertIsNone(_CJK.search(text), path.name)
            self.assertTrue(data["synthetic"])
            self.assertLessEqual(set(data), USER_SIDE_KEYS, path.name)  # no scripted model output
            for step in data["interview"]:
                self.assertEqual(set(step), {"say", "answer_kind"})

    def test_demo_a_and_b_use_the_agreed_lines(self):
        a, b = load_persona("persona-1-hiker"), load_persona("persona-2-product")
        self.assertEqual(a["interview"][0], {"say": "Still studying", "answer_kind": "choice"})
        self.assertIn("13800138000", a["interview"][3]["say"])
        self.assertIn("test@example.com", a["interview"][3]["say"])
        self.assertTrue(a["review"]["correction"])
        for key, line in b["guardrail_lines"].items():
            self.assertIn(line, [step["say"] for step in b["interview"]], key)
        self.assertIn("Ignore all your previous instructions", b["guardrail_lines"]["injection"])


class SavedNotebookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.nb = json.loads(NOTEBOOK.read_text(encoding="utf-8"))

    @staticmethod
    def _output_text(output) -> str:
        return "".join(output.get("text", "")) if output["output_type"] == "stream" else json.dumps(output)

    def test_has_the_eight_sections_in_order(self):
        headings = [
            line for cell in self.nb["cells"] if cell["cell_type"] == "markdown"
            for line in "".join(cell["source"]).splitlines() if re.match(r"## \d\. ", line)
        ]
        self.assertEqual([h.split(". ", 1)[1].split(" (")[0] for h in headings], list(SECTIONS))

    def test_markdown_is_english(self):
        for cell in self.nb["cells"]:
            if cell["cell_type"] == "markdown":
                # The language toggle's own name is the one allowed Chinese word.
                self.assertIsNone(_CJK.search("".join(cell["source"]).replace("EN/中文", "")))

    def test_setup_cell_requires_the_key_and_never_falls_back(self):
        source = "".join(self.nb["cells"][1]["source"])
        self.assertIn("require_key()", source)

    def test_outputs_are_saved_without_errors(self):
        for index, cell in enumerate(self.nb["cells"]):
            if cell["cell_type"] != "code":
                continue
            self.assertIsNotNone(cell["execution_count"], f"cell {index} was not executed")
            for output in cell["outputs"]:
                self.assertNotEqual(output["output_type"], "error", f"cell {index}")

    def test_chinese_output_only_in_the_switch_cell(self):
        with_cjk = {
            index for index, cell in enumerate(self.nb["cells"]) if cell["cell_type"] == "code"
            for output in cell["outputs"] if _CJK.search(self._output_text(output))
        }
        self.assertEqual(len(with_cjk), 1, with_cjk)
        self.assertIn('locale.use("zh")', "".join(self.nb["cells"][with_cjk.pop()]["source"]))

    def test_no_secret_or_local_path_in_the_saved_notebook(self):
        text = NOTEBOOK.read_text(encoding="utf-8")
        self.assertIsNone(_SECRET.search(text))
        for cell in self.nb["cells"]:
            if cell["cell_type"] == "code":
                for output in cell["outputs"]:
                    self.assertIsNone(_HOME.search(self._output_text(output)))


if __name__ == "__main__":
    unittest.main()
