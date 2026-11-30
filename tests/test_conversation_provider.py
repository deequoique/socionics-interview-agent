from __future__ import annotations

from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.interview.conversation import ConversationRoute
from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.extractor import ProviderFactExtractor, _deterministic_payload
from socionics_agent.interview.orchestrator import InterviewCoordinator
from tests.test_conversation_first_interview import _CountingExtractor
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


def route(kind, **changes):
    return dict(kind=kind, new_event=False,
                correction_field=None, correction_value=None,
                factual_text=None, conversation_text=None, target_index=None) | changes


class StructuredClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def conversation(self, request):
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class ConversationProviderTests(unittest.TestCase):
    def coordinator(self, root, client):
        self.extractor = _CountingExtractor()
        self.theory = _RecordingTheory()
        return InterviewCoordinator(checkpoint_dir=root, run_id="semantic", extractor=self.extractor,
                                    theory_adapter=self.theory,
                                    conversation_policy=ProviderConversationPolicy(client, model="fixture"))

    def test_event_conversation_and_assent_proceed_without_confidence(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                route("conversation"), {"text": "What is a recent career decision you made?"},
                route("event_contribution"), {"text": "Got it, what else did you decide recently?"},
                route("assent"), {"text": "Sure, what else happened recently?"},
            ])
            coordinator = self.coordinator(root, client)
            result = coordinator.handle_user_input("I'd like to discuss my career")
            self.assertEqual(result.response.text, "What is a recent career decision you made?")
            self.assertEqual(self.extractor.calls, 0)
            result = coordinator.handle_user_input(NARRATIVE)
            # Present-and-continue: the event is accepted immediately and the
            # reply is already a forward question, not a confirmation prompt.
            self.assertEqual(result.response.kind, "question")
            self.assertEqual(self.extractor.calls, 1)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(self.theory.calls, 0)
            target = result.state.confirmed_facts.active_facts()[0].candidate_id
            result = coordinator.handle_user_input("yes")
            self.assertIsNone(result.error_code)
            self.assertEqual([fact.candidate_id for fact in result.state.confirmed_facts.active_facts()], [target])
            self.assertEqual(self.theory.calls, 0)
            self.assertNotIn("confidence", ConversationRoute.__dataclass_fields__)
            self.assertEqual(client.responses, [])

    def test_production_extractor_selects_semantic_policy_automatically(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([route("conversation"), {"text": "What choice are you comparing?"}])
            extractor = ProviderFactExtractor(client, model="fixture")
            coordinator = InterviewCoordinator(checkpoint_dir=root, extractor=extractor)
            result = coordinator.handle_user_input("Can you explain what this means?")
            self.assertEqual(result.response.text, "What choice are you comparing?")
            self.assertEqual(extractor.requests, [])
            self.assertIsInstance(coordinator.conversation_policy, ProviderConversationPolicy)

    def test_provider_extractor_passes_active_scope_for_short_answer_continuation(self):
        requests = []

        def extract(request):
            requests.append(request)
            latest = request["turns"][-1]
            return _deterministic_payload(
                latest["text"],
                latest["turn_id"],
                request["conversation_id"],
                request["requested_field"],
                request["active_scope_id"],
            )

        with TemporaryDirectory() as root:
            extractor = ProviderFactExtractor(extract, model="fixture")
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="provider-continuation",
                                               extractor=extractor)
            first = coordinator.submit_narrative("I bought a keyboard", turn_id="first")
            active_scope = first.state.progress.draft.scope_id

            result = coordinator.submit_narrative("At my desk", turn_id="second")

            self.assertEqual(requests[-1]["active_scope_id"], active_scope)
            self.assertEqual(result.state.progress.draft.scope_id, active_scope)
            self.assertEqual(result.state.progress.draft.situation, "At my desk")
            self.assertEqual(result.state.progress.suspended_drafts, ())

    def test_semantic_paraphrases_bypass_extraction_with_contextual_replies(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                route("conversation"), {"text": "It means looking at what actually happened."},
                route("conversation"), {"text": "可以从购买东西或安排时间这类小决定想起。"},
                route("support"), {"text": "可以跳过，不需要勉强回忆。"},
            ])
            coordinator = self.coordinator(root, client)
            coordinator.handle_user_input("Could you unpack that for me?")
            coordinator.handle_user_input("有没有别的角度供我参考？")
            result = coordinator.handle_user_input("这段先留白吧")
            self.assertEqual(result.response.kind, "support")
            self.assertEqual(self.extractor.calls, 0)
            self.assertEqual(self.theory.calls, 0)
            self.assertEqual(len(client.requests), 6)
            context = client.requests[-1]["context"]
            self.assertIn("Could you unpack that", context["recent_dialogue"][0]["text"])
            self.assertNotIn("inference_state", context)
            self.assertTrue(all(not turn.is_source_turn for turn in coordinator.state.turns))

    def test_semantic_unknown_and_skip_answers_preserve_bounded_draft_semantics(self):
        cases = (
            ("还没结果", "unknown", False),
            ("先跳过，同时我买了键盘", "declined", True),
        )
        for text, expected_status, suspended in cases:
            with self.subTest(text=text), TemporaryDirectory() as root:
                client = StructuredClient([
                    {"text": "后来呢，结果怎么样？"}, route("support"), {"text": "已记录，先不追问这部分。"},
                ])
                coordinator = self.coordinator(root, client)
                coordinator.submit_narrative(NARRATIVE.split("结果：")[0])
                self.assertEqual(coordinator.state.progress.requested_field, "outcome")

                result = coordinator.handle_user_input(text)

                draft = (result.state.progress.suspended_drafts[0]
                         if suspended else result.state.progress.draft)
                self.assertEqual(draft.field_statuses["outcome"], expected_status)
                self.assertIsNone(draft.outcome)
                self.assertIsNone(result.state.progress.requested_field)
                self.assertEqual(self.extractor.calls, 1)
                self.assertEqual([request["operation"] for request in client.requests],
                                 ["conversation_expression", "conversation_route", "conversation_expression"])
                self.assertEqual(self.theory.calls, 0)

    def test_semantic_bilingual_correction_supersedes_the_active_fact_immediately(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                {"text": "记下了，还有其他类似的经历吗？"},
                route("correction", correction_field="outcome", correction_value="delayed"),
                {"text": "了解，还有别的类似经历吗？"},
            ])
            coordinator = self.coordinator(root, client)
            coordinator.submit_narrative(NARRATIVE)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(self.theory.calls, 0)
            # A correction of an already-accepted fact supersedes it
            # immediately; it never waits for a second assent.
            revised = coordinator.handle_user_input("No, the outcome was delayed")
            self.assertEqual(revised.state.confirmed_facts.active_facts()[0].fact.outcome, "delayed")
            self.assertEqual(self.theory.calls, 0)

    def test_invalid_and_unavailable_routing_preserves_durable_state(self):
        invalid = ["not-json", {}, [], None, route("unknown"), route(None),
                   route("assent", new_event=1), route("assent", correction_field="unknown"),
                   route("assent", correction_value=3),
                   TimeoutError("timeout"), AdapterError("provider unavailable"),
                   route("assent") | {"confirm": True},
                   route("correction"),
                   route("correction", correction_field="outcome", correction_value="invented"),
                   route("assent", target_index=1)]
        invalid.extend({key: value for key, value in route("assent").items() if key != missing}
                       for missing in route("assent"))
        for output in invalid:
            with self.subTest(output=output), TemporaryDirectory() as root:
                client = StructuredClient([output])
                coordinator = self.coordinator(root, client)
                before = coordinator.state.to_checkpoint_dict()
                result = coordinator.handle_user_input("unclear")
                self.assertEqual(result.response.kind, "conversation")
                self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
                self.assertEqual(coordinator.state.pending_candidate_ids, tuple(before["pending_candidate_ids"]))
                self.assertEqual(coordinator.state.turns[-2].text, "unclear")
                self.assertFalse(coordinator.state.turns[-2].is_source_turn)
                self.assertEqual(coordinator.store.load().to_checkpoint_dict(), coordinator.state.to_checkpoint_dict())
                self.assertEqual(self.extractor.calls, 0)
                self.assertEqual(self.theory.calls, 0)
                self.assertIsNone(coordinator._bound_candidate())

    def test_untyped_policy_route_cannot_authorize_confirmation(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, StructuredClient([]))
            coordinator.submit_narrative(NARRATIVE)
            before = coordinator.state.to_checkpoint_dict()
            with patch.object(coordinator.conversation_policy, "route", return_value=route("assent")):
                result = coordinator.handle_user_input("yes")
            self.assertEqual(result.response.kind, "conversation")
            self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
            self.assertEqual(coordinator.state.turns[-2].text, "yes")
            self.assertFalse(coordinator.state.turns[-2].is_source_turn)
            self.assertEqual(coordinator.store.load().to_checkpoint_dict(), coordinator.state.to_checkpoint_dict())
            self.assertIsNone(coordinator._bound_candidate())
            # The synchronous per-acceptance theory call is retired (PRD R3):
            # the event was already accepted by submit_narrative, and the
            # untyped route response must not trigger a theory call either.
            self.assertEqual(self.theory.calls, 0)

    def test_expression_failure_preserves_durable_state_and_invalidates_visible_target(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                {"text": "记下了，还有其他类似的经历吗？"}, route("conversation"), TimeoutError("failed"),
            ])
            coordinator = self.coordinator(root, client)
            coordinator.submit_narrative(NARRATIVE)
            before = coordinator.state.to_checkpoint_dict()
            result = coordinator.handle_user_input("Explain that please")
            self.assertEqual(result.error_code, "conversation_provider_failed")
            self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
            self.assertEqual(coordinator.store.load().turns[-2].text, "Explain that please")
            self.assertFalse(coordinator.store.load().turns[-2].is_source_turn)
            self.assertIsNone(coordinator._bound_candidate())

    def test_recent_dialogue_excludes_verification_and_system_turns(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                {"text": "记下了，还有其他类似的经历吗？"},
                route("conversation"), {"text": "当然，你想聊聊什么？"},
            ])
            coordinator = self.coordinator(root, client)
            coordinator.submit_narrative(NARRATIVE)
            self.assertTrue(any(turn.turn_kind == "verification" for turn in coordinator.state.turns))
            self.assertTrue(any(turn.speaker == "system" for turn in coordinator.state.turns))

            coordinator.handle_user_input("随便聊聊")

            route_request = next(
                request for request in client.requests if request["operation"] == "conversation_route"
            )
            dialogue = route_request["context"]["recent_dialogue"]
            self.assertTrue(dialogue)
            self.assertFalse(any(turn["turn_kind"] == "verification" for turn in dialogue))
            self.assertFalse(any(turn["speaker"] == "system" for turn in dialogue))

    def test_topic_switch_expression_is_contextual_and_does_not_edit_ledger(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                {"text": "记下了，还有其他类似的经历吗？"},
                route("topic_change"), {"text": "旅行的话，你最近想去哪里？"},
                route("assent"), {"text": "你是指旅行还是刚才的事件？"},
            ])
            coordinator = self.coordinator(root, client)
            coordinator.submit_narrative(NARRATIVE)
            self.assertEqual(len(coordinator.confirmed_facts.active_facts()), 1)
            candidates = coordinator.state.candidates
            result = coordinator.handle_user_input("我想聊旅行，不是这件事")
            self.assertIn("旅行", result.response.text)
            self.assertEqual(coordinator.state.candidates, candidates)
            result = coordinator.handle_user_input("yes")
            self.assertIsNone(result.error_code)
            self.assertEqual(result.response.kind, "conversation")
            self.assertEqual(len(coordinator.confirmed_facts.active_facts()), 1)

    def test_route_context_flags_in_final_review(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                {"text": "记下了，还有其他类似的经历吗？"},
                route("finish"), {"text": "你说重新安排了工作，最后按时完成了。有没有哪件记得不对？"},
                route("conversation"), {"text": "当然，你想聊聊什么？"},
            ])
            coordinator = self.coordinator(root, client)
            coordinator.submit_narrative(NARRATIVE)
            coordinator.handle_user_input("差不多了")

            coordinator.handle_user_input("随便聊聊")

            route_requests = [request for request in client.requests
                              if request["operation"] == "conversation_route"]
            self.assertEqual(len(route_requests), 2)
            self.assertFalse(route_requests[0]["context"]["in_final_review"])
            self.assertTrue(route_requests[1]["context"]["in_final_review"])

    def test_route_schema_requires_target_index(self):
        from socionics_agent.interview.conversation_provider import _ROUTE_SCHEMA
        self.assertIn("target_index", _ROUTE_SCHEMA["properties"])
        self.assertIn("target_index", _ROUTE_SCHEMA["required"])

    def test_responses_sdk_receives_structured_contract_and_store_false(self):
        class ResponseClient:
            def __init__(self):
                self.responses = self
                self.calls = []

            def create(self, **kwargs):
                self.calls.append(kwargs)
                return route("conversation") if len(self.calls) == 1 else {"text": "Here is a concrete explanation, what did you do?"}

        with TemporaryDirectory() as root:
            client = ResponseClient()
            coordinator = self.coordinator(root, client)
            coordinator.handle_user_input("Explain")
            self.assertEqual(len(client.calls), 2)
            for call in client.calls:
                self.assertFalse(call["store"])
                self.assertTrue(call["text"]["format"]["strict"])
                self.assertEqual(call["input"][0]["role"], "system")
            schema = client.calls[0]["text"]["format"]["schema"]
            self.assertEqual(set(schema["properties"]), set(route("conversation")))
            self.assertEqual(set(schema["required"]), set(route("conversation")))
            self.assertFalse(schema["additionalProperties"])
            self.assertNotIn("confidence", client.calls[0]["input"][0]["content"])

    def test_provider_extraction_rejects_assistant_control_and_verification_sources(self):
        for kind, speaker in (("assistant_response", "assistant"), ("conversation_control", "user"), ("verification", "user")):
            with self.subTest(kind=kind):
                from socionics_agent.interview.models import ConversationTurn, Dialogue
                turns = (ConversationTurn("ineligible", speaker, "context", 1, "conv", turn_kind=kind),
                         ConversationTurn("eligible", "user", NARRATIVE, 2, "conv"))
                payload = _deterministic_payload(NARRATIVE, "ineligible", "conv")
                extractor = ProviderFactExtractor(lambda request: payload)
                with self.assertRaises(Exception):
                    extractor.extract(Dialogue("conv", turns))

    def test_semantic_new_event_suspends_unrelated_draft(self):
        with TemporaryDirectory() as root:
            client = StructuredClient([
                route("event_contribution"), {"text": "当时是什么情况？"},
                route("event_contribution", new_event=True), {"text": "那次是什么情况？"},
            ])
            coordinator = self.coordinator(root, client)
            coordinator.handle_user_input("我买了键盘")
            old = coordinator.state.progress.draft
            coordinator.handle_user_input("Yesterday I rearranged my work")
            self.assertEqual(coordinator.state.progress.suspended_drafts, (old,))
            self.assertEqual(coordinator.state.progress.draft.actual_action, "Yesterday I rearranged my work")
            self.assertEqual(self.theory.calls, 0)

    def test_partial_provider_fields_remain_absent_until_complete(self):
        from socionics_agent.interview.models import ConversationTurn, Dialogue
        from socionics_agent.interview.progress import DraftExtraction
        turn = ConversationTurn("user", "user", "I bought a keyboard", 1, "conv")
        payload = _deterministic_payload(turn.text, turn.turn_id, "conv")
        extractor = ProviderFactExtractor(lambda request: payload)
        result = extractor.extract(Dialogue("conv", (turn,)))
        self.assertIsInstance(result, DraftExtraction)
        self.assertEqual(result.candidates, ())
        self.assertIsNone(result.drafts[0].situation)
        self.assertIsNone(result.drafts[0].outcome)
        self.assertEqual(result.drafts[0].decision_factors, ())

    def test_invalid_partial_provider_sources_and_factors_are_rejected(self):
        from socionics_agent.interview.models import ConversationTurn, Dialogue
        turn = ConversationTurn("user", "user", "keyboard", 1, "conv")
        for key, invalid in (("source_turns", "user"), ("source_turns", ["user", "user"]),
                             ("decision_factors", "invented")):
            with self.subTest(key=key, invalid=invalid):
                payload = _deterministic_payload(turn.text, turn.turn_id, "conv")
                payload["candidates"][0]["fact"][key] = invalid
                payload["candidates"][0]["missing_fields"] = ["outcome", "situation"]
                extractor = ProviderFactExtractor(lambda request: payload)
                with self.assertRaises(Exception):
                    extractor.extract(Dialogue("conv", (turn,)))


if __name__ == "__main__":
    unittest.main()
