"""Evaluation scripts run on the Chinese corpus, so they pin the language
default to zh before any localized module is consulted."""

from __future__ import annotations

from pathlib import Path
import re
import unittest

_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
_LINE = 'os.environ.setdefault("SOCIONICS_LANGUAGE", "zh")'
# Scripts with no dependency on the package (plain fetch/parse helpers).
_EXEMPT = {"fetch_augusta_source.py", "extract_augusta_items.py"}


class ScriptLanguageDefaultTests(unittest.TestCase):
    def test_every_package_using_script_pins_zh(self):
        checked = 0
        for path in sorted(_SCRIPTS.glob("*.py")):
            if path.name in _EXEMPT:
                continue
            text = path.read_text(encoding="utf-8")
            self.assertIn(_LINE, text, f"{path.name} must default SOCIONICS_LANGUAGE to zh")
            first_import = re.search(r"^\s*(from|import) socionics_agent", text, re.M)
            if first_import:
                self.assertLess(text.index(_LINE), first_import.start(), path.name)
            checked += 1
        self.assertGreaterEqual(checked, 9)
