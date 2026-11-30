"""Correction/denial of an already-accepted fact by ``target_index``.

Present-and-continue accepts events immediately (no pending confirmation), so
an objection to an earlier event must be resolved from ``recent_facts``
context rather than a bound presentation.  See design.md section 2.
"""

from __future__ import annotations

from tempfile import TemporaryDirectory
import unittest

from socionics_agent.interview.conversation import ConversationRoute
from socionics_agent.interview.orchestrator import InterviewCoordinator
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


NARRATIVE_2 = (
    "情境：周末朋友聚会有人临时取消。\n"
    "行动：我重新联系了备选朋友。\n"
    "因素：时间，人数。\n"
    "结果：聚会照常举行。"
)


class _StubPolicy:
    """A conversation policy that always returns one fixed route."""

    def __init__(self, route: ConversationRoute) -> None:
        self._route = route

    def route(self, text, state):
        return self._route

    def compose(self, intent, state):
        return None


class AcceptedFactCorrectionTests(unittest.TestCase):
    def _two_accepted_events(self, root: str, theory):
        coordinator = InterviewCoordinator(
            checkpoint_dir=root, run_id="accepted-fact-correction", theory_adapter=theory,
        )
        first = coordinator.submit_narrative(NARRATIVE)
        first_id = first.state.confirmed_facts.active_facts()[0].candidate_id
        second = coordinator.submit_narrative(NARRATIVE_2, new_event=True)
        second_id = next(
            fact.candidate_id
            for fact in second.state.confirmed_facts.active_facts()
            if fact.candidate_id != first_id
        )
        return coordinator, first_id, second_id

    def test_correction_by_target_index_supersedes_the_first_told_event(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator, first_id, second_id = self._two_accepted_events(root, theory)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(theory.calls, 0)

            # index 1 is the newest (second) event; index 2 is the first one told.
            coordinator.conversation_policy = _StubPolicy(
                ConversationRoute(
                    "correction", correction_field="outcome",
                    correction_value="改为推迟了", target_index=2,
                )
            )
            result = coordinator.handle_user_input("不对，第一件事结果其实是改为推迟了")

            self.assertIsNone(result.error_code)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 2)
            by_id = {fact.candidate_id: fact for fact in active}
            self.assertNotIn(first_id, by_id)
            self.assertIn(second_id, by_id)
            self.assertEqual(by_id[second_id].fact.outcome, "聚会照常举行。")
            revised = next(fact for fact in active if fact.candidate_id != second_id)
            self.assertEqual(revised.fact.outcome, "改为推迟了")

            event_types = [event.event_type for event in result.state.audit_events]
            self.assertIn("candidate_revised", event_types)
            self.assertIn("fact_accepted_by_default", event_types)
            self.assertEqual(theory.calls, 0)
            self.assertEqual(result.state.inference_status, "pending")

    def test_denial_by_target_index_withdraws_the_newest_event(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator, first_id, second_id = self._two_accepted_events(root, theory)

            coordinator.conversation_policy = _StubPolicy(ConversationRoute("denial", target_index=1))
            result = coordinator.handle_user_input("不对，第二件事没发生")

            self.assertIsNone(result.error_code)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual([fact.candidate_id for fact in active], [first_id])
            self.assertIn(result.response.kind, {"question", "narrative_request"})
            self.assertTrue(result.response.text.endswith(("?", "？")))
            self.assertIsNone(result.state.inference_state)
            self.assertEqual(result.state.inference_status, "not_started")

    def test_bare_denial_with_no_target_does_not_withdraw_anything(self):
        """``target_index is None`` and no bound candidate must never guess a target."""

        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator, first_id, second_id = self._two_accepted_events(root, theory)
            calls_before = theory.calls

            coordinator.conversation_policy = _StubPolicy(ConversationRoute("denial"))
            result = coordinator.handle_user_input("不对")

            self.assertIsNone(result.error_code)
            active_ids = {fact.candidate_id for fact in result.state.confirmed_facts.active_facts()}
            self.assertEqual(active_ids, {first_id, second_id})
            self.assertEqual(theory.calls, calls_before)
            self.assertTrue(result.response.text.endswith(("?", "？")))


if __name__ == "__main__":
    unittest.main()
