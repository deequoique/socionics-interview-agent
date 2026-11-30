import copy
import json
import unittest
from pathlib import Path

from socionics_agent import model_a
from socionics_agent.constants import SOCIONICS_TYPES
from socionics_agent.errors import ValidationError
from socionics_agent.theory_vocab import ELEMENTS, POSITIONS, STRONG_POSITIONS, WEAK_POSITIONS

QUADRA_VALUES = {
    "alpha": frozenset({"Ne", "Si", "Ti", "Fe"}),
    "beta": frozenset({"Ni", "Se", "Ti", "Fe"}),
    "gamma": frozenset({"Ni", "Se", "Te", "Fi"}),
    "delta": frozenset({"Ne", "Si", "Te", "Fi"}),
}
QUADRA_OF = {
    "ILE": "alpha", "SEI": "alpha", "ESE": "alpha", "LII": "alpha",
    "SLE": "beta", "IEI": "beta", "EIE": "beta", "LSI": "beta",
    "SEE": "gamma", "ILI": "gamma", "LIE": "gamma", "ESI": "gamma",
    "LSE": "delta", "EII": "delta", "IEE": "delta", "SLI": "delta",
}

V02_PATH = Path(__file__).resolve().parents[1] / "data" / "rules" / "model-a-structure.v0.2.json"


def _load_v02_raw():
    return json.loads(V02_PATH.read_text(encoding="utf-8"))


class RegistryLoadingTests(unittest.TestCase):
    def test_v02_registry_has_all_16_types_as_permutations(self):
        registry = model_a.load_registry("0.2")
        self.assertEqual(set(registry.stacks.keys()), set(SOCIONICS_TYPES))
        for type_code in SOCIONICS_TYPES:
            self.assertEqual(set(registry.stack(type_code)), set(ELEMENTS))
            self.assertEqual(len(set(registry.stack(type_code))), 8)

    def test_v02_stacks_are_all_unique(self):
        registry = model_a.load_registry("0.2")
        stacks = list(registry.stacks.values())
        self.assertEqual(len(stacks), len(set(stacks)))

    def test_v02_ego_block_matches_type_code_letters(self):
        registry = model_a.load_registry("0.2")
        # xLE-style types must have Te or Ti in position 1 or 2.
        for type_code in ("ILE", "SLE", "LIE", "LSE"):
            leading, creative = registry.stack(type_code)[:2]
            self.assertIn("T", {leading[0], creative[0]})

    def test_v02_valued_positions_equal_quadra_value_set(self):
        registry = model_a.load_registry("0.2")
        for type_code, quadra in QUADRA_OF.items():
            leading, creative, _role, _vuln, suggestive, mobilising, _ignoring, _demonstrative = (
                registry.stack(type_code)
            )
            valued = {leading, creative, suggestive, mobilising}
            self.assertEqual(valued, QUADRA_VALUES[quadra], type_code)

    def test_v01_still_loads_and_has_no_frozen_stacks(self):
        registry = model_a.load_registry("0.1")
        self.assertEqual(registry.stacks, {})

    def test_loader_rejects_duplicated_element_in_a_stack(self):
        raw = _load_v02_raw()
        stacks = raw["type_function_mapping"]["stacks"]
        broken = copy.deepcopy(stacks["ILE"])
        broken[1] = broken[0]  # duplicate the leading element into the creative slot
        raw["type_function_mapping"]["stacks"]["ILE"] = broken
        fixture_path = Path(self._make_temp_json(raw))
        with self.assertRaises(ValidationError):
            model_a.load_registry("0.2", path=fixture_path)

    def test_loader_rejects_a_fixture_with_15_types(self):
        raw = _load_v02_raw()
        del raw["type_function_mapping"]["stacks"]["ILE"]
        fixture_path = Path(self._make_temp_json(raw))
        with self.assertRaises(ValidationError):
            model_a.load_registry("0.2", path=fixture_path)

    def _make_temp_json(self, value):
        import tempfile

        handle = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", delete=False, encoding="utf-8"
        )
        try:
            json.dump(value, handle)
        finally:
            handle.close()
        self.addCleanup(lambda: Path(handle.name).unlink(missing_ok=True))
        return handle.name


