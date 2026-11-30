from __future__ import annotations

import unittest

from socionics_agent.adapters import DeterministicBaselineAdapter
from socionics_agent.baselines import run_baseline
from socionics_agent.schemas import QuestionBank

from tests.helpers import complete_case


class BaselineTests(unittest.TestCase):
    def test_b0_and_b1_use_full_case_without_reference_label(self) -> None:
        adapter = DeterministicBaselineAdapter()
        case = complete_case()
        b0 = run_baseline(case, adapter, QuestionBank.default(), baseline_id="B0")
        b1 = run_baseline(case, adapter, QuestionBank.default(), baseline_id="B1", include_protocol=True)
        self.assertEqual(b0.response.top_candidates[0], "EIE")
        self.assertIsNone(adapter.requests[0].protocol_text)
        self.assertIsNotNone(adapter.requests[1].protocol_text)
        self.assertNotIn("final_type", str(adapter.requests[0]))


if __name__ == "__main__":
    unittest.main()
