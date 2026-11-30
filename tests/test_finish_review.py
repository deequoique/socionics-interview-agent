"""Finish and final review: the interview can actually reach ``completed``.

Before this task nothing ever set ``status == "completed"``; deterministic
``:finish`` / natural finish wording now recaps accepted facts once and asks
for corrections before closing (design.md section 5, PRD R5a).
"""

from __future__ import annotations

from tempfile import TemporaryDirectory
import unittest

from socionics_agent.interview.conversation import ConversationRoute
from socionics_agent.interview.orchestrator import InterviewCoordinator
from tests.test_accepted_fact_correction import _StubPolicy
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


NARRATIVE_2 = (
    "情境：周末朋友聚会有人临时取消。\n"
    "行动：我重新联系了备选朋友。\n"
    "因素：时间，人数。\n"
    "结果：聚会照常举行。"
)


class FinishReviewTests(unittest.TestCase):
    def _coordinator(self, root: str, *, run_id: str = "finish-review", theory=None):
        return InterviewCoordinator(checkpoint_dir=root, run_id=run_id, theory_adapter=theory)

    def test_finish_with_facts_enters_final_review_then_completes(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.submit_narrative(NARRATIVE)
            coordinator.submit_narrative(NARRATIVE_2, new_event=True)

            reviewed = coordinator.handle_user_input("差不多了")

            self.assertIsNone(reviewed.error_code)
            self.assertEqual(reviewed.status, "awaiting_final_review")
            self.assertEqual(reviewed.response.kind, "final_review")
            self.assertTrue(reviewed.response.text.endswith(("?", "？")))
            for candidate in coordinator.state.candidates:
                self.assertNotIn(candidate.candidate_id, reviewed.response.text)
            for turn in coordinator.state.turns:
                self.assertNotIn(turn.turn_id, reviewed.response.text)

            closed = coordinator.handle_user_input("对")

            self.assertIsNone(closed.error_code)
            self.assertEqual(closed.status, "completed")
            self.assertEqual(closed.response.kind, "end")
            self.assertFalse(closed.response.text.endswith(("?", "？")))

    def test_correction_during_review_updates_and_re_presents_the_review(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = self._coordinator(root, theory=theory)
            coordinator.submit_narrative(NARRATIVE)
            coordinator.submit_narrative(NARRATIVE_2, new_event=True)
            coordinator.handle_user_input("差不多了")

            corrected = coordinator.handle_user_input("不对，结果是取消了")

            self.assertIsNone(corrected.error_code)
            self.assertEqual(corrected.status, "awaiting_final_review")
            self.assertEqual(corrected.response.kind, "final_review")
            self.assertIn("取消了", corrected.response.text)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(theory.calls, 0)
            event_types = [event.event_type for event in corrected.state.audit_events]
            self.assertIn("candidate_revised", event_types)

    def test_bare_denial_during_review_does_not_withdraw_and_stays_in_review(self):
        """A denial naming no event (``target_index is None``) never guesses a target."""

        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="finish-bare-denial")
            coordinator.submit_narrative(NARRATIVE)
            coordinator.handle_user_input("差不多了")

            result = coordinator.handle_user_input("不对")

            self.assertIsNone(result.error_code)
            self.assertEqual(result.status, "awaiting_final_review")
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)
            self.assertTrue(result.response.text.endswith(("?", "？")))

    def test_denial_by_target_index_of_the_only_event_during_review_completes_the_interview(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="finish-single-denial-targeted")
            coordinator.submit_narrative(NARRATIVE)
            coordinator.handle_user_input("差不多了")

            coordinator.conversation_policy = _StubPolicy(ConversationRoute("denial", target_index=1))
            result = coordinator.handle_user_input("不对，那件事没发生")

            self.assertIsNone(result.error_code)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.response.kind, "end")
            self.assertEqual(result.state.confirmed_facts.active_facts(), ())

    def test_conversation_during_review_stays_in_review_and_reasks(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="finish-conversation-during-review")
            coordinator.submit_narrative(NARRATIVE)
            coordinator.handle_user_input("差不多了")

            result = coordinator.handle_user_input("有什么建议吗")

            self.assertIsNone(result.error_code)
            self.assertEqual(result.status, "awaiting_final_review")
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)
            self.assertTrue(result.response.text.endswith(("?", "？")))

    def test_finish_without_facts_completes_immediately(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="finish-empty")

            result = coordinator.handle_user_input("先不聊了")

            self.assertIsNone(result.error_code)
            self.assertEqual(result.status, "completed")
            self.assertEqual(result.response.kind, "end")

    def test_resume_in_final_review_re_renders_the_review(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="finish-resume")
            coordinator.submit_narrative(NARRATIVE)
            coordinator.handle_user_input("差不多了")
            self.assertEqual(coordinator.state.status, "awaiting_final_review")

            resumed = InterviewCoordinator.resume(checkpoint_dir=root, run_id="finish-resume")
            result = resumed.start()

            self.assertEqual(result.status, "awaiting_final_review")
            self.assertEqual(result.response.kind, "final_review")
            self.assertTrue(result.response.text.endswith(("?", "？")))

    def test_finish_command_enters_final_review(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, run_id="finish-command")
            coordinator.submit_narrative(NARRATIVE)

            result = coordinator.handle_user_input(":finish")

            self.assertIsNone(result.error_code)
            self.assertEqual(result.status, "awaiting_final_review")
            self.assertEqual(result.response.kind, "final_review")


if __name__ == "__main__":
    unittest.main()
