"""Clarification streak: consecutive clarifications escalate, never stonewall."""

from dataclasses import replace
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.interview.conversation import ConversationRoute, DeterministicConversationPolicy
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.progress import ConversationProgress

CANNED = "这部分可以先放下"


class ScriptedPolicy(DeterministicConversationPolicy):
    """Routes by exact text; records every respond() call."""

    def __init__(self, fail_escalated: bool = False):
        self.calls: list[bool] = []
        self.fail_escalated = fail_escalated

    def route(self, text, state):
        return ConversationRoute("clarification" if text.startswith("clar") else "conversation")

    def respond(self, text, route, state, *, statement_only: bool = False, escalate_clarification: bool = False):
        self.calls.append(escalate_clarification)
        if escalate_clarification and self.fail_escalated:
            raise RuntimeError("provider down")
        return "换个说法：" + ("简单版？" if escalate_clarification else "再具体点？")


class ClarificationStreakTests(unittest.TestCase):
    def run_sequence(self, texts, **kwargs):
        policy = ScriptedPolicy(**kwargs)
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="streak", conversation_policy=policy)
            replies = [coordinator.handle_user_input(text) for text in texts]
        return policy, replies

    def test_screenshot_sequence_never_gets_the_canned_line(self):
        policy, replies = self.run_sequence(["clar1", "other", "other", "clar2", "clar3"])
        self.assertTrue(all(CANNED not in r.response.text for r in replies))
        self.assertEqual(policy.calls, [False] * 5)
        self.assertEqual(replies[-1].state.progress.clarification_streak, 2)

    def test_third_consecutive_clarification_escalates_through_the_model(self):
        policy, replies = self.run_sequence(["clar1", "clar2", "clar3", "clar4"])
        self.assertEqual(policy.calls, [False, False, True, True])
        self.assertIn("简单版", replies[2].response.text)
        self.assertEqual(replies[3].state.progress.clarification_streak, 4)

    def test_failed_escalated_call_falls_back_to_the_notice(self):
        policy, replies = self.run_sequence(["clar1", "clar2", "clar3"], fail_escalated=True)
        self.assertIsNone(replies[2].error_code)
        self.assertIn(CANNED, replies[2].response.text)

    def test_non_clarification_turn_resets_the_streak(self):
        policy, replies = self.run_sequence(["clar1", "clar2", "other", "clar3", "clar4"])
        self.assertEqual(policy.calls, [False] * 5)
        self.assertEqual(replies[2].state.progress.clarification_streak, 0)
        self.assertEqual(replies[4].state.progress.clarification_streak, 2)

    def test_old_checkpoint_with_clarification_key_loads(self):
        progress = ConversationProgress.from_dict({"topic": "x", "clarification_key": "unbound_conversation"})
        self.assertEqual(progress.clarification_streak, 0)
        self.assertNotIn("clarification_key", progress.to_dict())
        self.assertEqual(ConversationProgress.from_dict(progress.to_dict()), progress)
        with self.assertRaises(ValueError):
            replace(progress, clarification_streak=-1)

    def test_provider_escalation_instruction_reaches_the_request(self):
        from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
        from tests.test_conversation_provider import StructuredClient

        client = StructuredClient([{"text": "简单说，就是你当时具体做了什么？比如改了计划。也可以跳过，你想说哪件？"}] * 2)
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="esc", conversation_policy=policy)
            policy.respond("啥意思", ConversationRoute("clarification"), coordinator.state)
            policy.respond("啥意思", ConversationRoute("clarification"), coordinator.state,
                           escalate_clarification=True)
        self.assertNotIn("skip it", client.requests[0]["instruction"])
        self.assertIn("skip it", client.requests[1]["instruction"])


class RespondRepairTests(unittest.TestCase):
    def policy(self, responses):
        from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
        from tests.test_conversation_provider import StructuredClient

        client = StructuredClient(responses)
        return client, ProviderConversationPolicy(client, model="fixture")

    def respond(self, policy):
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="rep", conversation_policy=policy)
            return policy.respond("啥意思", ConversationRoute("clarification"), coordinator.state)

    def test_missing_question_mark_is_repaired_once_with_the_rule_text(self):
        client, policy = self.policy([{"text": "就是你当时怎么做的。"}, {"text": "就是你当时怎么做的？"}])
        self.assertEqual(self.respond(policy), "就是你当时怎么做的？")
        self.assertEqual(len(client.requests), 2)
        self.assertIn("must end with a concrete question", client.requests[1]["instruction"])
        self.assertNotIn("rejected", client.requests[0]["instruction"])

    def test_second_invalid_reply_raises_after_two_requests(self):
        client, policy = self.policy([{"text": "不是问句。"}, {"text": "还不是问句。"}, {"text": "x？"}])
        with self.assertRaises(ValueError):
            self.respond(policy)
        self.assertEqual(len(client.requests), 2)

    def test_provider_exception_is_not_repaired(self):
        client, policy = self.policy([RuntimeError("down"), {"text": "好的？"}])
        with self.assertRaises(RuntimeError):
            self.respond(policy)
        self.assertEqual(len(client.requests), 1)


if __name__ == "__main__":
    unittest.main()
