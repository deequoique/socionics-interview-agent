"""Implementation regressions supplementing independent black-box acceptance."""

from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.facts import EventFact, FactCandidate, FactCandidates
from socionics_agent.interview.conversation import ConversationRoute
from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.extractor import DeterministicFactExtractor, ProviderFactExtractor, _deterministic_payload
from socionics_agent.interview.models import ConversationTurn, Dialogue, InterviewState
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.progress import DraftExtraction, EventDraft
from socionics_agent.interview.renderer import ConversationRenderer
from socionics_agent.interview.store import InterviewStoreError
from tests.test_conversation_provider import StructuredClient, route
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


class SafeFailureDetailTests(unittest.TestCase):
    """``_safe_failure_detail`` never surfaces provider/user text (defect 2)."""

    def test_our_own_validation_error_keeps_a_truncated_safe_message(self) -> None:
        from socionics_agent.errors import SchemaError
        from socionics_agent.interview.orchestrator import _safe_failure_detail

        detail = _safe_failure_detail(SchemaError("x" * 200))
        self.assertTrue(detail.startswith("SchemaError: "))
        self.assertLessEqual(len(detail), len("SchemaError: ") + 80)

    def test_arbitrary_exception_is_reduced_to_its_class_name(self) -> None:
        from socionics_agent.interview.orchestrator import _safe_failure_detail

        class ProviderRawFailure(Exception):
            pass

        detail = _safe_failure_detail(ProviderRawFailure("raw provider text should never appear"))
        self.assertEqual(detail, "ProviderRawFailure")


