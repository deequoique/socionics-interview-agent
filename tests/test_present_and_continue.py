"""Present-and-continue acceptance: a complete event enters the ledger and
inference as soon as it is extracted; the natural path never waits for an
explicit assent bound to a rendered confirmation prompt.
"""

from __future__ import annotations

from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.adapters import AdapterError
from socionics_agent.facts import FactCandidates
from socionics_agent.interview.models import ConversationTurn, Dialogue
from socionics_agent.interview.orchestrator import InterviewCoordinator
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


class PresentAndContinueTests(unittest.TestCase):
    def _coordinator(self, root, *, theory=None, run_id="present-and-continue"):
        return InterviewCoordinator(
            checkpoint_dir=root, run_id=run_id, theory_adapter=theory,
        )

    def _seed_pending_candidate(self, coordinator, *, turn_id="seed-1", text=NARRATIVE):
        """Seed one pending candidate directly (legacy explicit-API path)."""
        turn = ConversationTurn(
            turn_id=turn_id, speaker="user", text=text,
            sequence=coordinator.state.sequence + 1, conversation_id=coordinator.state.conversation_id,
        )
        dialogue = Dialogue(coordinator.state.conversation_id, (turn,))
        extracted = coordinator.extractor.extract(dialogue)
        candidate = extracted.candidates[0]
        verifier = coordinator._verifier_from_state(coordinator.state)
        verifier.add_candidates(FactCandidates(candidates=(candidate,), conversation_id=coordinator.state.conversation_id))
        state = coordinator.state.with_turn(turn)
        state = replace(
            state, candidates=verifier.candidates,
            pending_candidate_ids=state.pending_candidate_ids + (candidate.candidate_id,),
            status="awaiting_confirmation",
        )
        coordinator._commit(state, verifier)
        return candidate

    def test_complete_narrative_accepts_immediately_and_asks_one_forward_question(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            result = coordinator.submit_narrative(NARRATIVE)

            self.assertEqual(result.status, "awaiting_next_narrative")
            self.assertIsNone(result.error_code)
            self.assertEqual(result.response.kind, "question")
            self.assertTrue(result.response.text.endswith(("?", "？")))
            self.assertEqual(result.state.pending_candidate_ids, ())
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertTrue(any(
                event.event_type == "fact_accepted_by_default" for event in result.state.audit_events
            ))
            self.assertFalse(any(
                turn.turn_kind == "assistant_response" and result.state.last_response_kind == "fact_confirmation"
                for turn in result.state.turns
            ))
            self.assertNotEqual(result.state.last_response_kind, "fact_confirmation")

    def test_partial_narrative_asks_a_draft_question_then_accepts_on_completion(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            partial = coordinator.submit_narrative(NARRATIVE.split("结果：")[0])

            self.assertEqual(partial.response.kind, "question")
            self.assertEqual(partial.state.confirmed_facts.active_facts(), ())
            self.assertIsNotNone(partial.state.progress.draft)

            completed = coordinator.handle_user_input("后来按时完成了")

            self.assertEqual(completed.response.kind, "question")
            self.assertIsNone(completed.state.progress.draft)
            active = completed.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.outcome, "后来按时完成了")

    def test_theory_failure_still_accepts_and_replies_with_a_question(self):
        # The synchronous per-acceptance theory call is retired (PRD R3): a
        # theory adapter that always raises is simply never invoked from this
        # path any more, so nothing here can surface as an inference failure.
        class _RaisingTheory:
            version = "raising-theory.v1"

            def infer(self, facts):
                raise AdapterError("theory unavailable", code="theory_provider_error")

        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root, theory=_RaisingTheory())
            result = coordinator.submit_narrative(NARRATIVE)

            self.assertIsNone(result.error_code)
            self.assertNotEqual(result.response.kind, "error")
            self.assertEqual(result.response.kind, "question")
            self.assertEqual(result.state.inference_status, "pending")
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)

    def test_natural_correction_supersedes_the_most_recent_accepted_fact(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = self._coordinator(root, theory=theory)
            first = coordinator.submit_narrative(NARRATIVE)
            original_id = first.state.confirmed_facts.active_facts()[0].candidate_id
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(theory.calls, 0)

            corrected = coordinator.handle_user_input("不对，结果：延期了")

            self.assertIsNone(corrected.error_code)
            active = corrected.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.outcome, "延期了")
            self.assertNotEqual(active[0].candidate_id, original_id)
            event_types = [event.event_type for event in corrected.state.audit_events]
            self.assertIn("candidate_revised", event_types)
            self.assertIn("fact_accepted_by_default", event_types)
            self.assertEqual(theory.calls, 0)

    def test_explicit_confirm_on_a_pre_seeded_pending_candidate_still_confirms(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            candidate = self._seed_pending_candidate(coordinator)

            result = coordinator.confirm(candidate.candidate_id, response_turn_id="explicit-confirm")

            self.assertIsNone(result.error_code)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual([fact.candidate_id for fact in active], [candidate.candidate_id])
            event_types = [event.event_type for event in result.state.audit_events]
            self.assertIn("fact_confirm", event_types)
            self.assertNotIn("fact_accepted_by_default", event_types)

    def test_safe_summary_reports_default_acceptance_count(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.submit_narrative(NARRATIVE)

            summary = coordinator.safe_summary()

            self.assertEqual(summary["acceptance_counts"]["by_default"], 1)
            self.assertEqual(summary["acceptance_counts"]["explicit"], 0)


if __name__ == "__main__":
    unittest.main()
