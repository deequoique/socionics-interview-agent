from __future__ import annotations

import unittest

from socionics_agent.constants import SOCIONICS_TYPES
from socionics_agent.errors import SchemaError
from socionics_agent.schemas import AgentResponse, Question, QuestionBank


class SchemaTests(unittest.TestCase):
    def test_question_bank_is_exactly_24(self) -> None:
        bank = QuestionBank.default()
        self.assertEqual(len(bank.questions), 24)
        self.assertEqual(bank.get("question-1").question_id, "q01")

    def test_question_versions_must_match_bank_version(self) -> None:
        questions = list(QuestionBank.default().questions)
        questions[0] = Question("q01", "x", version="core_24q.v2")
        with self.assertRaises(ValueError):
            QuestionBank(tuple(questions))

    def test_selected_question_requires_intent(self) -> None:
        with self.assertRaises(SchemaError):
            AgentResponse.from_dict({"selected_question_id": "q01"})

    def test_finalization_can_omit_question_and_intent(self) -> None:
        response = AgentResponse.from_dict({
            "selected_question_id": None,
            "candidate_ranking": list(SOCIONICS_TYPES),
        })
        self.assertIsNone(response.selected_question_id)


if __name__ == "__main__":
    unittest.main()
