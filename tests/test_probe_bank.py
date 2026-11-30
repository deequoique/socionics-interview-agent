import json
import tempfile
import unittest
from pathlib import Path

from scripts.build_probe_bank import build_bank
from socionics_agent.errors import ValidationError
from socionics_agent.label_safety import contains_probe_label_leak, contains_type_label
from socionics_agent.probe_bank import (
    CONTRAST_KEYS,
    EXPECTED_PROBE_BANK_SHA256,
    ProbeBank,
    load_probe_bank,
)
from socionics_agent.theory_vocab import ATTITUDES, DIMENSION_MARKERS, ELEMENTS


def _fixture_item(**overrides):
    base = {
        "item_id": "probe_fixture_element_01",
        "role": "element_probe",
        "element": "Se",
        "contrast": None,
        "attitude_contrast": None,
        "dimension_note": None,
        "prompt_zh": "有没有一次你觉得局面完全在你的掌控之中？",
        "prompt_style": "situational_open",
        "expected_observations": {"markers": ["主动推动局面"]},
        "demands": [],
        "targets_relations": [],
        "source": {
            "origin": "authored",
            "original_id": None,
            "original_lang": "zh",
            "original_text_en": None,
            "licence": "internal",
            "adapted": False,
        },
        "review": {"status": "needs_review", "reviewer": None, "notes": None},
    }
    base.update(overrides)
    return base


def _fixture_contrast_item(**overrides):
    base = {
        "item_id": "probe_fixture_contrast_01",
        "role": "contrast_probe",
        "element": "Se",
        "contrast": {"position_a": "vulnerable", "position_b": "suggestive"},
        "attitude_contrast": {"a": "avoided", "b": "sought_from_others"},
        "dimension_contrast": None,
        "dimension_note": "both 1D",
        "prompt_zh": "有没有一次别人替你拍板、推着事情往前走？",
        "prompt_style": "situational_open",
        "expected_observations": {
            "a": {"attitude": "avoided", "markers": ["回避正面施压"]},
            "b": {"attitude": "sought_from_others", "markers": ["欣赏被推动"]},
        },
        "demands": [],
        "targets_relations": ["quasi_identical", "kindred"],
        "source": {
            "origin": "authored",
            "original_id": None,
            "original_lang": "zh",
            "original_text_en": None,
            "licence": "internal",
            "adapted": False,
        },
        "review": {"status": "needs_review", "reviewer": None, "notes": None},
    }
    base.update(overrides)
    return base


def _fixture_leading_creative_item(**overrides):
    base = {
        "item_id": "probe_fixture_contrast_leading_creative_01",
        "role": "contrast_probe",
        "element": "Ti",
        "contrast": {"position_a": "leading", "position_b": "creative"},
        "attitude_contrast": None,
        "dimension_contrast": {"a": "temporal_framing", "b": "situational_adaptation"},
        "dimension_note": "leading 4D vs creative 3D",
        "prompt_zh": "有没有一次你处理一件事时，既考虑了眼前的做法，也想到了这件事以后会怎么变化？",
        "prompt_style": "situational_open",
        "expected_observations": {
            "a": {"attitude": "acted_with", "markers": ["强调事情会随时间演变"]},
            "b": {"attitude": "acted_with", "markers": ["按当下情况灵活调整做法"]},
        },
        "demands": [],
        "targets_relations": ["mirror"],
        "source": {
            "origin": "authored",
            "original_id": None,
            "original_lang": "zh",
            "original_text_en": None,
            "licence": "internal",
            "adapted": False,
        },
        "review": {"status": "needs_review", "reviewer": None, "notes": None},
    }
    base.update(overrides)
    return base


def _fixture_bank(items):
    return {
        "registry_id": "probe_bank",
        "version": "probes.v0.1",
        "status": "mixed_review",
        "language": "zh-CN",
        "contrast_keys": list(CONTRAST_KEYS),
        "items": items,
    }


