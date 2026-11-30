from __future__ import annotations

from tempfile import TemporaryDirectory
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import unittest

from socionics_agent.interview.extractor import DeterministicFactExtractor
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.models import InterviewState
from socionics_agent.interview.progress import EventDraft
from socionics_agent.interview.store import InterviewStoreError
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


class _CountingExtractor(DeterministicFactExtractor):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def extract(self, dialogue):
        self.calls += 1
        return super().extract(dialogue)


class ConversationFirstInterviewTests(unittest.TestCase):
    def _coordinator(self, root: str, extractor=None):
        return InterviewCoordinator(
            extractor=extractor or DeterministicFactExtractor(),
            checkpoint_dir=root,
            run_id="conversation_first",
        )

    def test_ordinary_idea_request_bypasses_extraction_and_theory(self):
        with TemporaryDirectory() as root:
            extractor = _CountingExtractor()
            coordinator = self._coordinator(root, extractor)
            result = coordinator.handle_user_input("可以给我几个想法吗？")
            self.assertEqual(result.response.kind, "conversation")
            self.assertEqual(extractor.calls, 0)
            self.assertEqual(result.state.confirmed_facts.active_facts(), ())

    def test_fragment_is_a_draft_with_one_grounded_follow_up(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            result = coordinator.handle_user_input("我买了一个新键盘")
            self.assertEqual(result.response.kind, "question")
            self.assertNotEqual(result.status, "awaiting_confirmation")
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertIn("我买了一个新键盘", result.response.text)

    def test_topic_change_does_not_affect_an_already_accepted_fact(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            first = coordinator.submit_narrative(
                "情境：项目截止日期提前。\n行动：我重新安排了工作。\n因素：时间。\n结果：按时完成。"
            )
            candidate_id = first.state.confirmed_facts.active_facts()[0].candidate_id
            changed = coordinator.handle_user_input("我们换个话题吧")
            self.assertEqual(changed.response.kind, "narrative_request")
            self.assertEqual(changed.state.pending_candidate_ids, ())
            self.assertEqual(
                [f.candidate_id for f in changed.state.confirmed_facts.active_facts()], [candidate_id]
            )

    def test_presented_assent_confirms_one_current_version(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.submit_narrative(
                "情境：项目截止日期提前。\n行动：我重新安排了工作。\n因素：时间。\n结果：按时完成。"
            )
            result = coordinator.handle_user_input("是")
            self.assertIsNone(result.error_code)
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)

    def test_opening_is_one_question_and_no_private_metadata_leaks(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            self.assertEqual(coordinator.start().response.text.count("？"), 1)
            result = coordinator.submit_narrative(NARRATIVE)
            candidate = result.state.confirmed_facts.active_facts()[0]
            self.assertNotIn(candidate.candidate_id, result.response.text)
            self.assertNotIn(candidate.fact.source_turns[0], result.response.text)
            self.assertNotIn("missing_fields", result.response.text)
            self.assertIsNone(result.state.progress.confirmation)
            self.assertEqual(result.response.kind, "question")

    def test_fragments_accumulate_and_accept_the_completed_event_immediately(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="draft", theory_adapter=theory)
            first = coordinator.handle_user_input("我买了一个新键盘")
            self.assertEqual(first.state.progress.draft.situation, None)
            self.assertEqual(first.state.progress.draft.outcome, None)
            self.assertEqual(first.state.progress.draft.decision_factors, ())
            self.assertEqual(first.state.candidates, ())
            coordinator.handle_user_input("for my desk")
            coordinator = InterviewCoordinator.resume(checkpoint_dir=root, run_id="draft", theory_adapter=theory)
            self.assertEqual(coordinator.state.progress.draft.situation, "for my desk")
            coordinator.handle_user_input("手感")
            result = coordinator.handle_user_input("后来发现不合适")
            # The draft's last field completes the event; it accepts
            # immediately instead of waiting for assent. The synchronous
            # per-acceptance theory call is retired (PRD R3).
            self.assertEqual(theory.calls, 0)
            self.assertIsNone(result.state.progress.draft)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            fact = active[0].fact
            self.assertEqual(len(fact.source_turns), 4)
            self.assertEqual(fact.actual_action, "我买了一个新键盘")
            self.assertEqual(fact.outcome, "后来发现不合适")
            coordinator.handle_user_input("yes")
            self.assertEqual(theory.calls, 0)

    def test_out_of_order_fragment_does_not_invent_missing_factors(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.handle_user_input("我买了一个新键盘")
            coordinator.handle_user_input("for my desk")
            result = coordinator.handle_user_input("后来发现不合适")
            draft = result.state.progress.draft
            self.assertEqual(draft.outcome, "后来发现不合适")
            self.assertEqual(draft.decision_factors, ())
            self.assertEqual(draft.missing_fields, ("decision_factors",))
            self.assertEqual(result.state.pending_candidates, ())
            # decision_factors was already asked once; since it is the only
            # missing field left, it is re-asked within its follow-up budget
            # instead of dead-ending into a non-question reply.
            self.assertEqual(result.response.text.count("？"), 1)
            self.assertEqual(draft.follow_up_counts["decision_factors"], 2)

    def test_field_asked_twice_without_answer_moves_on_and_suspends_the_draft(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.handle_user_input("我买了一个新键盘")
            coordinator.handle_user_input("for my desk")
            # Two off-topic answers exhaust decision_factors' follow-up budget.
            coordinator.handle_user_input("后来发现不合适")
            result = coordinator.handle_user_input("后来还是不合适")
            self.assertIsNone(result.state.progress.draft)
            self.assertEqual(len(result.state.progress.suspended_drafts), 1)
            exhausted = result.state.progress.suspended_drafts[0]
            self.assertEqual(exhausted.follow_up_counts["decision_factors"], 2)
            self.assertEqual(result.response.kind, "question")
            self.assertTrue(result.response.text.endswith(("?", "？")))

    def test_mixed_language_fragments_preserve_missing_outcome(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.handle_user_input("项目提前了")
            coordinator.handle_user_input("I rearranged my work")
            result = coordinator.handle_user_input("时间不够")
            draft = result.state.progress.draft
            self.assertEqual(draft.situation, "项目提前了")
            self.assertEqual(draft.actual_action, "I rearranged my work")
            self.assertEqual(draft.decision_factors, ("时间不够",))
            self.assertIsNone(draft.outcome)
            self.assertEqual(len(draft.source_turns), 3)

    def test_assent_variants_never_become_narrative_evidence(self):
        for text in ("yes", "嗯", "sure", "可以"):
            with self.subTest(text=text), TemporaryDirectory() as root:
                coordinator = self._coordinator(root)
                coordinator.submit_narrative(NARRATIVE)
                result = coordinator.handle_user_input(text)
                self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)
                self.assertEqual(len(result.state.narrative_refs), 1)

    def test_topic_switch_suspends_draft_and_unrelated_event_has_new_sources(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.handle_user_input("我买了一个新键盘")
            old = coordinator.state.progress.draft
            coordinator.handle_user_input("换个话题")
            coordinator.handle_user_input("我去了公园")
            new = coordinator.state.progress.draft
            self.assertEqual(coordinator.state.progress.suspended_drafts, (old,))
            self.assertNotEqual(old.scope_id, new.scope_id)
            self.assertTrue(set(old.source_turns).isdisjoint(new.source_turns))

    def test_support_and_conversation_invalidate_binding_without_extraction(self):
        for message in ("I don't know", "不确定", "不方便说", "先跳过", "解释一下", "换个话题"):
            with self.subTest(message=message), TemporaryDirectory() as root:
                extractor = _CountingExtractor()
                coordinator = self._coordinator(root, extractor)
                coordinator.submit_narrative(NARRATIVE)
                candidates = coordinator.state.candidates
                ledger = coordinator.confirmed_facts
                coordinator.handle_user_input(message)
                self.assertEqual(extractor.calls, 1)
                self.assertEqual(coordinator.state.candidates, candidates)
                self.assertEqual(coordinator.confirmed_facts, ledger)
                self.assertIsNone(coordinator.state.progress.confirmation)
                self.assertEqual(coordinator.state.turns[-2].turn_kind, "conversation_control")
                stray_assent = coordinator.handle_user_input("yes")
                self.assertIsNone(stray_assent.error_code)
                self.assertEqual(stray_assent.response.kind, "conversation")

    def test_two_complete_events_accept_independently_without_a_shared_queue(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            first = coordinator.submit_narrative(NARRATIVE)
            one = first.state.confirmed_facts.active_facts()[0].candidate_id
            second = coordinator.submit_narrative(NARRATIVE.replace("按时", "提前"))
            ids = {f.candidate_id for f in second.state.confirmed_facts.active_facts()}
            self.assertEqual(coordinator.state.pending_candidate_ids, ())
            self.assertEqual(len(ids), 2)
            self.assertIn(one, ids)
            # A stray assent has no bound candidate; it never touches the
            # already-accepted evidence.
            result = coordinator.handle_user_input("yes")
            self.assertIsNone(result.error_code)
            self.assertEqual(result.response.kind, "conversation")
            self.assertEqual(
                {f.candidate_id for f in coordinator.confirmed_facts.active_facts()}, ids
            )

    def test_natural_correction_supersedes_the_accepted_fact_and_preserves_history(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="revision", theory_adapter=theory)
            first = coordinator.submit_narrative(NARRATIVE)
            original_id = first.state.confirmed_facts.active_facts()[0].candidate_id
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(theory.calls, 0)
            result = coordinator.handle_user_input("不对，结果：延期了")
            self.assertIsNone(result.error_code)
            self.assertEqual(theory.calls, 0)
            self.assertEqual(len(result.state.candidates), 2)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.outcome, "延期了")
            self.assertEqual(active[0].fact.revision, 2)
            self.assertNotEqual(active[0].candidate_id, original_id)
            self.assertEqual(len(active[0].fact.source_turns), 2)

    def test_active_correction_supersedes_and_reruns_inference_immediately(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="active", theory_adapter=theory)
            coordinator.submit_narrative(NARRATIVE)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(theory.calls, 0)
            # The correction targets the just-accepted fact directly through
            # recent_candidate_id; no intervening assent is needed.
            result = coordinator.handle_user_input("不对，结果：延期了")
            self.assertIsNone(result.error_code)
            self.assertIsNone(result.state.inference_state)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.outcome, "延期了")
            self.assertEqual(len(result.state.confirmed_facts.all_facts()), 2)
            self.assertEqual(theory.calls, 0)
            self.assertEqual(coordinator.store.load().pending_candidate_ids, result.state.pending_candidate_ids)

    def test_resume_requires_representation_and_old_checkpoints_gain_no_binding(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.submit_narrative(NARRATIVE)
            payload = coordinator.state.to_checkpoint_dict()
            payload.pop("conversation_progress")
            old = InterviewState.from_checkpoint_dict(payload, private_turns=coordinator.state.turns)
            self.assertIsNone(old.progress.confirmation)
            resumed = InterviewCoordinator.resume(checkpoint_dir=root, run_id="conversation_first")
            stray_assent = resumed.handle_user_input("yes")
            self.assertIsNone(stray_assent.error_code)
            self.assertEqual(stray_assent.response.kind, "conversation")
            # The event accepted during submit_narrative stays active; the
            # stray assent neither duplicates nor removes it.
            self.assertEqual(len(resumed.confirmed_facts.active_facts()), 1)
            resumed.handle_user_input("继续核对")
            self.assertIsNone(resumed.handle_user_input("yes").error_code)

    def test_resume_start_reproduces_the_pending_question_without_duplicating_facts(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            result = coordinator.submit_narrative(NARRATIVE)
            resumed = InterviewCoordinator.resume(checkpoint_dir=root, run_id="conversation_first")
            started = resumed.start()
            self.assertEqual(started.response.text, result.response.text)
            self.assertEqual(len(resumed.confirmed_facts.active_facts()), 1)
            self.assertIsNone(resumed.handle_user_input("yes").error_code)

    def test_persistence_failure_does_not_change_draft_or_confirmation(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.submit_narrative(NARRATIVE)
            before = coordinator.state
            with patch.object(coordinator.store, "save", side_effect=OSError("save failure")):
                result = coordinator.handle_user_input("yes")
                self.assertEqual(result.error_code, "interview_persistence_failed")
                self.assertEqual(coordinator.state, before)
            self.assertEqual(coordinator.store.load().to_checkpoint_dict(), before.to_checkpoint_dict())

    def _seed_pending_candidate(self, coordinator):
        """Seed one pending candidate directly (legacy explicit-API path)."""
        from socionics_agent.interview.models import ConversationTurn, Dialogue
        from socionics_agent.facts import FactCandidates

        turn = ConversationTurn(
            turn_id="seed-1", speaker="user", text=NARRATIVE,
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

    def test_store_rejects_stale_binding_and_non_user_draft_source(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            self._seed_pending_candidate(coordinator)
            coordinator.start()
            progress = coordinator.state.progress
            binding = replace(progress.confirmation, content_digest="0" * 64)
            with self.assertRaises(InterviewStoreError):
                coordinator.store.save(replace(coordinator.state, progress=replace(progress, confirmation=binding)))
            draft = EventDraft("bad", (coordinator.state.turns[-1].turn_id,), actual_action="private")
            with self.assertRaises(InterviewStoreError):
                coordinator.store.save(replace(coordinator.state, progress=replace(progress, draft=draft)))

    def test_extraction_and_draft_save_failures_preserve_committed_progress(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.handle_user_input("我买了键盘")
            before = coordinator.state.to_checkpoint_dict()
            with patch.object(coordinator.extractor, "extract", side_effect=ValueError("invalid")):
                result = coordinator.handle_user_input("for my desk")
                self.assertEqual(result.error_code, "fact_extraction_invalid")
                self.assertEqual(coordinator.state.to_checkpoint_dict()["conversation_progress"], before["conversation_progress"])
                self.assertEqual(coordinator.store.load().turns[-2].text, "for my desk")
                self.assertFalse(coordinator.state.turns[-2].is_source_turn)
            before = coordinator.state.to_checkpoint_dict()
            with patch.object(coordinator.store, "save", side_effect=OSError("save failed")):
                result = coordinator.handle_user_input("for my desk")
                self.assertEqual(result.error_code, "interview_persistence_failed")
                self.assertEqual(coordinator.state.to_checkpoint_dict(), before)
            self.assertEqual(coordinator.store.load().to_checkpoint_dict(), before)

    def test_start_reproduces_the_latest_question_after_two_accepted_events(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.submit_narrative(NARRATIVE)
            coordinator.submit_narrative(NARRATIVE.replace("按时", "提前"))
            result = coordinator.start()
            self.assertEqual(result.response.kind, "question")
            self.assertEqual(len(coordinator.confirmed_facts.active_facts()), 2)
            confirmed = coordinator.handle_user_input("yes")
            self.assertIsNone(confirmed.error_code)
            self.assertEqual(len(confirmed.state.confirmed_facts.active_facts()), 2)

    def test_generic_confirmation_text_is_not_batch_assent(self):
        for text in ("确认", "confirm"):
            with self.subTest(text=text), TemporaryDirectory() as root:
                coordinator = self._coordinator(root)
                coordinator.submit_narrative(NARRATIVE)
                coordinator.submit_narrative(NARRATIVE.replace("按时", "提前"))
                ids = {f.candidate_id for f in coordinator.confirmed_facts.active_facts()}
                self.assertEqual(len(ids), 2)
                result = coordinator.handle_user_input(text)
                self.assertIsNone(result.error_code)
                self.assertEqual(coordinator.state.pending_candidate_ids, ())
                self.assertEqual(
                    {f.candidate_id for f in coordinator.confirmed_facts.active_facts()}, ids
                )

    def test_resume_suspended_draft_reasks_missing_field_without_control_sources(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.handle_user_input("我买了键盘")
            original = coordinator.state.progress.draft
            coordinator.handle_user_input("换个话题")
            result = coordinator.handle_user_input("回到刚才")
            self.assertEqual(result.state.progress.draft.source_turns, original.source_turns)
            self.assertEqual(result.state.progress.requested_field, "decision_factors")
            result = coordinator.handle_user_input("手感")
            self.assertEqual(result.state.progress.draft.decision_factors, ("手感",))
            self.assertIsNone(result.state.progress.draft.situation)
            self.assertEqual(len(result.state.progress.draft.source_turns), 2)

    def test_draft_resume_start_restores_question_instead_of_opening(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            first = coordinator.handle_user_input("我买了键盘")
            resumed = InterviewCoordinator.resume(checkpoint_dir=root, run_id="conversation_first")
            self.assertEqual(resumed.start().response.text, first.response.text)
            self.assertEqual(resumed.state.progress.requested_field, "situation")

    def test_negative_outcome_correction_keeps_only_the_replacement(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.submit_narrative(NARRATIVE)
            result = coordinator.handle_user_input("不对，结果不是按时完成，是延期了")
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.outcome, "延期了")
            self.assertEqual(result.state.audit_events[-1].event_type, "fact_accepted_by_default")
            self.assertTrue(any(event.event_type == "candidate_revised" for event in result.state.audit_events))

    def test_safe_output_does_not_contain_draft_or_correction_content(self):
        with TemporaryDirectory() as root:
            coordinator = self._coordinator(root)
            coordinator.handle_user_input("我买了一个秘密键盘")
            self.assertNotIn("秘密键盘", json.dumps(coordinator.safe_summary(), ensure_ascii=False))
            coordinator.handle_user_input("换个话题")
            coordinator.submit_narrative(NARRATIVE)
            result = coordinator.handle_user_input("不对，结果：秘密延期")
            self.assertNotIn("秘密延期", json.dumps(result.to_dict(safe=True), ensure_ascii=False))
            self.assertIn("秘密延期", coordinator.store.narrative_path.read_text())

    def test_cli_drives_the_free_conversation_flow_through_review_to_completion(self):
        with TemporaryDirectory() as root:
            env = {
                **os.environ,
                "SOCIONICS_INTERVIEW_ADAPTER": "fake",
                "SOCIONICS_CHECKPOINT_DIR": root,
            }
            result = subprocess.run([sys.executable, "-m", "socionics_agent", "interview",
                                     "--run-id", "cli", "--json"],
                                    input=NARRATIVE.replace("\n", " ") + "\n:finish\n:review_confirm\n",
                                    capture_output=True, text=True, cwd=Path(__file__).parents[1],
                                    env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("[复核]", result.stderr)
            # input() writes prompts on stdout; the final safe JSON follows them.
            payload = json.loads(result.stdout[result.stdout.index("{"):])
            self.assertEqual(payload["state"]["status"], "completed")


if __name__ == "__main__":
    unittest.main()