class ResilienceRuntimeTests(unittest.TestCase):
    def test_unknown_required_outcome_survives_repeated_review_and_volunteered_update(self):
        for unavailable, status in (("还没结果", "unknown"), ("不适用", "not_applicable"),
                                    ("不方便说", "declined")):
            with self.subTest(unavailable=unavailable), TemporaryDirectory() as root:
                coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="unknown")
                coordinator.handle_user_input(NARRATIVE.split("结果：")[0])
                self.assertEqual(coordinator.state.progress.requested_field, "outcome")
                result = coordinator.handle_user_input(unavailable)
                self.assertIsNone(result.error_code)
                for _ in range(3):
                    coordinator = InterviewCoordinator.resume(checkpoint_dir=root, run_id="unknown")
                    result = coordinator.handle_user_input("继续核对")
                    draft = result.state.progress.draft
                    self.assertEqual(draft.field_statuses["outcome"], status)
                    self.assertEqual(draft.follow_up_counts["outcome"], 1)
                    self.assertIsNone(draft.outcome)
                    self.assertIsNone(result.state.progress.requested_field)
                    self.assertNotEqual(result.response.kind, "question")
                    self.assertEqual(result.state.pending_candidate_ids, ())
                result = coordinator.handle_user_input("后来按时完成了")
                # Volunteering the missing field completes the event; it
                # accepts and continues instead of waiting for confirmation.
                self.assertEqual(result.response.kind, "question")
                active = result.state.confirmed_facts.active_facts()
                self.assertEqual(len(active), 1)
                self.assertEqual(active[0].fact.outcome, "后来按时完成了")

    def test_emotional_support_does_not_mark_the_requested_field_unknown(self):
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="support")
            coordinator.handle_user_input(NARRATIVE.split("结果：")[0])
            self.assertEqual(coordinator.state.progress.requested_field, "outcome")

            with patch.object(coordinator.conversation_policy, "route", return_value=ConversationRoute("support")):
                result = coordinator.handle_user_input("我现在很难受，需要先缓一下")

            self.assertIsNone(result.error_code)
            self.assertIsNone(result.state.progress.draft)
            self.assertEqual(len(result.state.progress.suspended_drafts), 1)
            suspended = result.state.progress.suspended_drafts[0]
            self.assertEqual(suspended.field_statuses["outcome"], "asked")
            self.assertIsNone(suspended.outcome)
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertEqual(result.state.confirmed_facts.active_facts(), ())

    def test_complete_other_scope_does_not_replace_active_partial_draft(self):
        class CompleteAndOtherPartialExtractor:
            def extract(self, dialogue):
                current = dialogue.turns[-1]
                complete = DeterministicFactExtractor().extract(Dialogue(
                    dialogue.conversation_id, (current,), requested_field=None,
                ))
                return DraftExtraction(
                    candidates=complete.candidates,
                    drafts=(EventDraft("outing", (current.turn_id,), actual_action="我去了公园"),),
                )

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="scopes")
            coordinator.submit_narrative("我买了键盘", turn_id="old-scope")
            old = coordinator.state.progress.draft
            coordinator.extractor = CompleteAndOtherPartialExtractor()

            result = coordinator.submit_narrative(NARRATIVE, turn_id="new-scope")

            # The complete event accepts immediately; the unrelated active
            # partial draft keeps its own scope/identity and is asked its
            # next question in the same turn (the accepted fact still stands).
            self.assertEqual(result.state.progress.draft.scope_id, old.scope_id)
            self.assertEqual(result.state.progress.draft.actual_action, old.actual_action)
            self.assertEqual(result.state.progress.draft.source_turns, old.source_turns)
            self.assertEqual([draft.actual_action for draft in result.state.progress.suspended_drafts], ["我去了公园"])
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)
            self.assertEqual(coordinator.store.load().progress.draft.scope_id, old.scope_id)
            self.assertNotIn(old, result.state.progress.suspended_drafts)

    def test_same_source_partial_scope_does_not_merge_into_active_draft(self):
        class SameSourceExtractor:
            def __init__(self):
                self.calls = 0
                self.shared_turn_id = None

            def extract(self, dialogue):
                self.calls += 1
                if self.calls == 1:
                    self.shared_turn_id = dialogue.turns[-1].turn_id
                    return DraftExtraction(drafts=(
                        EventDraft("scope_a", (self.shared_turn_id,), actual_action="A action"),
                        EventDraft("scope_b", (self.shared_turn_id,), actual_action="B first action"),
                    ))
                return DraftExtraction(drafts=(
                    EventDraft("scope_b", (self.shared_turn_id, dialogue.turns[-1].turn_id),
                               actual_action="B updated action"),
                ))

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="same-source-partial",
                                               extractor=SameSourceExtractor())
            coordinator.submit_narrative("two events", turn_id="shared")
            result = coordinator.submit_narrative("B detail", turn_id="b-detail")

            self.assertEqual(result.state.progress.draft.scope_id, "scope_a")
            self.assertEqual(result.state.progress.draft.actual_action, "A action")
            self.assertEqual(len(result.state.progress.suspended_drafts), 1)
            suspended = result.state.progress.suspended_drafts[0]
            self.assertEqual(suspended.scope_id, "scope_b")
            self.assertEqual(suspended.actual_action, "B updated action")

    def test_same_source_complete_scope_does_not_clear_active_draft(self):
        class SameSourceExtractor:
            def __init__(self):
                self.calls = 0
                self.shared_turn_id = None

            def extract(self, dialogue):
                self.calls += 1
                if self.calls == 1:
                    self.shared_turn_id = dialogue.turns[-1].turn_id
                    return DraftExtraction(drafts=(
                        EventDraft("scope_a", (self.shared_turn_id,), actual_action="A action"),
                        EventDraft("scope_b", (self.shared_turn_id,), actual_action="B action"),
                    ))
                source_turns = (self.shared_turn_id, dialogue.turns[-1].turn_id)
                candidate = FactCandidate(
                    candidate_id="scope_b",
                    fact=EventFact(
                        event_id="event_scope_b",
                        situation="B situation",
                        actual_action="B action",
                        decision_factors=("B factor",),
                        outcome="B outcome",
                        source_turns=source_turns,
                        conversation_id=dialogue.conversation_id,
                    ),
                )
                return FactCandidates(candidates=(candidate,), conversation_id=dialogue.conversation_id)

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="same-source-complete",
                                               extractor=SameSourceExtractor())
            coordinator.submit_narrative("two events", turn_id="shared")
            result = coordinator.submit_narrative("B complete", turn_id="b-detail")

            self.assertEqual(result.state.progress.draft.scope_id, "scope_a")
            self.assertEqual(result.state.progress.draft.actual_action, "A action")
            self.assertEqual(result.state.progress.suspended_drafts, ())
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertEqual(
                [f.candidate_id for f in result.state.confirmed_facts.active_facts()], ["scope_b"]
            )

    def test_fresh_same_source_scope_remains_deferred(self):
        class FreshScopeExtractor:
            def __init__(self):
                self.calls = 0
                self.shared_turn_id = None

            def extract(self, dialogue):
                self.calls += 1
                if self.calls == 1:
                    self.shared_turn_id = dialogue.turns[-1].turn_id
                    return DraftExtraction(drafts=(
                        EventDraft("scope_a", (self.shared_turn_id,), actual_action="A action"),
                    ))
                return DraftExtraction(drafts=(
                    EventDraft("scope_unseen", (self.shared_turn_id, dialogue.turns[-1].turn_id),
                               actual_action="unseen action"),
                ))

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="fresh-same-source",
                                               extractor=FreshScopeExtractor())
            coordinator.submit_narrative("event A", turn_id="shared")
            result = coordinator.submit_narrative("another event", turn_id="current")

            self.assertEqual(result.state.progress.draft.scope_id, "scope_a")
            self.assertEqual(result.state.progress.draft.actual_action, "A action")
            self.assertEqual(
                [(draft.scope_id, draft.actual_action) for draft in result.state.progress.suspended_drafts],
                [("scope_unseen", "unseen action")],
            )

    def test_deterministic_short_answer_reuses_explicit_active_scope(self):
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="deterministic-continuation")
            first = coordinator.handle_user_input("我买了键盘")
            old_scope = first.state.progress.draft.scope_id

            result = coordinator.handle_user_input("放在书桌上")

            self.assertEqual(result.state.progress.draft.scope_id, old_scope)
            self.assertEqual(result.state.progress.draft.situation, "放在书桌上")
            self.assertEqual(result.state.progress.suspended_drafts, ())

    def test_provider_controlled_exception_code_uses_stage_safe_code(self):
        for code in ("provider_payload_SECRET-123", {"provider_payload": "SECRET-123"}):
            with self.subTest(code_type=type(code).__name__), TemporaryDirectory() as root:
                class ProviderFailure(Exception):
                    pass

                failure = ProviderFailure("private provider response")
                failure.code = code

                class FailingExtractor:
                    def extract(self, dialogue):
                        raise failure

                coordinator = InterviewCoordinator(checkpoint_dir=root, extractor=FailingExtractor())
                with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
                    result = coordinator.submit_narrative("private user narrative")

                self.assertEqual(result.error_code, "fact_extraction_invalid")
                self.assertEqual(coordinator.state.audit_events[-1].error_code, "fact_extraction_invalid")
                # detail carries only the exception class name: our own
                # exception's raw message must never leak here.
                self.assertEqual(coordinator.state.audit_events[-1].detail, "ProviderFailure")
                self.assertNotIn("provider_payload_SECRET-123", json.dumps(result.to_dict(safe=True)))
                self.assertNotIn("provider_payload_SECRET-123", json.dumps(coordinator.store.load().to_checkpoint_dict()))
                self.assertNotIn("provider_payload_SECRET-123", "\n".join(logs.output))
                self.assertNotIn("private provider response", coordinator.state.audit_events[-1].detail)

    def test_logging_failure_does_not_break_success_or_private_failure_commit(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([route("event_contribution"), TimeoutError("secret failure")])
            coordinator = InterviewCoordinator(checkpoint_dir=root, conversation_policy=ProviderConversationPolicy(client, model="fixture"))
            with patch("socionics_agent.interview.diagnostics.logger.info", side_effect=OSError("log unavailable")):
                result = coordinator.handle_user_input("我买了键盘")
                self.assertIsNone(result.error_code)
                result = coordinator.handle_user_input("  private failed message  ")
            self.assertEqual(result.error_code, "conversation_routing_failed")
            self.assertEqual(coordinator.store.load().turns[-2].text, "  private failed message  ")
            self.assertFalse(coordinator.state.turns[-2].is_source_turn)
            self.assertEqual(coordinator.confirmed_facts.active_facts(), ())
            self.assertEqual(len(client.requests), 3)

    def test_diagnostics_content_free_and_failed_input_not_reextracted(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([TimeoutError("secret-provider-body"),
                                       route("event_contribution", factual_text="invented-secret")])
            coordinator = InterviewCoordinator(checkpoint_dir=root, conversation_policy=ProviderConversationPolicy(client, model="fixture"))
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
                coordinator.handle_user_input("secret-user-input")
                result = coordinator.handle_user_input("我买了键盘")
            logged = "\n".join(logs.output)
            for private in ("secret-provider-body", "secret-user-input", "invented-secret", "我买了键盘"):
                self.assertNotIn(private, logged)
            for measurement in ("stage=routing", "stage=extraction", "attempts=1", "elapsed_ms=", "ignored_non_mixed_spans"):
                self.assertIn(measurement, logged)
            self.assertEqual([t["text"] for t in coordinator.extractor.requests[-1]["turns"]], ["我买了键盘"])
            self.assertNotIn("secret-user-input", json.dumps(result.to_dict(safe=True)))

    def test_legacy_confirmation_text_remains_loadable_until_explicit_representation(self):
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="legacy")
            # A bound presentation over a pending candidate is now only
            # reachable through the legacy explicit-API/resume surface;
            # seed one directly instead of relying on submit_narrative,
            # which now accepts a complete event immediately.
            turn = ConversationTurn(
                turn_id="seed-1", speaker="user", text=NARRATIVE,
                sequence=coordinator.state.sequence + 1, conversation_id=coordinator.state.conversation_id,
            )
            dialogue = Dialogue(coordinator.state.conversation_id, (turn,))
            extracted = coordinator.extractor.extract(dialogue)
            seeded = extracted.candidates[0]
            verifier = coordinator._verifier_from_state(coordinator.state)
            verifier.add_candidates(FactCandidates(candidates=(seeded,), conversation_id=coordinator.state.conversation_id))
            state = coordinator.state.with_turn(turn)
            state = replace(
                state, candidates=verifier.candidates,
                pending_candidate_ids=state.pending_candidate_ids + (seeded.candidate_id,),
                status="awaiting_confirmation",
            )
            coordinator._commit(state, verifier)
            coordinator.start()
            candidate = coordinator.pending_candidates[0]
            binding = replace(coordinator.state.progress.confirmation, presentation_version=1)
            old_text = ConversationRenderer().render_confirmation((candidate,), presentation_version=1).text
            state = replace(coordinator.state, turns=coordinator.state.turns[:-1] + (
                replace(coordinator.state.turns[-1], text=old_text),),
                progress=replace(coordinator.state.progress, confirmation=binding))
            payload = state.to_checkpoint_dict()
            payload["conversation_progress"]["confirmation"].pop("presentation_version")
            state = InterviewState.from_checkpoint_dict(payload, private_turns=state.turns)
            coordinator.store.save(state)
            resumed = InterviewCoordinator.resume(checkpoint_dir=root, run_id="legacy")
            self.assertEqual(resumed.state.progress.confirmation, binding)
            self.assertEqual(resumed.state.turns[-1].text, old_text)
            self.assertEqual(resumed.store.load().turns[-1].text, old_text)
            result = resumed.start()
            self.assertEqual(result.state.progress.confirmation.presentation_version, 2)
            self.assertNotEqual(result.state.progress.confirmation.presentation_turn_id, binding.presentation_turn_id)
            self.assertNotEqual(result.response.text, old_text)
            with self.assertRaises(InterviewStoreError):
                resumed.store.save(replace(resumed.state, turns=resumed.state.turns[:-1] + (
                    replace(resumed.state.turns[-1], text="unrelated presentation"),)))
            self.assertIsNone(resumed.handle_user_input("确认").error_code)

    def test_english_sentences_are_not_management_commands(self):
        messages = ["continue telling me about this", "retry explaining this", "correct me if I am wrong",
                    "confirm what you meant", "deny that this is necessary"]
        with TemporaryDirectory() as root:
            client = StructuredClient([item for _ in messages for item in (route("conversation"), {"text": "What happened when you tried that?"})])
            coordinator = InterviewCoordinator(checkpoint_dir=root, conversation_policy=ProviderConversationPolicy(client, model="fixture"))
            for message in messages:
                result = coordinator.handle_user_input(message)
                self.assertIsNone(result.error_code)
                self.assertEqual(result.state.turns[-2].text, message)
            self.assertEqual(coordinator.extractor.requests, [])
            self.assertEqual(len(client.requests), 2 * len(messages))

    def test_repeated_clarification_has_one_expression_attempt_per_issue(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([{"text": "当时是什么情况？"},
                                       route("clarification"), {"text": "Could you specify which part?"},
                                       route("clarification"), route("clarification")])
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="clarify", conversation_policy=ProviderConversationPolicy(client, model="fixture"))
            coordinator.submit_narrative("我买了键盘")
            coordinator.handle_user_input("Which part?")
            coordinator = InterviewCoordinator.resume(checkpoint_dir=root, run_id="clarify", conversation_policy=coordinator.conversation_policy)
            for _ in range(2):
                result = coordinator.handle_user_input("Which part?")
                self.assertEqual(result.state.progress.requested_field, "situation")
                self.assertNotIn("?", result.response.text)
            # Clarification 1 and 2 get a normal reply; the third is an escalated model call, which
            # here has no queued response and so falls back to the fixed notice (no "?").
            # The third call is also repaired once (the respond repair), hence 4 requests.
            self.assertEqual([r["operation"] for r in client.requests].count("conversation_expression"), 4)
            self.assertEqual(len(coordinator.extractor.requests), 0)

    def test_quoted_control_words_question_marks_and_file_do_not_drop_mixed_event(self):
        factual = '同事说“我们聊这个”，我回复“不想说”，然后打开了 FILE。'
        with TemporaryDirectory() as root:
            client = StructuredClient([route("mixed", factual_text=factual, conversation_text="解释一下 FILE"),
                                       {"text": 'FILE 是文件，不是人格标签；“why?”是引用。'}])
            coordinator = InterviewCoordinator(checkpoint_dir=root, conversation_policy=ProviderConversationPolicy(client, model="fixture"))
            result = coordinator.handle_user_input("解释一下 FILE；" + factual)
            self.assertIsNone(result.error_code)
            self.assertEqual(result.state.progress.draft.actual_action, factual)
            self.assertEqual(coordinator.extractor.requests[0]["turns"][0]["text"], factual)
            self.assertEqual(len(client.requests), 3)
            self.assertIsNone(result.state.inference_state)

    def test_optional_metadata_defaults_do_not_supply_source_authority(self):
        turn = ConversationTurn("user", "user", NARRATIVE, 1, "conv")
        payload = _deterministic_payload(NARRATIVE, "user", "conv")
        for key in ("field_confidence", "confirmation_questions", "conflict_hints", "auxiliary_signals"):
            payload["candidates"][0].pop(key)
        result = ProviderFactExtractor(lambda request: payload).extract(Dialogue("conv", (turn,)))
        self.assertEqual(len(result.candidates), 1)
        payload["candidates"][0]["fact"].pop("source_turns")
        with self.assertRaises(Exception):
            ProviderFactExtractor(lambda request: payload).extract(Dialogue("conv", (turn,)))

    def test_extract_retries_once_after_a_schema_validation_failure(self):
        turn = ConversationTurn("user", "user", NARRATIVE, 1, "conv")
        good_payload = _deterministic_payload(NARRATIVE, "user", "conv")
        bad_payload = json.loads(json.dumps(good_payload))
        bad_payload["candidates"][0]["fact"].pop("source_turns")

        class _FlakyOnceClient:
            def __init__(self) -> None:
                self.calls = 0

            def extract(self, request):
                self.calls += 1
                return bad_payload if self.calls == 1 else good_payload

        client = _FlakyOnceClient()
        result = ProviderFactExtractor(client).extract(Dialogue("conv", (turn,)))
        self.assertEqual(client.calls, 2)
        self.assertEqual(len(result.candidates), 1)

    def test_extract_raises_after_two_consecutive_schema_failures(self):
        turn = ConversationTurn("user", "user", NARRATIVE, 1, "conv")
        bad_payload = _deterministic_payload(NARRATIVE, "user", "conv")
        bad_payload["candidates"][0]["fact"].pop("source_turns")

        class _AlwaysFlakyClient:
            def __init__(self) -> None:
                self.calls = 0

            def extract(self, request):
                self.calls += 1
                return bad_payload

        client = _AlwaysFlakyClient()
        with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
            with self.assertRaises(Exception) as raised:
                ProviderFactExtractor(client).extract(Dialogue("conv", (turn,)))
        self.assertEqual(client.calls, 2)
        exception_class = type(raised.exception).__name__
        self.assertTrue(any(f"invalid:{exception_class}" in line for line in logs.output))

    def test_empty_motives_are_explicitly_unknown_in_confirmation_and_theory_contract(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, theory_adapter=theory)
            coordinator.submit_narrative("情境：在商店。\n行动：买键盘。\n结果：带回家。")
            result = coordinator.handle_user_input("不知道")
            # Marking the field unknown completes the draft; it accepts and
            # infers immediately instead of waiting for confirmation.
            self.assertEqual(result.response.kind, "question")
            self.assertIn("不当作没有原因", result.response.text)
            self.assertEqual(result.state.progress.completed_drafts[-1].field_statuses["decision_factors"], "unknown")
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.decision_factors, ())
            # The synchronous per-acceptance theory call is retired (PRD R3);
            # the "empty means unknown, never invented" contract is pinned
            # directly on the confirmed fact above instead of on a theory
            # request. See test_fact_interview.py for the theory adapter's
            # own request-shaping contract, tested standalone.
            self.assertEqual(theory.calls, 0)


if __name__ == "__main__":
    unittest.main()