class LabelSafetyTests(unittest.TestCase):
    def test_type_code_is_detected(self):
        self.assertTrue(contains_type_label("你是不是ILE"))
        self.assertTrue(contains_probe_label_leak("你是不是ILE"))

    def test_element_code_is_detected(self):
        self.assertTrue(contains_probe_label_leak("这是典型的Se表现"))
        self.assertFalse(contains_type_label("这是典型的Se表现"))

    def test_orientation_terms_are_detected(self):
        self.assertTrue(contains_probe_label_leak("你更偏内向还是外向？"))

    def test_function_word_near_context_is_detected(self):
        self.assertTrue(contains_probe_label_leak("你觉得逻辑功能重要吗？"))
        self.assertTrue(contains_probe_label_leak("你的元素里逻辑占主导吗？"))

    def test_bare_function_word_alone_is_safe(self):
        self.assertFalse(contains_probe_label_leak("你觉得这件事讲逻辑吗？"))
        self.assertFalse(contains_probe_label_leak("你觉得自己是一个有逻辑的人吗？"))


class ProbeBankFixtureValidationTests(unittest.TestCase):
    def test_minimal_valid_bank_loads(self):
        bank = ProbeBank.from_dict(_fixture_bank([_fixture_item(), _fixture_contrast_item()]))
        self.assertEqual(len(bank.items), 2)
        self.assertTrue(bank.digest)

    def test_rejects_element_probe_with_contrast(self):
        item = _fixture_item(contrast={"position_a": "leading", "position_b": "creative"})
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_contrast_probe_missing_attitude_contrast(self):
        # attitude_contrast is None and this fixture's dimension_contrast is
        # also None by default, so both discriminating axes are absent.
        item = _fixture_contrast_item(attitude_contrast=None)
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_nullable_attitude_contrast_with_valid_dimension_contrast_loads(self):
        # Finding B: leading_vs_creative is dimension-discriminated; a null
        # attitude_contrast alongside a valid dimension_contrast must load.
        bank = ProbeBank.from_dict(_fixture_bank([_fixture_leading_creative_item()]))
        self.assertEqual(len(bank.items), 1)
        self.assertIsNone(bank.items[0].attitude_contrast)
        self.assertEqual(
            bank.items[0].dimension_contrast,
            {"a": "temporal_framing", "b": "situational_adaptation"},
        )

    def test_rejects_contrast_probe_missing_both_attitude_and_dimension_contrast(self):
        item = _fixture_contrast_item(attitude_contrast=None, dimension_contrast=None)
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_attitude_contrast_with_equal_poles(self):
        item = _fixture_contrast_item(attitude_contrast={"a": "avoided", "b": "avoided"})
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_dimension_contrast_with_equal_poles(self):
        item = _fixture_leading_creative_item(
            dimension_contrast={"a": "temporal_framing", "b": "temporal_framing"}
        )
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_leading_vs_creative_with_wrong_dimension_contrast(self):
        # Right vocabulary values, wrong pairing for this specific contrast --
        # the loader pins the exact required dimension_contrast for
        # leading_vs_creative rather than accepting any distinct pair.
        item = _fixture_leading_creative_item(
            dimension_contrast={"a": "cites_norms", "b": "precedent_only"}
        )
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_leading_vs_creative_accepts_attitude_contrast_alongside_dimension_contrast(self):
        # Design: leading_vs_creative "allows attitude_contrast null" -- it
        # does not forbid a (distinct) attitude_contrast being present too.
        item = _fixture_leading_creative_item(
            attitude_contrast={"a": "acted_with", "b": "silent_competent"}
        )
        bank = ProbeBank.from_dict(_fixture_bank([item]))
        self.assertEqual(len(bank.items), 1)

    def test_rejects_dimension_contrast_with_invalid_marker(self):
        item = _fixture_leading_creative_item(
            dimension_contrast={"a": "not_a_real_marker", "b": "situational_adaptation"}
        )
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))
        self.assertIn("temporal_framing", DIMENSION_MARKERS)

    def test_rejects_unsupported_contrast_pair(self):
        item = _fixture_contrast_item(contrast={"position_a": "leading", "position_b": "role"})
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_duplicate_item_ids(self):
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([_fixture_item(), _fixture_item()]))

    def test_rejects_demands_on_non_core_24q_item(self):
        item = _fixture_item(demands=["EX"])
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_prompt_zh_containing_type_code(self):
        item = _fixture_item(prompt_zh="你觉得自己是ILE吗？")
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_prompt_zh_containing_element_code(self):
        item = _fixture_item(prompt_zh="你的Se表现在哪里？")
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_element_probe_marker_containing_element_code(self):
        # Finding A: translate_augusta_probes.py previously wrote the bare
        # element code as the only marker; the loader now rejects that.
        item = _fixture_item(expected_observations={"markers": ["Se"]})
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_contrast_probe_marker_containing_type_code(self):
        item = _fixture_contrast_item(
            expected_observations={
                "a": {"attitude": "avoided", "markers": ["你是不是ILE"]},
                "b": {"attitude": "sought_from_others", "markers": ["欣赏被推动"]},
            }
        )
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_marker_containing_bare_leak_word(self):
        item = _fixture_item(expected_observations={"markers": ["这体现了他的功能位"]})
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_marker_ending_with_question_mark(self):
        # B4: a marker names what the ledger records, never a question to
        # ask -- one ending in "?"/"？" reads like a probe, not a label.
        item = _fixture_item(expected_observations={"markers": ["你当时是怎么想的？"]})
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_rejects_marker_over_max_length(self):
        long_marker = "主" * 61
        item = _fixture_item(expected_observations={"markers": [long_marker]})
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([item]))

    def test_marker_at_max_length_loads(self):
        boundary_marker = "主" * 60
        item = _fixture_item(expected_observations={"markers": [boundary_marker]})
        bank = ProbeBank.from_dict(_fixture_bank([item]))
        self.assertEqual(len(bank.items), 1)

    def test_rejects_marker_duplicating_a_prompt_zh_verbatim(self):
        # A marker equal to any item's prompt_zh (not just its own) is the
        # shape of defect B4's leading_vs_creative item: markers that were
        # themselves full alternate prompts.
        other_prompt = "有没有一次你重新组织了做事的方法？"
        other_item = _fixture_item(item_id="probe_fixture_element_02", prompt_zh=other_prompt)
        duplicate_marker_item = _fixture_contrast_item(
            expected_observations={
                "a": {"attitude": "avoided", "markers": [other_prompt]},
                "b": {"attitude": "sought_from_others", "markers": ["欣赏被推动"]},
            }
        )
        with self.assertRaises(ValidationError):
            ProbeBank.from_dict(_fixture_bank([other_item, duplicate_marker_item]))

    def test_select_and_coverage_on_fixture(self):
        items = [_fixture_item(), _fixture_contrast_item()]
        bank = ProbeBank.from_dict(_fixture_bank(items))
        self.assertEqual(
            bank.select("contrast_probe", element="Se", contrast=("vulnerable", "suggestive")),
            (bank.items[1],),
        )
        report = bank.coverage_report()
        self.assertEqual(report.element_probe_counts["Se"], 1)
        self.assertIn("Se:vulnerable_vs_suggestive", report.contrast_counts)
        self.assertEqual(report.contrast_counts["Se:vulnerable_vs_suggestive"], 1)

    def test_task_style_item_loads_but_is_excluded_from_select_by_default(self):
        task_item = _fixture_item(item_id="probe_fixture_task_01", prompt_style="task")
        bank = ProbeBank.from_dict(_fixture_bank([task_item, _fixture_item()]))
        self.assertEqual(len(bank.items), 2)
        default_results = bank.select("element_probe", element="Se")
        self.assertNotIn(task_item["item_id"], {item.item_id for item in default_results})
        included_results = bank.select("element_probe", element="Se", include_tasks=True)
        self.assertIn(task_item["item_id"], {item.item_id for item in included_results})


