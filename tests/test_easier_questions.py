"""Questioning principles: concrete scenes first, what happened before why."""

from __future__ import annotations

from tempfile import TemporaryDirectory
import unittest

from socionics_agent.interview import renderer
from socionics_agent.interview.conversation import ConversationRoute
from socionics_agent.interview.conversation_provider import (
    RETIRED_PHRASES,
    ProviderConversationPolicy,
)
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.models import ExpressionIntent
from tests.test_conversation_provider import StructuredClient

ABSTRACT_WORDS = ("决定", "拿主意", "拍板", "选择", "考虑", "意外", "做选择")
FIXED_OPENINGS = (renderer._OPENING_WARM, renderer._OPENING_CONCISE)
FIXED_TEXTS = FIXED_OPENINGS + (
    renderer._NON_EVENT_TEXT,
    renderer._CONTINUE_WITH_MISSING.format(missing_fact="时间安排"),
    renderer._CONTINUE_WITHOUT_MISSING,
    renderer._DRAFT_EXHAUSTED_TEXT,
)


def _compose_instruction(intent: ExpressionIntent) -> str:
    client = StructuredClient([{"text": "后来怎么样了？"}])
    policy = ProviderConversationPolicy(client, model="fixture")
    with TemporaryDirectory() as root:
        state = InterviewCoordinator(checkpoint_dir=root, run_id="easier").state
        policy.compose(intent, state)
    return client.requests[0]["instruction"]


class NewEventInstructionTests(unittest.TestCase):
    def test_new_event_kinds_anchor_on_time_and_scene_and_narrow_after_refusal(self):
        for kind in ("opening", "non_event", "continue_after_fact"):
            text = _compose_instruction(ExpressionIntent(kind=kind))
            self.assertIn("recent time window", text, kind)
            self.assertIn("small things are fine", text, kind)
            self.assertIn("narrow instead of repeating", text, kind)
            self.assertIn("那说说昨天吧，昨天下午你在干嘛？", text, kind)

    def test_respond_default_uses_the_new_event_rule(self):
        client = StructuredClient([{"text": "昨天下午你在干嘛？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="easier-respond").state
            policy.respond("没有", ConversationRoute("clarification"), state)
        text = client.requests[0]["instruction"]
        self.assertIn("recent time window", text)
        self.assertIn("narrow instead of repeating", text)
        self.assertNotIn("what the user actually did, decided", text)

    def test_support_reply_adds_optional_easy_question_unless_stopping_or_distress(self):
        client = StructuredClient([{"text": "没事。那说说昨天吧，昨天下午你在干嘛？不想聊也可以直接说。"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="easier-support").state
            policy.respond("没有", ConversationRoute("support"), state)
        text = client.requests[0]["instruction"]
        self.assertIn("Unless the user explicitly asked to stop or skip", text)
        self.assertIn("recent time window", text)
        self.assertIn("Frame it as optional", text)
        self.assertIn("offer to pause or switch topics and ask no probing question", text)

    def test_probe_instruction_is_unchanged_by_the_new_event_rule(self):
        text = _compose_instruction(ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？"))
        self.assertNotIn("recent time window", text)
        self.assertIn("keep its meaning and target exactly", text)


class FieldGuidanceTests(unittest.TestCase):
    def test_each_field_gets_what_happened_first_guidance(self):
        expected = {
            "situation": "当时是在哪、跟谁一起？",
            "actual_action": "你先做的是哪一步？然后呢？",
            "decision_factors": "最先冒出来的念头",
            "outcome": "后来怎么样了？",
        }
        for field, fragment in expected.items():
            text = _compose_instruction(ExpressionIntent(kind="field_question", requested_field=field))
            self.assertIn(fragment, text, field)
        text = _compose_instruction(
            ExpressionIntent(kind="field_question", requested_field="decision_factors"))
        self.assertIn("both come from the user's own words", text)


class FixedTextTests(unittest.TestCase):
    def test_openings_avoid_abstract_framing_words_and_end_with_a_question(self):
        for text in FIXED_OPENINGS:
            self.assertTrue(text.endswith(("?", "？")))
            for word in ABSTRACT_WORDS:
                self.assertNotIn(word, text)

    def test_fixed_texts_pass_retired_phrase_and_label_checks(self):
        for text in FIXED_TEXTS:
            self.assertTrue(text.endswith(("?", "？")), text)
            for phrase in RETIRED_PHRASES:
                self.assertNotIn(phrase, text)
            for word in ABSTRACT_WORDS:
                self.assertNotIn(word, text, text)


if __name__ == "__main__":
    unittest.main()
