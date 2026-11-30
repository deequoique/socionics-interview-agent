from __future__ import annotations

import unittest

from socionics_agent.constants import SINGLE_TURN_TOOL_PROTOCOL_VERSION
from socionics_agent.policy import SingleTurnScoredFullReplayPolicy
from socionics_agent.schemas import InformationObservation, QuestionBank, RunState
from socionics_agent.state_store import InMemoryCheckpointStore
from socionics_agent.tools import ReplayAnswerSource, ToolCall, ToolExecutor
from tests.helpers import complete_case


class InformationObservationTests(unittest.TestCase):
    def _executor(self):
        case = complete_case("shadow_observation_case")
        state = RunState.new(
            run_id="shadow_observation_run",
            protocol_version=SINGLE_TURN_TOOL_PROTOCOL_VERSION,
            model_version="test",
            mode="adaptive_24q_tools",
        )
        executor = ToolExecutor(
            question_bank=QuestionBank.default(),
            state=state,
            answer_source=ReplayAnswerSource(case),
            checkpoint_store=InMemoryCheckpointStore(),
            policy=SingleTurnScoredFullReplayPolicy(shadow_observation_mode=True),
        )
        selected = executor.execute(ToolCall("select", "select_question", {
            "question_id": "q01",
            "discrimination_intent": {"target": "seed", "reason": "start"},
        }))
        self.assertTrue(selected.ok)
        return executor, case

    def test_shadow_observation_does_not_touch_type_evidence_or_scores(self):
        executor, case = self._executor()
        answer = case.answers[0]
        before = executor.state.to_dict(include_reasoning=True)
        result = executor.execute(ToolCall("shadow", "record_information_observations", {
            "observations": [{
                "kind": "parameter_indicator", "status": "clear", "element": "Se",
                "parameter": "ST", "source_quote": answer.text,
                "alternative_explanations": [], "importance_level": None, "notes": "audit",
            }],
        }))
        self.assertTrue(result.ok)
        after = executor.state.to_dict(include_reasoning=True)
        self.assertEqual(before["candidate_ledger"], after["candidate_ledger"])
        self.assertEqual(before["evidence_ledger"], after["evidence_ledger"])
        self.assertEqual(before["candidate_ranking"], after["candidate_ranking"])
        self.assertEqual(before["phase"], after["phase"])
        self.assertEqual(len(executor.state.information_observation_ledger), 1)
        self.assertFalse(result.result["scores_changed"])

    def test_invalid_quote_rolls_back_shadow_ledger(self):
        executor, _case = self._executor()
        result = executor.execute(ToolCall("bad-shadow", "record_information_observations", {
            "observations": [{
                "kind": "parameter_indicator", "status": "clear", "element": "Se",
                "parameter": "ST", "source_quote": "not in answer",
                "alternative_explanations": [], "importance_level": None, "notes": None,
            }],
        }))
        self.assertFalse(result.ok)
        self.assertEqual(result.error_code, "invalid_source_span")
        self.assertEqual(executor.state.information_observation_ledger, {})

    def test_clear_information_observation_can_omit_source_quote(self):
        executor, _case = self._executor()
        result = executor.execute(ToolCall("unquoted-shadow", "record_information_observations", {
            "observations": [{
                "kind": "parameter_indicator", "status": "clear", "element": "Se",
                "parameter": "ST", "alternative_explanations": [],
                "importance_level": None, "notes": None,
            }],
        }))
        self.assertTrue(result.ok)
        observation = next(iter(executor.state.information_observation_ledger.values()))
        self.assertIsNone(observation.source_start)
        self.assertIsNone(observation.source_end)

    def test_information_observation_serializes_without_prohibited_type_fields(self):
        observation = InformationObservation(
            observation_id="io_test", kind="element_content", status="not_elicited",
            element="Se", parameter=None, source_question_id="q01", source_answer_id="a01",
            alternative_explanations=("prompt did not ask",),
        )
        value = observation.to_dict()
        for field in ("candidate_scope", "candidate_type", "effect", "score_delta", "score_application", "function_position", "model_a_type"):
            self.assertNotIn(field, value)


if __name__ == "__main__":
    unittest.main()
