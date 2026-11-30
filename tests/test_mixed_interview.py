from dataclasses import replace
import json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.store import InterviewStoreError
from tests.test_conversation_first_interview import _CountingExtractor
from tests.test_conversation_provider import StructuredClient, route
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


def question(field="situation", anchor="我买了键盘"):
    return {"field": field, "anchor_quote": anchor}


class MixedInterviewTests(unittest.TestCase):
    def coordinator(self, root, responses=None):
        self.extractor = _CountingExtractor()
        self.theory = _RecordingTheory()
        self.client = StructuredClient(responses or [])
        return InterviewCoordinator(
            checkpoint_dir=root, run_id="mixed", extractor=self.extractor, theory_adapter=self.theory,
            conversation_policy=ProviderConversationPolicy(self.client, model="fixture") if responses is not None else None,
        )

    def test_offline_mixed_turn_extracts_only_factual_span(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            result = coordinator.handle_user_input("解释一下这个想法，同时我买了键盘")
            self.assertIsNone(result.error_code)
            self.assertIn("实际发生", result.response.text)
            self.assertEqual(result.response.text.count("？"), 1)
            self.assertEqual(result.state.progress.draft.actual_action, "我买了键盘")
            request = self.extractor.requests[-1]
            self.assertEqual([t["text"] for t in request["turns"]], ["我买了键盘"])
            self.assertEqual(self.theory.calls, 0)
            sources = [t for t in result.state.turns if t.is_source_turn]
            self.assertEqual(len(sources), 1)
            parent = next(t for t in result.state.turns if t.turn_id == sources[0].source_span.parent_turn_id)
            self.assertEqual(parent.turn_kind, "conversation_control")
            self.assertNotIn(parent.turn_id, request["user_turn_ids"])
            self.assertEqual(coordinator.store.load().to_checkpoint_dict(), result.state.to_checkpoint_dict())
            self.assertNotIn("我买了键盘", json.dumps(result.to_dict(safe=True), ensure_ascii=False))

    def test_semantic_mixed_reply_and_grounded_followup_are_separate(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, [
                route("mixed", factual_text="我买了键盘", conversation_text="解释一下这个想法"),
                {"text": "这个想法是先比较实际选择，再讨论差异。"}, question(),
            ])
            result = coordinator.handle_user_input("解释一下这个想法，同时我买了键盘")
            self.assertIsNone(result.error_code)
            self.assertIn("这个想法是先比较", result.response.text)
            self.assertIn("你提到“我买了键盘”", result.response.text)
            self.assertEqual(result.response.text.count("？"), 1)
            self.assertEqual([request["operation"] for request in self.client.requests],
                             ["conversation_route", "conversation_expression", "conversation_expression"])
            self.assertEqual(self.client.requests[1]["user_text"], "解释一下这个想法")
            self.assertEqual(result.state.progress.draft.actual_action, "我买了键盘")
            self.assertEqual(result.state.progress.requested_field, "situation")
            self.assertEqual([t.text for t in result.state.turns[-2:]],
                             ["这个想法是先比较实际选择，再讨论差异。", "你提到“我买了键盘”。那是在什么情况下？"])
            self.assertEqual(self.theory.calls, 0)

    def test_complete_mixed_turn_accepts_the_event_and_keeps_the_canonical_conversational_reply(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, [
                route("mixed", factual_text=NARRATIVE, conversation_text="解释一下"),
                {"text": "这里的意思是比较实际发生的事。"},
                {"text": "记下了，还有没有另一件类似的事，你当时怎么处理的？"},
            ])
            result = coordinator.handle_user_input("解释一下；" + NARRATIVE)
            # Present-and-continue: the event accepts immediately; the
            # conversational answer is a separate, distinct turn.
            self.assertEqual(result.response.kind, "question")
            self.assertTrue(result.response.text.startswith("这里的意思"))
            self.assertFalse(result.state.turns[-1].text.startswith("这里的意思"))
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(self.theory.calls, 0)
            self.assertEqual(coordinator.store.load().pending_candidate_ids, result.state.pending_candidate_ids)

    def test_invalid_mixed_spans_and_topic_spans_do_not_extract(self):
        for response in (
            route("mixed", factual_text="invented", conversation_text="解释一下"),
            route("mixed", factual_text="解释一下这个想法", conversation_text="解释一下"),
            route("topic_change", factual_text="我买了键盘", conversation_text="解释一下"),
            route("mixed", factual_text="我买了键盘", conversation_text="解释一下", correction_field="outcome"),
        ):
            with self.subTest(response=response), TemporaryDirectory() as root:
                coordinator = self.coordinator(root, [response])
                before = coordinator.state.to_checkpoint_dict()
                coordinator.handle_user_input("解释一下这个想法，同时我买了键盘")
                self.assertEqual(self.extractor.calls, 0)
                self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
                self.assertEqual(coordinator.store.load().turns[-2].text, "解释一下这个想法，同时我买了键盘")
                self.assertFalse(coordinator.state.turns[-2].is_source_turn)

    def test_skip_and_correction_take_precedence_over_mixed_fixture(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            coordinator.handle_user_input("我买了键盘")
            draft = coordinator.state.progress.draft
            skipped = coordinator.handle_user_input("先跳过，同时我买了键盘")
            self.assertEqual(self.extractor.calls, 1)
            self.assertIsNone(skipped.state.progress.draft)
            self.assertEqual(skipped.state.progress.suspended_drafts[0].source_turns, draft.source_turns)
            self.assertEqual(skipped.state.progress.suspended_drafts[0].field_statuses["situation"], "declined")
            self.assertIsNone(skipped.state.progress.requested_field)
            coordinator.submit_narrative(NARRATIVE)
            corrected = coordinator.handle_user_input("不对，结果：延期了")
            # The correction supersedes the already-accepted fact immediately.
            active = corrected.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.outcome, "延期了")

    def test_topic_instructions_and_skip_cannot_become_mixed_evidence(self):
        cases = [
            ("解释一下，同时我想聊旅行", "解释一下", "我想聊旅行"),
            ("先跳过，同时我买了键盘", "先跳过", "我买了键盘"),
            ("换个话题，同时我买了键盘", "换个话题", "我买了键盘"),
            ("Explain this; talk about buying a keyboard", "Explain this", "talk about buying a keyboard"),
        ]
        for text, conversation, factual in cases:
            with self.subTest(text=text), TemporaryDirectory() as root:
                coordinator = self.coordinator(root, [route("mixed", factual_text=factual, conversation_text=conversation)])
                before = coordinator.state.to_checkpoint_dict()
                coordinator.handle_user_input(text)
                self.assertEqual(self.extractor.calls, 0)
                self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
                self.assertEqual(coordinator.store.load().turns[-2].text, text)
                self.assertFalse(coordinator.state.turns[-2].is_source_turn)
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            coordinator.handle_user_input("我想聊旅行，不是这件事")
            self.assertEqual(self.extractor.calls, 0)

    def test_mixed_failures_do_not_commit_half_a_turn(self):
        for boundary in ("expression", "extract", "save"):
            with self.subTest(boundary=boundary), TemporaryDirectory() as root:
                replies = [route("mixed", factual_text="我买了键盘", conversation_text="解释一下")]
                replies += [TimeoutError()] if boundary == "expression" else [{"text": "解释内容。"}, question()]
                coordinator = self.coordinator(root, replies)
                before = coordinator.state.to_checkpoint_dict()
                if boundary == "expression":
                    result = coordinator.handle_user_input("解释一下，同时我买了键盘")
                else:
                    owner, method = (coordinator.extractor, "extract") if boundary == "extract" else (coordinator.store, "save")
                    with patch.object(owner, method, side_effect=OSError("failure")):
                        result = coordinator.handle_user_input("解释一下，同时我买了键盘")
                if boundary == "save":
                    self.assertIsNotNone(result.error_code)
                    self.assertEqual(coordinator.state.to_checkpoint_dict(), before)
                    self.assertEqual(coordinator.store.load().to_checkpoint_dict(), before)
                elif boundary == "expression":
                    self.assertIsNone(result.error_code)
                    self.assertEqual(result.state.progress.draft.actual_action, "我买了键盘")
                    self.assertIn("技术问题", result.response.text)
                    self.assertEqual(result.state.confirmed_facts.active_facts(), ())
                else:
                    self.assertIsNotNone(result.error_code)
                    self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
                    self.assertEqual(coordinator.store.load().turns[-2].text, "解释一下，同时我买了键盘")
                    self.assertFalse(coordinator.state.turns[-2].is_source_turn)

    def test_followup_rejects_invalid_anchor_field_multiple_questions_and_timeout(self):
        for output in (question(anchor="高昂价格"), question(field="outcome"),
                       question() | {"question": "当时在哪里？后来如何？"}, TimeoutError()):
            with self.subTest(output=output), TemporaryDirectory() as root:
                coordinator = self.coordinator(root, [route("event_contribution"), output])
                result = coordinator.handle_user_input("我买了键盘")
                self.assertIsNone(result.error_code)
                self.assertEqual(result.response.text, "你提到“我买了键盘”。那是在什么情况下？")
                self.assertEqual(len(self.client.requests), 2)
                self.assertEqual(result.state.progress.draft.actual_action, "我买了键盘")
                self.assertEqual(result.state.progress.requested_field, "situation")
                self.assertEqual(self.theory.calls, 0)

    def test_followup_rejects_provider_authored_premises_even_with_valid_anchor(self):
        for anchor in ("键盘", "我买了键盘"):
            with self.subTest(anchor=anchor), TemporaryDirectory() as root:
                output = {"field": "situation", "anchor_quote": anchor,
                          "question": "你因为价格太贵退货了吗？"}
                coordinator = self.coordinator(root, [route("event_contribution"), output])
                result = coordinator.handle_user_input("我买了键盘")
                self.assertEqual(result.response.text, "你提到“我买了键盘”。那是在什么情况下？")
                self.assertNotIn("退货", result.response.text)
                self.assertNotIn("价格", result.response.text)
                self.assertIsNone(result.state.progress.draft.situation)
                self.assertIsNone(result.state.progress.draft.outcome)
                self.assertEqual(result.state.progress.draft.decision_factors, ())
                self.assertEqual(result.state.progress.requested_field, "situation")
                self.assertEqual(self.theory.calls, 0)
                self.assertEqual(len(self.client.requests), 2)
                self.assertEqual(self.client.requests[0]["operation"], "conversation_route")

    def test_followup_anchor_cannot_drop_source_negation_or_quote_generated_text(self):
        for anchor in ("我买了键盘", "买了键盘", "因为价格太贵"):
            with self.subTest(anchor=anchor), TemporaryDirectory() as root:
                coordinator = self.coordinator(root, [route("event_contribution"), question(anchor=anchor)])
                result = coordinator.handle_user_input("我没有买了键盘")
                self.assertEqual(result.response.text, "你提到“我没有买了键盘”。那是在什么情况下？")

    def test_constrained_questions_match_each_requested_field(self):
        from socionics_agent.interview.models import ConversationTurn
        from socionics_agent.interview.progress import EventDraft
        expected = {
            "situation": "那是在什么情况下？",
            "actual_action": "你当时具体做了什么？",
            "decision_factors": "那会儿脑子里最先冒出来的念头是什么？",
            "outcome": "后来呢，结果怎么样？",
        }
        for field, wording in expected.items():
            with self.subTest(field=field), TemporaryDirectory() as root:
                coordinator = self.coordinator(root, [question(field=field)])
                turn = ConversationTurn("source", "user", "我买了键盘", 1, coordinator.state.conversation_id)
                fields = dict(situation="在商店", actual_action="我买了键盘", decision_factors=("手感",), outcome="不合适")
                fields[field] = () if field == "decision_factors" else None
                draft = EventDraft("scope", (turn.turn_id,), **fields)
                response = coordinator.conversation_policy.draft_follow_up(draft, field, coordinator.state.with_turn(turn))
                self.assertEqual(response, f"你提到“我买了键盘”。{wording}")
                self.assertEqual(response.count("？"), 1)

    def test_excerpt_restore_rejects_invalid_offsets(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            coordinator.handle_user_input("解释一下，同时我买了键盘")
            turns = list(coordinator.state.turns)
            source_index = next(i for i, turn in enumerate(turns) if turn.is_source_turn)
            source = turns[source_index]
            turns[source_index] = replace(source, source_span=replace(source.source_span, start=0))
            with self.assertRaises(InterviewStoreError):
                coordinator.store.save(replace(coordinator.state, turns=tuple(turns)))

    def test_contextual_question_is_not_an_extraction_source_after_resume(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root, [route("event_contribution"), question()])
            coordinator.handle_user_input("我买了键盘")
            resumed = InterviewCoordinator.resume(checkpoint_dir=root, run_id="mixed", extractor=self.extractor,
                                                  theory_adapter=self.theory)
            resumed.handle_user_input("for my desk")
            texts = [t["text"] for t in self.extractor.requests[-1]["turns"]]
            self.assertEqual(texts, ["我买了键盘", "for my desk"])
            self.assertEqual(resumed.state.progress.draft.situation, "for my desk")
