"""``socionics_agent.calibration.reliability``: pure reliability statistics (AC5).

Reference values verified against published worked examples (Krippendorff 2011;
Shrout & Fleiss 1979) by the main session on 2026-10-06; see module docstrings
in ``reliability.py`` for the formulas being checked.
"""

from __future__ import annotations

import unittest

from socionics_agent.calibration.reliability import (
    agreement_rates,
    icc_2,
    krippendorff_alpha,
    spearman_brown,
    spearman_brown_repeats,
)


class KrippendorffAlphaTests(unittest.TestCase):
    """Krippendorff (2011) worked example: 4 raters (A-D) x 12 units, None = missing."""

    _A = [1, 2, 3, 3, 2, 1, 4, 1, 2, None, None, None]
    _B = [1, 2, 3, 3, 2, 2, 4, 1, 2, 5, None, 3]
    _C = [None, 3, 3, 3, 2, 3, 4, 2, 2, 5, 1, None]
    _D = [1, 2, 3, 3, 2, 4, 4, 1, 2, 5, 1, None]

    def _units(self) -> list[tuple[int | None, ...]]:
        return list(zip(self._A, self._B, self._C, self._D))

    def test_nominal_worked_example(self) -> None:
        alpha = krippendorff_alpha(self._units(), level="nominal")
        self.assertAlmostEqual(alpha, 0.7434, places=3)

    def test_ordinal_worked_example(self) -> None:
        alpha = krippendorff_alpha(self._units(), level="ordinal")
        self.assertAlmostEqual(alpha, 0.8154, places=3)

    def test_interval_worked_example(self) -> None:
        alpha = krippendorff_alpha(self._units(), level="interval")
        self.assertAlmostEqual(alpha, 0.8491, places=3)

    def test_perfect_agreement_with_variation_is_one(self) -> None:
        units = [("strong", "strong", "strong"), ("weak", "weak", "weak"), ("strong", "strong", "strong")]
        self.assertAlmostEqual(krippendorff_alpha(units, level="nominal"), 1.0, places=9)

    def test_all_identical_values_is_none(self) -> None:
        units = [("strong", "strong"), ("strong", "strong"), ("strong", "strong")]
        self.assertIsNone(krippendorff_alpha(units, level="nominal"))

    def test_string_labels_nominal(self) -> None:
        units = [
            ("strong", "weak", "strong"),
            ("weak", "weak", "weak"),
            ("strong", "strong", "weak"),
            ("unclear", "unclear", None),
        ]
        alpha = krippendorff_alpha(units, level="nominal")
        self.assertIsInstance(alpha, float)
        self.assertGreater(alpha, -1.0)
        self.assertLessEqual(alpha, 1.0)

    def test_no_pairable_unit_is_none(self) -> None:
        units = [(1, None), (None, None), (None,)]
        self.assertIsNone(krippendorff_alpha(units, level="nominal"))

    def test_invalid_level_raises(self) -> None:
        with self.assertRaises(ValueError):
            krippendorff_alpha([(1, 1)], level="bogus")


class Icc2Tests(unittest.TestCase):
    """Shrout & Fleiss (1979) example: 6 targets x 4 judges."""

    _MATRIX = [
        [9, 2, 5, 8],
        [6, 1, 3, 2],
        [8, 4, 6, 8],
        [7, 1, 2, 6],
        [10, 5, 6, 9],
        [6, 2, 4, 7],
    ]

    def test_worked_example(self) -> None:
        result = icc_2(self._MATRIX)
        self.assertIsNotNone(result)
        icc_1, icc_k = result
        self.assertAlmostEqual(icc_1, 0.2898, places=3)
        self.assertAlmostEqual(icc_k, 0.6201, places=3)

    def test_too_few_targets_is_none(self) -> None:
        self.assertIsNone(icc_2([[1, 2, 3]]))

    def test_too_few_raters_is_none(self) -> None:
        self.assertIsNone(icc_2([[1], [2], [3]]))

    def test_empty_matrix_is_none(self) -> None:
        self.assertIsNone(icc_2([]))

    def test_ragged_rows_raise(self) -> None:
        with self.assertRaises(ValueError):
            icc_2([[1, 2, 3], [1, 2]])

    def test_none_entry_raises(self) -> None:
        with self.assertRaises(ValueError):
            icc_2([[1, 2, None], [1, 2, 3]])


class SpearmanBrownTests(unittest.TestCase):
    def test_formula(self) -> None:
        self.assertAlmostEqual(spearman_brown(0.5, 4), 0.8, places=9)
        self.assertAlmostEqual(spearman_brown(0.5, 1), 0.5, places=9)

    def test_repeats_typical_value(self) -> None:
        self.assertEqual(spearman_brown_repeats(0.5), 4)

    def test_repeats_non_positive_reliability_is_none(self) -> None:
        self.assertIsNone(spearman_brown_repeats(0.0))
        self.assertIsNone(spearman_brown_repeats(-0.2))

    def test_repeats_already_at_target_is_one(self) -> None:
        self.assertEqual(spearman_brown_repeats(0.9), 1)
        self.assertEqual(spearman_brown_repeats(0.80, target=0.80), 1)


class AgreementRatesTests(unittest.TestCase):
    def test_hand_built_example(self) -> None:
        units = [
            ("strong", "strong", "strong"),  # all agree
            ("strong", "weak", "strong"),  # 2 of 3 agree, no missing
            ("strong", None, "strong"),  # partial abstention, majority holds
            (None, None, None),  # fully abstained -- excluded entirely
        ]
        result = agreement_rates(units)
        self.assertEqual(result["n_units"], 3)
        self.assertAlmostEqual(result["all_agree"], 1 / 3, places=9)
        # units 1 and 3 have a value occurring in >= k-1 runs; unit 2 (2/3) also qualifies.
        self.assertAlmostEqual(result["at_least_k_minus_1"], 1.0, places=9)
        self.assertAlmostEqual(result["abstention_inconsistent"], 1 / 3, places=9)

    def test_all_fully_abstained_units(self) -> None:
        result = agreement_rates([(None, None), (None, None, None)])
        self.assertEqual(result["n_units"], 0)
        self.assertEqual(result["all_agree"], 0.0)
        self.assertEqual(result["at_least_k_minus_1"], 0.0)
        self.assertEqual(result["abstention_inconsistent"], 0.0)

    def test_no_missing_values(self) -> None:
        units = [("strong", "strong"), ("weak", "strong")]
        result = agreement_rates(units)
        self.assertEqual(result["n_units"], 2)
        self.assertAlmostEqual(result["all_agree"], 0.5, places=9)
        self.assertEqual(result["abstention_inconsistent"], 0.0)


if __name__ == "__main__":
    unittest.main()