class BuildProbeBankMarkerLeakTests(unittest.TestCase):
    """Finding A/B follow-up: build_probe_bank.py must fail (non-zero exit,
    i.e. raise here) when a fragment's expected_observations marker leaks a
    label -- exercised through the same ProbeBank.from_dict validation call
    build_probe_bank.py's main() runs before writing anything."""

    def test_build_bank_rejects_leaking_marker_in_augusta_fragment(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            core_24q_path = tmp_path / "24q.fragment.json"
            augusta_path = tmp_path / "augusta.translated.json"
            contrast_path = tmp_path / "contrast.drafted.json"

            core_24q_path.write_text(json.dumps([]), encoding="utf-8")
            leaking_item = _fixture_item(
                item_id="probe_augusta_leak_01",
                expected_observations={"markers": ["典型的Se类型表现"]},
                source={
                    "origin": "augusta_scs_2016",
                    "original_id": "Se-A",
                    "original_lang": "en",
                    "original_text_en": "some source text",
                    "licence": "unstated",
                    "adapted": True,
                },
            )
            augusta_path.write_text(json.dumps([leaking_item]), encoding="utf-8")
            contrast_path.write_text(json.dumps([]), encoding="utf-8")

            payload = build_bank(
                core_24q_path=core_24q_path,
                augusta_path=augusta_path,
                contrast_path=contrast_path,
            )
            with self.assertRaises(ValidationError):
                ProbeBank.from_dict(payload)

    def test_build_bank_rejects_bare_type_word_in_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            core_24q_path = tmp_path / "24q.fragment.json"
            augusta_path = tmp_path / "augusta.translated.json"
            contrast_path = tmp_path / "contrast.drafted.json"

            core_24q_path.write_text(json.dumps([]), encoding="utf-8")
            augusta_path.write_text(json.dumps([]), encoding="utf-8")
            leaking_item = _fixture_leading_creative_item(
                item_id="probe_authored_leak_01",
                expected_observations={
                    "a": {"attitude": "acted_with", "markers": ["强调这是他的功能位"]},
                    "b": {"attitude": "acted_with", "markers": ["按当下情况灵活调整做法"]},
                },
            )
            contrast_path.write_text(json.dumps([leaking_item]), encoding="utf-8")

            payload = build_bank(
                core_24q_path=core_24q_path,
                augusta_path=augusta_path,
                contrast_path=contrast_path,
            )
            with self.assertRaises(ValidationError):
                ProbeBank.from_dict(payload)


class RealProbeBankTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bank = load_probe_bank()

    def test_bank_digest_is_pinned(self):
        self.assertEqual(self.bank.digest, EXPECTED_PROBE_BANK_SHA256)

    def test_item_counts_by_origin(self):
        by_origin = {}
        for item in self.bank.items:
            by_origin.setdefault(item.source.origin, 0)
            by_origin[item.source.origin] += 1
        # core_24q: one fragment per (question, primary_element) pair -- two
        # questions (q06, q14) list two primary elements each, so this is
        # 26, not a flat 24; every one of the 24 questions is still
        # represented (checked separately below). See design.md SS9.
        self.assertGreaterEqual(by_origin.get("core_24q", 0), 24)
        self.assertEqual(by_origin.get("augusta_scs_2016", 0), 40)
        self.assertGreaterEqual(by_origin.get("authored", 0), 96)
        self.assertGreaterEqual(len(self.bank.items), 160)

    def test_core_24q_covers_all_24_questions(self):
        original_ids = {
            item.source.original_id
            for item in self.bank.items
            if item.source.origin == "core_24q"
        }
        self.assertEqual(len(original_ids), 24)

    def test_every_prompt_passes_label_leak_check(self):
        for item in self.bank.items:
            self.assertFalse(
                contains_probe_label_leak(item.prompt_zh),
                msg=f"{item.item_id} leaks a label: {item.prompt_zh!r}",
            )

    def test_select_contrast_probe_for_se_vulnerable_suggestive(self):
        results = self.bank.select("contrast_probe", element="Se", contrast=("vulnerable", "suggestive"))
        self.assertGreaterEqual(len(results), 3)
        for item in results:
            self.assertEqual(item.role, "contrast_probe")
            self.assertEqual(item.element, "Se")

    def test_coverage_report_has_no_under_covered_keys(self):
        report = self.bank.coverage_report()
        self.assertEqual(report.under_covered_contrasts, ())

    def test_all_elements_and_contrast_keys_present_in_report(self):
        report = self.bank.coverage_report()
        self.assertEqual(set(report.element_probe_counts.keys()), set(ELEMENTS))
        self.assertEqual(set(report.contrast_counts.keys()), set(CONTRAST_KEYS))

    def test_attitude_contrast_values_are_in_ledger_vocabulary(self):
        for item in self.bank.items:
            if item.attitude_contrast is None:
                continue
            self.assertIn(item.attitude_contrast["a"], ATTITUDES)
            self.assertIn(item.attitude_contrast["b"], ATTITUDES)

    def test_q14_word_association_items_are_task_style_and_excluded_by_default(self):
        q14_items = [
            item for item in self.bank.items
            if item.source.origin == "core_24q" and item.source.original_id == "q14"
        ]
        self.assertTrue(q14_items)
        for item in q14_items:
            self.assertEqual(item.prompt_style, "task")
            self.assertNotIn(item, self.bank.select("element_probe", element=item.element))
        # Excluding q14 must not remove coverage: every element still has a
        # non-task element_probe available.
        for element in ELEMENTS:
            self.assertTrue(self.bank.select("element_probe", element=element))


if __name__ == "__main__":
    unittest.main()