class PositionOfTests(unittest.TestCase):
    def test_esi_leading_is_fi(self):
        self.assertEqual(model_a.position_of("ESI", "Fi"), "leading")

    def test_esi_vulnerable_is_ne(self):
        self.assertEqual(model_a.position_of("ESI", "Ne"), "vulnerable")

    def test_unknown_element_raises(self):
        with self.assertRaises(ValidationError):
            model_a.position_of("ESI", "Xx")

    def test_unknown_type_raises(self):
        with self.assertRaises(ValidationError):
            model_a.position_of("ZZZ", "Fi")


class ContrastTests(unittest.TestCase):
    def test_lii_ili_leads_with_se_and_fe_attitude_flips(self):
        pairs = model_a.contrast("LII", "ILI")
        self.assertIn(("Se", "vulnerable", "suggestive"), pairs)
        self.assertIn(("Fe", "suggestive", "vulnerable"), pairs)
        # LII/ILI flip valued<->unvalued on every element (they are fully
        # "contrary"), so there is no plain 2D/3D-only contrast in this pair
        # at all: the criterion "before any 2D/3D contrast" is trivially
        # satisfied. The priority itself (attitude flip beats raw dimension
        # distance) is exercised directly below.

    def test_attitude_flip_outranks_dimension_distance(self):
        # ILE vs LSI has both attitude-flip pairs (Ni/Se, distance 1) and
        # non-flip pairs at the same distance (Fe, distance 1): the flips
        # must still sort first.
        pairs = model_a.contrast("ILE", "LSI")
        elements_in_order = [element for element, _pos_a, _pos_b in pairs]
        flip_elements = {"Ne", "Si", "Ni", "Se"}
        noflip_elements = {"Fe", "Fi", "Te", "Ti"}
        last_flip_index = max(elements_in_order.index(e) for e in flip_elements)
        first_noflip_index = min(elements_in_order.index(e) for e in noflip_elements)
        self.assertLess(last_flip_index, first_noflip_index)

    def test_lii_lsi_includes_ne_se_and_fe_fi_pairs_with_quadra_flip(self):
        pairs = model_a.contrast("LII", "LSI")
        by_element = {element: (pos_a, pos_b) for element, pos_a, pos_b in pairs}
        self.assertEqual(by_element["Ne"], ("creative", "vulnerable"))
        self.assertEqual(by_element["Se"], ("vulnerable", "creative"))
        # Fe/Fi are valued identically in Alpha (LII) and Beta (LSI): no flip.
        self.assertEqual(by_element["Fe"], ("suggestive", "suggestive"))
        self.assertEqual(by_element["Fi"], ("role", "role"))
        # The Ne/Se valued<->unvalued flip must sort ahead of the untouched Fe/Fi pairs.
        elements_in_order = [element for element, _pos_a, _pos_b in pairs]
        self.assertLess(elements_in_order.index("Ne"), elements_in_order.index("Fe"))
        self.assertLess(elements_in_order.index("Se"), elements_in_order.index("Fi"))

    def test_contrast_returns_one_entry_per_element(self):
        pairs = model_a.contrast("ILE", "SEI")
        self.assertEqual({element for element, _a, _b in pairs}, set(ELEMENTS))
        self.assertEqual(len(pairs), 8)


class DigestAndVocabTests(unittest.TestCase):
    def test_digest_is_stable_sha256_hex(self):
        first = model_a.digest(version="0.2")
        second = model_a.digest(version="0.2")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)
        int(first, 16)  # raises ValueError if not hex

    def test_strong_and_weak_positions_partition_all_eight(self):
        self.assertEqual(STRONG_POSITIONS | WEAK_POSITIONS, set(POSITIONS))
        self.assertEqual(STRONG_POSITIONS & WEAK_POSITIONS, set())
        self.assertEqual(STRONG_POSITIONS, {"leading", "creative", "ignoring", "demonstrative"})
        self.assertEqual(WEAK_POSITIONS, {"role", "vulnerable", "suggestive", "mobilising"})


class LegacyPathTests(unittest.TestCase):
    def test_theory_module_still_points_at_v01(self):
        import socionics_agent.interview.theory as theory

        registry = theory._load_model_a_registry()
        self.assertEqual(registry["version"], "0.1.0")
        self.assertEqual(registry["type_function_mapping"]["status"], "not_frozen")


if __name__ == "__main__":
    unittest.main()
