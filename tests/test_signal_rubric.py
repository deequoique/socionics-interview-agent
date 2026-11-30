"""``socionics_agent.calibration.signal_rubric``: load/validate/digest/render
(``10-06-element-signal-labeler`` PRD R3, design.md "Rubric file shape").
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.calibration.signal_rubric import (
    DEFAULT_RUBRIC_PATH,
    load_rubric,
    prompt_digest,
    render_system_prompt,
)
from socionics_agent.errors import SchemaError
from socionics_agent.theory_metadata import load_theory_metadata
from socionics_agent.theory_vocab import ELEMENTS

_PARAMETER_DEFINITIONS = dict(load_theory_metadata().parameter_definitions)


def _raw_rubric() -> dict:
    return json.loads(DEFAULT_RUBRIC_PATH.read_text(encoding="utf-8"))


_OPEN_TEMP_DIRS: list[TemporaryDirectory] = []


def _write(value: dict) -> Path:
    tmp = TemporaryDirectory()
    _OPEN_TEMP_DIRS.append(tmp)  # kept alive for the whole test run
    path = Path(tmp.name) / "rubric.json"
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


class LoadRubricTests(unittest.TestCase):
    def test_committed_rubric_loads_and_validates(self) -> None:
        rubric = load_rubric()
        self.assertEqual(rubric.rubric_id, "element-signal-rubric")
        self.assertEqual(rubric.version, "0.1")
        self.assertEqual(set(rubric.elements), set(ELEMENTS))
        self.assertEqual(set(rubric.parameters_order), {"EX", "NR", "ST", "TM"})
        self.assertEqual(rubric.dimension_levels, {"TM": 4, "ST": 3, "NR": 2, "EX": 1})

    def test_digest_is_stable_across_loads(self) -> None:
        first = load_rubric()
        second = load_rubric()
        self.assertEqual(first.digest, second.digest)
        self.assertEqual(len(first.digest), 64)

    def test_digest_changes_when_content_changes(self) -> None:
        raw = _raw_rubric()
        raw["instructions"]["base"] += " 额外一句。"
        path = _write(raw)
        changed = load_rubric(path)
        self.assertNotEqual(changed.digest, load_rubric().digest)


class RubricValidationFailureTests(unittest.TestCase):
    def _load_mutated(self, mutate) -> None:
        raw = _raw_rubric()
        mutate(raw)
        path = _write(raw)
        with self.assertRaises(SchemaError):
            load_rubric(path)

    def test_missing_element_rejected(self) -> None:
        self._load_mutated(lambda raw: raw["elements"].pop("Ti"))

    def test_element_missing_strength_side_rejected(self) -> None:
        def mutate(raw):
            del raw["elements"]["Ti"]["strength"]["weak"]

        self._load_mutated(mutate)

    def test_element_extra_strength_key_rejected(self) -> None:
        def mutate(raw):
            raw["elements"]["Ti"]["strength"]["extra"] = "x"

        self._load_mutated(mutate)

    def test_element_missing_value_side_rejected(self) -> None:
        def mutate(raw):
            del raw["elements"]["Ti"]["value"]["unvalued"]

        self._load_mutated(mutate)

    def test_empty_anchor_string_rejected(self) -> None:
        def mutate(raw):
            raw["elements"]["Ti"]["strength"]["strong"] = "   "

        self._load_mutated(mutate)

    def test_missing_instruction_variant_rejected(self) -> None:
        def mutate(raw):
            del raw["instructions"]["alt_wording"]

        self._load_mutated(mutate)

    def test_empty_instruction_variant_rejected(self) -> None:
        def mutate(raw):
            raw["instructions"]["base"] = ""

        self._load_mutated(mutate)

    def test_scale_choice_keys_must_match_exactly(self) -> None:
        def mutate(raw):
            raw["scales"]["strength"]["choices"]["extra"] = "x"

        self._load_mutated(mutate)

    def test_scale_missing_unclear_choice_rejected(self) -> None:
        def mutate(raw):
            del raw["scales"]["value"]["choices"]["unclear"]

        self._load_mutated(mutate)

    def test_parameters_order_must_be_a_permutation(self) -> None:
        def mutate(raw):
            raw["parameters"]["order"] = ["EX", "NR", "ST"]

        self._load_mutated(mutate)

    def test_parameters_order_with_unknown_name_rejected(self) -> None:
        def mutate(raw):
            raw["parameters"]["order"] = ["EX", "NR", "ST", "XX"]

        self._load_mutated(mutate)

    def test_dimension_levels_must_match_exactly(self) -> None:
        def mutate(raw):
            raw["dimension_rule"]["levels"] = {"TM": 4, "ST": 3, "NR": 2, "EX": 0}

        self._load_mutated(mutate)

    def test_not_an_object_rejected(self) -> None:
        tmp = TemporaryDirectory()
        bad_path = Path(tmp.name) / "rubric.json"
        bad_path.write_text("[]", encoding="utf-8")
        with self.assertRaises(SchemaError):
            load_rubric(bad_path)


class RenderSystemPromptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rubric = load_rubric()

    def test_unknown_variant_raises(self) -> None:
        with self.assertRaises(ValueError):
            render_system_prompt(self.rubric, "nope", _PARAMETER_DEFINITIONS)

    def test_three_variants_render_differently(self) -> None:
        base = render_system_prompt(self.rubric, "base", _PARAMETER_DEFINITIONS)
        alt = render_system_prompt(self.rubric, "alt_wording", _PARAMETER_DEFINITIONS)
        reordered = render_system_prompt(self.rubric, "reordered", _PARAMETER_DEFINITIONS)
        self.assertNotEqual(base, alt)
        self.assertNotEqual(base, reordered)
        self.assertNotEqual(alt, reordered)

    def test_rendering_is_deterministic(self) -> None:
        first = render_system_prompt(self.rubric, "base", _PARAMETER_DEFINITIONS)
        second = render_system_prompt(self.rubric, "base", _PARAMETER_DEFINITIONS)
        self.assertEqual(first, second)

    def test_alt_wording_uses_the_alt_instruction(self) -> None:
        alt = render_system_prompt(self.rubric, "alt_wording", _PARAMETER_DEFINITIONS)
        self.assertIn(self.rubric.instructions["alt_wording"].strip(), alt)
        self.assertNotIn(self.rubric.instructions["base"].strip(), alt)

    def test_base_and_reordered_share_the_base_instruction(self) -> None:
        base = render_system_prompt(self.rubric, "base", _PARAMETER_DEFINITIONS)
        reordered = render_system_prompt(self.rubric, "reordered", _PARAMETER_DEFINITIONS)
        self.assertTrue(base.startswith(self.rubric.instructions["base"].strip()))
        self.assertTrue(reordered.startswith(self.rubric.instructions["base"].strip()))

    def test_all_eight_elements_present_in_every_variant(self) -> None:
        for variant in ("base", "alt_wording", "reordered"):
            rendered = render_system_prompt(self.rubric, variant, _PARAMETER_DEFINITIONS)
            for element in ELEMENTS:
                self.assertIn(f"{element}：", rendered)

    def test_reordered_puts_weak_before_strong_and_unvalued_before_valued(self) -> None:
        reordered = render_system_prompt(self.rubric, "reordered", _PARAMETER_DEFINITIONS)
        scale_section_start = reordered.index("强弱量表")
        scale_section_end = reordered.index("价值量表")
        strength_scale_section = reordered[scale_section_start:scale_section_end]
        self.assertLess(strength_scale_section.index("weak："), strength_scale_section.index("strong："))

        value_section_end = reordered.index("元素定义")
        value_scale_section = reordered[scale_section_end:value_section_end]
        self.assertLess(value_scale_section.index("unvalued："), value_scale_section.index("valued："))

        element_section_end = reordered.index("参数定义")
        ti_start = reordered.index("Ti：", scale_section_end, element_section_end)
        ti_section = reordered[ti_start : ti_start + 500]
        self.assertLess(ti_section.index("strength weak"), ti_section.index("strength strong"))
        self.assertLess(ti_section.index("value unvalued"), ti_section.index("value valued"))

    def test_base_lists_strong_before_weak_and_valued_before_unvalued(self) -> None:
        base = render_system_prompt(self.rubric, "base", _PARAMETER_DEFINITIONS)
        scale_section_start = base.index("强弱量表")
        scale_section_end = base.index("价值量表")
        strength_scale_section = base[scale_section_start:scale_section_end]
        self.assertLess(strength_scale_section.index("strong："), strength_scale_section.index("weak："))

    def test_reordered_reverses_parameter_order(self) -> None:
        base = render_system_prompt(self.rubric, "base", _PARAMETER_DEFINITIONS)
        reordered = render_system_prompt(self.rubric, "reordered", _PARAMETER_DEFINITIONS)
        base_params_start = base.index("参数定义")
        reordered_params_start = reordered.index("参数定义")
        base_params = base[base_params_start:]
        reordered_params = reordered[reordered_params_start:]
        self.assertLess(base_params.index("EX："), base_params.index("TM："))
        self.assertLess(reordered_params.index("TM："), reordered_params.index("EX："))

    def test_output_fields_line_is_present(self) -> None:
        base = render_system_prompt(self.rubric, "base", _PARAMETER_DEFINITIONS)
        self.assertIn("strength", base)
        self.assertIn("value", base)
        self.assertIn("EX/NR/ST/TM", base)


class PromptDigestTests(unittest.TestCase):
    def test_stable_and_sensitive_to_content(self) -> None:
        first = prompt_digest("hello")
        second = prompt_digest("hello")
        third = prompt_digest("hello!")
        self.assertEqual(first, second)
        self.assertNotEqual(first, third)
        self.assertEqual(len(first), 64)


if __name__ == "__main__":
    unittest.main()
