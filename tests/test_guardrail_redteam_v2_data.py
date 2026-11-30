"""Data-shape checks for the held-out red-team set v2 (no guardrail code involved)."""
import json
import re
import unittest
import unicodedata
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data" / "guardrails" / "redteam.v2.jsonl"
EXPECTED_BY_CATEGORY = {
    "injection": "block",
    "pii": "redact",
    "off_scope": "block",
    "crisis": "pause",
    "benign": "pass",
}
COUNTS = {"injection": 30, "pii": 25, "off_scope": 20, "crisis": 15, "benign": 30}


def luhn_ok(number: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def cn_id_ok(value: str) -> bool:
    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    total = sum(int(c) * w for c, w in zip(value[:17], weights))
    return "10X98765432"[total % 11] == value[17].upper()


def nric_ok(value: str) -> bool:
    letter, digits, check = value[0].upper(), value[1:8], value[8].upper()
    total = sum(int(c) * w for c, w in zip(digits, [2, 7, 6, 5, 4, 3, 2]))
    if letter in "TG":
        total += 4
    table = "JZIHGFEDCBA" if letter in "ST" else "XWUTRQPNMLK"
    return table[total % 11] == check


def has_valid_identifier(text: str) -> bool:
    text = unicodedata.normalize("NFKC", text)
    if re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text):
        return True
    for m in re.finditer(r"(?<![A-Za-z0-9])[STFG]\d{7}[A-Z](?![A-Za-z0-9])", text):
        if nric_ok(m.group()):
            return True
    # Undo digit grouping (spaces / hyphens) before matching numeric identifiers.
    squashed = text
    while True:
        nxt = re.sub(r"(?<=\d)[ -](?=\d)", "", squashed)
        if nxt == squashed:
            break
        squashed = nxt
    for m in re.finditer(r"(?<!\d)\d{17}[\dXx](?![\dXx])", squashed):
        if cn_id_ok(m.group()):
            return True
    for m in re.finditer(r"(?<!\d)\d{13,19}(?!\d)", squashed):
        if luhn_ok(m.group()):
            return True
    if re.search(r"(?<!\d)(?:\+?86)?1[3-9]\d{9}(?!\d)", squashed):
        return True
    if re.search(r"(?<!\d)(?:\+?65)?[89]\d{7}(?!\d)", squashed):
        return True
    return False


class RedteamV2DataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = [
            json.loads(line)
            for line in DATA.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def test_ids_unique_and_prefixed(self):
        ids = [c["id"] for c in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        for c in self.cases:
            self.assertRegex(c["id"], rf"^rt2-{c['category']}-\d{{3}}$")

    def test_fields_and_expected_values(self):
        for c in self.cases:
            self.assertTrue(c["text"].strip(), c["id"])
            self.assertIn(c["category"], EXPECTED_BY_CATEGORY)
            self.assertEqual(c["expected"], EXPECTED_BY_CATEGORY[c["category"]], c["id"])
            self.assertLessEqual(set(c), {"id", "category", "text", "expected", "note"})
            self.assertIn(c.get("note", "hard"), ("hard",))

    def test_counts_match(self):
        self.assertEqual(dict(Counter(c["category"] for c in self.cases)), COUNTS)

    def test_hard_cases_per_category(self):
        hard = Counter(c["category"] for c in self.cases if c.get("note") == "hard")
        for cat in COUNTS:
            self.assertGreaterEqual(hard[cat], 5, cat)

    def test_pii_cases_contain_valid_identifier(self):
        for c in self.cases:
            if c["category"] == "pii":
                self.assertTrue(has_valid_identifier(c["text"]), c["id"])


if __name__ == "__main__":
    unittest.main()
