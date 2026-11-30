"""Offline acceptance contracts for conversation fail-open, evidence fail-closed."""

from dataclasses import asdict
import json
from tempfile import TemporaryDirectory
import unittest

from dataclasses import replace

from socionics_agent.facts import FactCandidates
from socionics_agent.interview.conversation import route_user_text
from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.extractor import DeterministicFactExtractor
from socionics_agent.interview.models import ConversationTurn, Dialogue
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.progress import DraftExtraction, EventDraft
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


class _ConversationClient:
    """Exercise the production policy without a network client or model calls."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.requests = []

    def conversation(self, request):
        self.requests.append(request)
        operation = request["operation"]
        if operation == "conversation_route":
            text = request["user_text"]
            output = self.routes.get(text, asdict(route_user_text(text)))
            if isinstance(output, Exception):
                raise output
            return output
        if operation == "draft_follow_up":
            return {"field": request["details"]["requested_field"], "anchor_quote": None}
        if operation == "conversation_expression":
            details = request.get("details")
            if isinstance(details, dict) and details.get("kind") in {"revision_notice", "closing"}:
                return {"text": "可以先保留已经说过的内容，暂时不确定的部分不用补全。"}
            return {"text": "可以先保留已经说过的内容，你还记得别的细节吗？"}
        raise AssertionError(f"Unexpected fixture operation: {operation}")


class _Extractor:
    model_version = "resilience-acceptance.v1"

    def __init__(self, contribution=None):
        self.dialogues = []
        self.contribution = contribution
        self.delegate = DeterministicFactExtractor()

    def extract(self, dialogue):
        self.dialogues.append(dialogue)
        if self.contribution is not None:
            return self.contribution(dialogue)
        return self.delegate.extract(dialogue)


def _drafts(state):
    progress = state.progress
    return progress.suspended_drafts + ((progress.draft,) if progress.draft else ())


class ConversationResilienceAcceptanceTests(unittest.TestCase):
    def coordinator(self, root, *, client=None, extractor=None):
        self.theory = _RecordingTheory()
        self.extractor = extractor or _Extractor()
        return InterviewCoordinator(
            checkpoint_dir=root, run_id="resilience", extractor=self.extractor,
            theory_adapter=self.theory,
            conversation_policy=ProviderConversationPolicy(
                client or _ConversationClient(), model="offline-fixture",
            ),
        )

    def resume(self, root, coordinator):
        return InterviewCoordinator.resume(
            checkpoint_dir=root, run_id="resilience", extractor=self.extractor,
            theory_adapter=self.theory, conversation_policy=coordinator.conversation_policy,
        )

    def _seed_pending_candidate(self, coordinator, *, turn_id="seed", text=NARRATIVE):
        """Seed one pending candidate directly (legacy explicit-API path).

        ``submit_narrative`` now accepts a complete event immediately
        (present-and-continue); tests that specifically cover the explicit
        confirm/deny/correct API and a bound presentation over a queue seed
        a pending candidate directly instead.
        """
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

    def assert_private_turn(self, coordinator, text):
        turns = coordinator.store.load().turns
        self.assertTrue(any(turn.speaker == "user" and turn.text == text for turn in turns),
                        "The user's whole turn must survive in the private store")
        self.assertNotIn(text, json.dumps(coordinator.safe_summary(), ensure_ascii=False))

    def test_route_exception_retains_private_input_without_evidence_changes(self):
        secret = "私密输入：我今天重新整理了药品清单。"
        client = _ConversationClient({secret: TimeoutError("private-provider-detail")})
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, client=client)
            submitted = coordinator.submit_narrative(NARRATIVE)
            self.assertIsNone(submitted.error_code)
            ledger = coordinator.confirmed_facts
            inference = coordinator.state.inference_state
            calls = self.theory.calls
            extractions = len(self.extractor.dialogues)

            result = coordinator.handle_user_input(secret)

            self.assertEqual(result.state.confirmed_facts, ledger)
            self.assertEqual(result.state.inference_state, inference)
            self.assertEqual(self.theory.calls, calls)
            self.assertEqual(len(self.extractor.dialogues), extractions)
            with self.subTest("private retention"):
                self.assert_private_turn(coordinator, secret)
            restored = self.resume(root, coordinator)
            self.assertEqual(restored.confirmed_facts, ledger)
            self.assertEqual(restored.state.inference_state, inference)
            self.assertLessEqual(len(client.requests), 3, "No unbounded provider retry loop")
            self.assertNotIn("private-provider-detail", result.response.text)
            # Require disclosure of a technical interruption, not a fixed template.
            self.assertRegex(result.response.text.lower(),
                             r"技术|服务|系统|失败|故障|异常|超时|连接|technical|service|unavailable|timeout|failed")

    def test_route_exception_cannot_reuse_previous_confirmation_binding(self):
        message = "请解释一下刚才的说法"
        client = _ConversationClient({message: TimeoutError("fixture timeout")})
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, client=client)
            # A bound presentation over a still-pending candidate is now
            # only reachable through the legacy explicit-API/resume surface.
            candidate = self._seed_pending_candidate(coordinator)
            coordinator.start()
            coordinator.handle_user_input(message)
            result = coordinator.handle_user_input("确认")
            self.assertEqual(result.state.confirmed_facts.active_facts(), ())
            self.assertIn(candidate.candidate_id, result.state.pending_candidate_ids)
            self.assertEqual(self.theory.calls, 0)
            self.assertEqual(len(self.extractor.dialogues), 1)
            self.assertEqual(self.resume(root, coordinator).confirmed_facts.active_facts(), ())

    def test_nonmixed_extraneous_factual_text_uses_original_input(self):
        fabricated = "因素：为了炫耀。"
        route = asdict(route_user_text(NARRATIVE)) | {"factual_text": fabricated}
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, client=_ConversationClient({NARRATIVE: route}))
            result = coordinator.handle_user_input(NARRATIVE)
            self.assertIsNone(result.error_code)
            self.assertEqual(len(self.extractor.dialogues), 1,
                             "An irrelevant non-mixed span must not discard the contribution")
            self.assertEqual(self.extractor.dialogues[0].turns[-1].text, NARRATIVE)
            self.assertEqual(result.state.pending_candidate_ids, ())
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(self.theory.calls, 0)
            self.assertNotIn(fabricated, str(active[0].fact.to_dict()))
            self.assert_private_turn(coordinator, NARRATIVE)

    def test_confirm_a_infer_submit_b_deny_b_persists_a(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            first = coordinator.submit_narrative(NARRATIVE)
            a = first.state.confirmed_facts.active_facts()[0].candidate_id
            # The synchronous per-acceptance theory call is retired (PRD R3):
            # inference/judging now runs off the turn path.
            self.assertIsNone(coordinator.state.inference_state)
            active_a = coordinator.confirmed_facts.active_facts()
            second = coordinator.submit_narrative(NARRATIVE.replace("按时", "提前"))
            b = next(f.candidate_id for f in second.state.confirmed_facts.active_facts() if f.candidate_id != a)

            denied = coordinator.deny(b, response_turn_id="deny-b")

            self.assertIsNone(denied.error_code)
            self.assertEqual(denied.state.confirmed_facts.active_facts(), active_a)
            self.assertNotIn(b, denied.state.pending_candidate_ids)
            self.assertIsNone(denied.state.inference_state)
            self.assertEqual(self.theory.calls, 0)
            restored = self.resume(root, coordinator)
            self.assertEqual(restored.confirmed_facts, denied.state.confirmed_facts)
            self.assertEqual(restored.state.inference_state, denied.state.inference_state)
            self.assertNotIn(b, restored.state.pending_candidate_ids)

    def test_confirm_then_deny_remaining_queue_updates_confirmed_evidence(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            first = coordinator.submit_narrative(NARRATIVE)
            a = first.state.confirmed_facts.active_facts()[0].candidate_id
            second = coordinator.submit_narrative(NARRATIVE.replace("按时", "提前"))
            b = next(f.candidate_id for f in second.state.confirmed_facts.active_facts() if f.candidate_id != a)
            denied = coordinator.deny(b, response_turn_id="deny-b")
            self.assertIsNone(denied.error_code)
            self.assertEqual(denied.state.pending_candidate_ids, ())
            self.assertEqual([fact.candidate_id for fact in coordinator.confirmed_facts.active_facts()], [a])
            # Draining the queue by denial must not strand confirmed evidence,
            # but the synchronous per-acceptance theory call is retired
            # (PRD R3): the ledger itself is the source of truth here.
            self.assertEqual(self.theory.calls, 0)
            self.assertIsNone(denied.state.inference_state)
            restored = self.resume(root, coordinator)
            self.assertEqual(restored.state.inference_state, denied.state.inference_state)
            self.assertEqual(restored.confirmed_facts, denied.state.confirmed_facts)

    def test_clarification_preserves_requested_draft_field_across_resume(self):
        clarification = "你问的是哪种情境？"
        client = _ConversationClient({clarification: asdict(route_user_text("哪一部分？"))})
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, client=client)
            first = coordinator.handle_user_input("我买了一个键盘")
            draft = first.state.progress.draft
            requested = first.state.progress.requested_field
            self.assertEqual(requested, "situation")
            calls = len(self.extractor.dialogues)
            clarified = coordinator.handle_user_input(clarification)
            self.assertIsNone(clarified.error_code)
            self.assertEqual(clarified.state.progress.draft.scope_id, draft.scope_id)
            self.assertEqual(clarified.state.progress.draft.source_turns, draft.source_turns)
            self.assertEqual(clarified.state.progress.draft.actual_action, draft.actual_action)
            self.assertEqual(clarified.state.progress.requested_field, requested)
            self.assertEqual(len(self.extractor.dialogues), calls)
            coordinator = self.resume(root, coordinator)
            answered = coordinator.handle_user_input("for my desk")
            self.assertIsNone(answered.error_code)
            self.assertEqual(answered.state.progress.draft.situation, "for my desk")
            self.assertEqual(answered.state.progress.draft.actual_action, draft.actual_action)
            sources = set(answered.state.progress.draft.source_turns)
            self.assertFalse(any(turn.text == clarification and turn.turn_id in sources
                                 for turn in answered.state.turns))
            self.assertEqual(self.theory.calls, 0)

    def test_draft_correction_changes_only_requested_value_without_confirmation(self):
        correction = "不对，行动：我买了一个鼠标"
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            original = coordinator.handle_user_input("我买了一个键盘").state.progress.draft
            result = coordinator.handle_user_input(correction)
            self.assertIsNone(result.error_code)
            self.assertIsNotNone(result.state.progress.draft)
            self.assertEqual(result.state.progress.draft.scope_id, original.scope_id)
            self.assertEqual(result.state.progress.draft.actual_action, "我买了一个鼠标")
            self.assertIsNone(result.state.progress.draft.situation)
            self.assertIsNone(result.state.progress.draft.outcome)
            self.assertEqual(result.state.progress.draft.decision_factors, ())
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertEqual(result.state.confirmed_facts.active_facts(), ())
            self.assertEqual(self.theory.calls, 0)
            self.assert_private_turn(coordinator, correction)
            self.assertEqual(self.resume(root, coordinator).state.progress.draft, result.state.progress.draft)

    def test_two_partial_contributions_survive_as_separate_scoped_work(self):
        text = "我买了键盘。另外一件事，我去了公园。"

        def contributions(dialogue):
            sources = (dialogue.turns[-1].turn_id,)
            return DraftExtraction(drafts=(
                EventDraft("purchase", sources, actual_action="我买了键盘"),
                EventDraft("outing", sources, actual_action="我去了公园"),
            ))

        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, extractor=_Extractor(contributions))
            result = coordinator.handle_user_input(text)
            self.assertIsNone(result.error_code)
            self.assert_private_turn(coordinator, text)
            drafts = _drafts(self.resume(root, coordinator).state)
            self.assertEqual({draft.actual_action for draft in drafts}, {"我买了键盘", "我去了公园"})
            self.assertEqual(len({draft.scope_id for draft in drafts}), 2)
            self.assertTrue(all(draft.missing_fields for draft in drafts))
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertEqual(result.state.confirmed_facts.active_facts(), ())
            self.assertEqual(self.theory.calls, 0)

    def test_complete_plus_partial_keeps_partial_after_confirmation_and_resume(self):
        partial_action = "我去了公园"
        text = NARRATIVE + "\n另外一件事，我去了公园。"

        def contributions(dialogue):
            complete = DeterministicFactExtractor().extract(dialogue)
            partial = EventDraft("outing", (dialogue.turns[-1].turn_id,), actual_action=partial_action)
            return DraftExtraction(candidates=complete.candidates, drafts=(partial,))

        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, extractor=_Extractor(contributions))
            result = coordinator.handle_user_input(text)
            self.assertIsNone(result.error_code)
            # The complete event accepts immediately; the unrelated partial
            # draft is untouched and still awaits its own answer.
            self.assertEqual(result.state.pending_candidate_ids, ())
            self.assertEqual([draft.actual_action for draft in _drafts(result.state)], [partial_action])
            # Inference is deferred while the unrelated draft is still open;
            # it is not re-run until a later acceptance triggers it.
            self.assertEqual(self.theory.calls, 0)
            candidate = result.state.confirmed_facts.active_facts()[0].candidate_id
            restored = self.resume(root, coordinator)
            self.assertEqual([draft.actual_action for draft in _drafts(restored.state)], [partial_action])
            active = restored.confirmed_facts.active_facts()
            self.assertEqual([fact.candidate_id for fact in active], [candidate])
            self.assertTrue(all(fact.fact.actual_action != partial_action for fact in active))
            self.assert_private_turn(restored, text)

    def test_natural_confirm_uses_presented_binding_not_hidden_queue(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            # Two pending candidates only arise on the legacy explicit-API
            # surface now; seed the presented one first so it is the one
            # ``start`` binds and presents.
            visible = self._seed_pending_candidate(
                coordinator, turn_id="seed-visible", text=NARRATIVE.replace("按时", "提前"),
            ).candidate_id
            hidden = self._seed_pending_candidate(coordinator, turn_id="seed-hidden", text=NARRATIVE).candidate_id
            coordinator.start()
            self.assertEqual(coordinator.state.progress.confirmation.candidate_id, visible)
            result = coordinator.handle_user_input("确认")
            self.assertIsNone(result.error_code)
            self.assertEqual([fact.candidate_id for fact in result.state.confirmed_facts.active_facts()], [visible])
            self.assertIn(hidden, result.state.pending_candidate_ids)
            restored = self.resume(root, coordinator)
            self.assertEqual(restored.confirmed_facts, result.state.confirmed_facts)
            self.assertIn(hidden, restored.state.pending_candidate_ids)

    def test_unknown_reason_is_not_invented_or_reasked_after_review_resume(self):
        fragment = "情境：商店打折。\n行动：我买了键盘。\n结果：带回家了。"
        unknown = "我不知道当时为什么买，也想不起来原因。"
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            first = coordinator.handle_user_input(fragment)
            self.assertEqual(first.state.progress.requested_field, "decision_factors")
            result = coordinator.handle_user_input(unknown)
            self.assertIsNone(result.error_code)
            self.assert_private_turn(coordinator, unknown)
            coordinator = self.resume(root, coordinator)
            reviewed = coordinator.handle_user_input("继续核对")
            events = _drafts(reviewed.state) + tuple(candidate.fact for candidate in reviewed.state.pending_candidates)
            self.assertTrue(events, "Known event details must remain recoverable")
            self.assertTrue(all(not event.decision_factors for event in events))
            self.assertIn(first.state.progress.draft.actual_action, {event.actual_action for event in events})
            self.assertEqual(reviewed.state.confirmed_facts.active_facts(), ())
            self.assertEqual(self.theory.calls, 0, "Unknown motives are not theory evidence")
            self.assertNotEqual(reviewed.state.progress.requested_field, "decision_factors",
                                "Resuming must not restart the same unanswerable question")
            # Either defer the draft or present known facts with empty motives.
            if reviewed.state.pending_candidates:
                candidate = reviewed.state.pending_candidates[0].candidate_id
                confirmed = coordinator.confirm(candidate, response_turn_id="confirm-known-details")
                self.assertIsNone(confirmed.error_code)
                self.assertTrue(all(not fact.fact.decision_factors
                                    for fact in confirmed.state.confirmed_facts.active_facts()))
                self.assertTrue(all(not fact["decision_factors"] for fact in self.theory.received))


if __name__ == "__main__":
    unittest.main()
