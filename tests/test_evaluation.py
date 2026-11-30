from __future__ import annotations

import unittest

from socionics_agent.evaluation import aggregate_scores, paired_score_differences, score_baseline
from socionics_agent.constants import SOCIONICS_TYPES


class EvaluationTests(unittest.TestCase):
    def test_confusion_matrix_uses_explicit_predicted_type(self) -> None:
        ranking_a = ("IEE",) + tuple(candidate for candidate in SOCIONICS_TYPES if candidate != "IEE")
        ranking_b = ("ILI",) + tuple(candidate for candidate in SOCIONICS_TYPES if candidate != "ILI")
        first = score_baseline(run_id="run-a", candidate_ranking=ranking_a, reference_type="IEE")
        second = score_baseline(run_id="run-b", candidate_ranking=ranking_b, reference_type="IEE")
        aggregate = aggregate_scores([first, second])
        self.assertEqual(aggregate["confusion_matrix"]["IEE"]["IEE"], 1)
        self.assertEqual(aggregate["confusion_matrix"]["IEE"]["ILI"], 1)

    def test_paired_differences_report_improvement_and_regression(self) -> None:
        bad = ("ILI",) + tuple(candidate for candidate in SOCIONICS_TYPES if candidate != "ILI")
        good = ("IEE",) + tuple(candidate for candidate in SOCIONICS_TYPES if candidate != "IEE")
        left = [score_baseline(run_id="run-a", candidate_ranking=bad, reference_type="IEE")]
        right = [score_baseline(run_id="run-a", candidate_ranking=good, reference_type="IEE")]
        result = paired_score_differences(left, right, left_name="B1", right_name="A1")
        self.assertEqual(result["n_pairs"], 1)
        self.assertEqual(result["metrics"]["top1_hit"]["improved"], 1)
        self.assertEqual(result["metrics"]["top1_hit"]["net"], 1)

    def test_baseline_ranking_alias_is_normalized_and_incomplete_is_rejected(self) -> None:
        ranking = tuple(SOCIONICS_TYPES)
        score = score_baseline(run_id="run-a", top_candidates=ranking, reference_type="EIE")
        self.assertEqual(score.predicted_type, "EIE")
        with self.assertRaises(ValueError):
            score_baseline(run_id="run-b", candidate_ranking=("EIE", "IEE", "ILI"), reference_type="EIE")


if __name__ == "__main__":
    unittest.main()
