"""Expression-layer contracts: composer plumbing, validation, and fallback."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from socionics_agent.facts import EventFact, FactCandidate
from socionics_agent.interview.conversation_provider import (
    RETIRED_PHRASES,
    ProviderConversationPolicy,
    validate_expression,
)
from socionics_agent.interview.models import ConversationContext, ExpressionIntent
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.progress import EventDraft
from socionics_agent.interview.renderer import ConversationRenderer
from tests.test_conversation_provider import StructuredClient


class _StubComposer:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def compose(self, intent, state):
        self.calls.append(intent)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _draft():
    return EventDraft("scope", ("source",), actual_action="我买了键盘")


class ComposerFallbackTests(unittest.TestCase):
    def _coordinator(self, root):
        return InterviewCoordinator(checkpoint_dir=root, run_id="expression")

    def test_valid_composed_text_is_used(self):
        with TemporaryDirectory() as root:
            state = self._coordinator(root).state
            composer = _StubComposer(["你当时具体做了什么？"])
            renderer = ConversationRenderer(composer=composer)
            response = renderer.render_draft_question(
                _draft(), ConversationContext(), requested_field="situation", state=state,
            )
            self.assertEqual(response.text, "你当时具体做了什么？")

    def test_exception_falls_back_and_logs(self):
        with TemporaryDirectory() as root:
            state = self._coordinator(root).state
            composer = _StubComposer([TimeoutError("boom")])
            renderer = ConversationRenderer(composer=composer)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
                response = renderer.render_draft_question(
                    _draft(), ConversationContext(), requested_field="situation", state=state,
                )
            self.assertEqual(response.text, "那是在什么情况下？")
            self.assertTrue(any("fallback:field_question" in line for line in logs.output))

    def test_retired_phrase_falls_back_and_logs(self):
        with TemporaryDirectory() as root:
            state = self._coordinator(root).state
            composer = _StubComposer(["这样理解准确吗？"])
            renderer = ConversationRenderer(composer=composer)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
                response = renderer.render_draft_question(
                    _draft(), ConversationContext(), requested_field="situation", state=state,
                )
            self.assertEqual(response.text, "那是在什么情况下？")
            self.assertTrue(any("fallback:field_question" in line for line in logs.output))

    def test_missing_question_mark_falls_back(self):
        with TemporaryDirectory() as root:
            state = self._coordinator(root).state
            composer = _StubComposer(["你当时做了什么"])
            renderer = ConversationRenderer(composer=composer)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
                response = renderer.render_draft_question(
                    _draft(), ConversationContext(), requested_field="situation", state=state,
                )
            self.assertEqual(response.text, "那是在什么情况下？")
            self.assertTrue(any("fallback:field_question" in line for line in logs.output))

    def test_personality_label_falls_back(self):
        with TemporaryDirectory() as root:
            state = self._coordinator(root).state
            composer = _StubComposer(["你是不是EIE？"])
            renderer = ConversationRenderer(composer=composer)
            response = renderer.render_draft_question(
                _draft(), ConversationContext(), requested_field="situation", state=state,
            )
            self.assertEqual(response.text, "那是在什么情况下？")

    def test_measured_expression_stage_is_logged_on_a_successful_compose(self):
        # Defect 8: latency attribution needs a measured("expression") span
        # around every composer call, success or failure.
        with TemporaryDirectory() as root:
            state = self._coordinator(root).state
            composer = _StubComposer(["你当时具体做了什么？"])
            renderer = ConversationRenderer(composer=composer)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
                renderer.render_draft_question(
                    _draft(), ConversationContext(), requested_field="situation", state=state,
                )
            self.assertTrue(any("stage=expression" in line for line in logs.output))

    def test_no_composer_or_no_state_never_calls_out(self):
        renderer = ConversationRenderer()
        response = renderer.render_draft_question(_draft(), ConversationContext(), requested_field="situation")
        self.assertEqual(response.text, "那是在什么情况下？")


class ProviderComposeTests(unittest.TestCase):
    def test_compose_sends_intent_details_and_validates_output(self):
        client = StructuredClient([{"text": "你当时具体做了什么？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose").state
            intent = ExpressionIntent(kind="field_question", requested_field="actual_action")
            text = policy.compose(intent, state)
            self.assertEqual(text, "你当时具体做了什么？")
            self.assertEqual(len(client.requests), 1)
            self.assertEqual(client.requests[0]["operation"], "conversation_expression")
            self.assertEqual(client.requests[0]["details"], intent.to_dict())

    def test_compose_rejects_non_question_output_for_question_kind(self):
        client = StructuredClient([{"text": "已经记下了。"}, {"text": "已经记下了。"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-reject").state
            intent = ExpressionIntent(kind="field_question", requested_field="situation")
            with self.assertRaises(ValueError):
                policy.compose(intent, state)

    def test_closing_that_ends_in_a_question_is_repaired_once(self):
        # Observed on DeepSeek-V4.1-Flash: a closing line sometimes ends with
        # a question and fails "must not end with a question". One repair
        # call names the rule; validation itself is unchanged.
        client = StructuredClient([{"text": "今天就聊到这里，还有想补充的吗？"}, {"text": "今天就聊到这里，谢谢你。"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-repair").state
            text = policy.compose(ExpressionIntent(kind="closing"), state)
        self.assertEqual(text, "今天就聊到这里，谢谢你。")
        self.assertEqual(len(client.requests), 2)
        self.assertNotIn("rejected", client.requests[0]["instruction"])
        self.assertIn("expression must not end with a question", client.requests[1]["instruction"])

    def test_closing_still_invalid_after_repair_raises_for_fallback(self):
        bad = {"text": "今天就聊到这里，还有想补充的吗？"}
        client = StructuredClient([bad, bad])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-repair-fail").state
            with self.assertRaises(ValueError):
                policy.compose(ExpressionIntent(kind="closing"), state)
        self.assertEqual(len(client.requests), 2)

    def test_compose_rephrases_a_probe_notice_as_a_question(self):
        client = StructuredClient([{"text": "遇到这种情况，你当时是怎么处理的？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-probe").state
            intent = ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？")
            text = policy.compose(intent, state)
            self.assertEqual(text, "遇到这种情况，你当时是怎么处理的？")
            self.assertTrue(text.endswith(("?", "？")))

    def test_compose_probe_output_still_rejects_a_label_leak(self):
        client = StructuredClient([{"text": "作为一个LII，你会怎么做？"}, {"text": "作为一个LII，你会怎么做？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-probe-leak").state
            intent = ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？")
            with self.assertRaises(ValueError):
                policy.compose(intent, state)

    def test_compose_probe_output_still_requires_a_question_mark(self):
        client = StructuredClient([{"text": "已经记下了。"}, {"text": "已经记下了。"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-probe-noq").state
            intent = ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？")
            with self.assertRaises(ValueError):
                policy.compose(intent, state)

    def test_compose_probe_rejects_a_fabricated_quoted_history(self):
        # Defect 5: the composer must never quote something the user never
        # said; "上海" appears nowhere in notice/facts_for_review.
        client = StructuredClient([{"text": "你之前提到“想去上海工作”，后来是怎么决定的？"}, {"text": "你之前提到“想去上海工作”，后来是怎么决定的？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-probe-fabricate").state
            intent = ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？")
            with self.assertRaises(ValueError):
                policy.compose(intent, state)

    def test_compose_probe_accepts_a_quote_grounded_in_a_recent_fact(self):
        client = StructuredClient([{"text": "你提到“重新安排了工作”，遇到类似情况你通常是自己决定还是找人商量？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="compose-probe-grounded").state
            intent = ExpressionIntent(
                kind="probe", notice="遇到类似情况你会怎么做？",
                facts_for_review=({"situation": "项目截止日期提前", "actual_action": "我重新安排了工作",
                                    "decision_factors": [], "outcome": "按时完成"},),
            )
            text = policy.compose(intent, state)
            self.assertIn("重新安排了工作", text)


class FinalReviewCompositionTests(unittest.TestCase):
    """Defect 3: a composed final review must actually recap the events."""

    def _fact(self, **overrides):
        values = dict(
            event_id="event_1", situation="项目截止日期提前", actual_action="我重新安排了工作",
            outcome="按时完成", source_turns=("turn_1",),
        )
        values.update(overrides)
        return EventFact(**values)

    def test_composed_reply_that_ignores_the_facts_falls_back(self):
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="final-review-fallback").state
            composer = _StubComposer(["上个月你拒绝去上海后，领导后来具体怎么帮你争取到远程带团队的？"])
            renderer = ConversationRenderer(composer=composer)
            response = renderer.render_final_review((self._fact(),), ConversationContext(), state=state)
            self.assertIn("重新安排了工作", response.text)
            self.assertNotIn("上海", response.text)

    def test_composed_reply_that_recaps_the_fact_is_used(self):
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="final-review-used").state
            composer = _StubComposer(["你说重新安排了工作，最后按时完成了。有没有哪件记得不对？"])
            renderer = ConversationRenderer(composer=composer)
            response = renderer.render_final_review((self._fact(),), ConversationContext(), state=state)
            self.assertEqual(response.text, "你说重新安排了工作，最后按时完成了。有没有哪件记得不对？")

    def test_fallback_recap_avoids_a_ni_wo_collision_when_action_starts_with_wo(self):
        # Defect 7: "你我直接叫车了" reads wrong; the action already names "我".
        renderer = ConversationRenderer()
        fact = self._fact(actual_action="我直接叫车了")
        response = renderer.render_final_review((fact,), ConversationContext())
        self.assertIn("我直接叫车了", response.text)
        self.assertNotIn("你我直接叫车了", response.text)

    def test_fallback_recap_avoids_doubling_a_leading_time_word_in_situation(self):
        renderer = ConversationRenderer()
        fact = self._fact(situation="当时项目紧急")
        response = renderer.render_final_review((fact,), ConversationContext())
        self.assertIn("当时项目紧急", response.text)
        self.assertNotIn("当时当时项目紧急", response.text)

    def test_confirmation_fallback_avoids_a_ni_wo_collision(self):
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="confirmation-fallback").state
            renderer = ConversationRenderer()
            candidate = FactCandidate(candidate_id="cand_1", fact=self._fact(actual_action="我直接叫车了"))
            response = renderer.render_confirmation((candidate,), ConversationContext(), state=state)
            self.assertIn("我直接叫车了", response.text)
            self.assertNotIn("你我直接叫车了", response.text)

    def test_final_review_grounding_caps_at_first_six_facts(self):
        # Defect 7: validate_expression only checks the first 6 facts, so a
        # composed reply that recaps the first 6 (each with a distinct,
        # >=4-character situation) but omits the 7th is accepted rather than
        # falling back to the numbered recap.
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="final-review-seven").state
            facts = tuple(self._fact(event_id=f"event_{i}", situation=f"项目情况{i}") for i in range(7))
            composed = "、".join(fact.situation for fact in facts[:6]) + "。有没有哪件记得不对？"
            composer = _StubComposer([composed])
            renderer = ConversationRenderer(composer=composer)
            response = renderer.render_final_review(facts, ConversationContext(), state=state)
            self.assertEqual(response.text, composed)

    def test_fallback_recap_drops_a_repeated_action_and_keeps_the_outcome(self):
        # Messy real fixture: actual_action restates a clause already present
        # verbatim in situation; the fallback must not repeat it, must never
        # double punctuation, and must still state the (non-duplicate) outcome.
        renderer = ConversationRenderer()
        fact = self._fact(
            situation="老产品线面临被砍掉的情况，我当时跟老板提过转做订阅；我提前半年就把自己调去了新团队。",
            actual_action="我当时跟老板提过转做订阅",
            outcome="他没同意；去年果然砍掉了。",
        )
        response = renderer.render_final_review((fact,), ConversationContext())
        self.assertNotIn("。。", response.text)
        self.assertNotIn("，，", response.text)
        # The action clause is a verbatim duplicate of part of the situation;
        # it must not be repeated as its own "你..." clause.
        self.assertEqual(response.text.count("跟老板提过转做订阅"), 1)
        self.assertIn("他没同意", response.text)
        self.assertIn("去年果然砍掉了", response.text)

    def test_fallback_recap_line_is_bounded_to_ninety_characters(self):
        renderer = ConversationRenderer()
        fact = self._fact(situation="很长的情境描述" * 20, actual_action="我做了决定", outcome="顺利完成")
        response = renderer.render_final_review((fact,), ConversationContext())
        line = response.text.splitlines()[0]
        # "1. " prefix plus the recap line itself.
        self.assertLessEqual(len(line) - len("1. "), 90)

    def test_confirmation_fallback_drops_a_repeated_action(self):
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="confirmation-dedup").state
            renderer = ConversationRenderer()
            fact = self._fact(
                situation="老产品线面临被砍掉的情况，我当时跟老板提过转做订阅；我提前半年就把自己调去了新团队。",
                actual_action="我当时跟老板提过转做订阅",
                outcome="他没同意；去年果然砍掉了。",
            )
            candidate = FactCandidate(candidate_id="cand_dedup", fact=fact)
            response = renderer.render_confirmation((candidate,), ConversationContext(), state=state)
            self.assertNotIn("。。", response.text)
            self.assertEqual(response.text.count("跟老板提过转做订阅"), 1)
            self.assertIn("他没同意", response.text)


class ValidateExpressionTests(unittest.TestCase):
    def _state(self):
        return SimpleNamespace(turns=(), candidates=())

    def test_accepts_a_normal_question(self):
        text = validate_expression("那是在什么情况下？", ExpressionIntent(kind="field_question"), self._state())
        self.assertEqual(text, "那是在什么情况下？")

    def test_rejects_each_retired_phrase(self):
        for phrase in RETIRED_PHRASES:
            with self.subTest(phrase=phrase):
                with self.assertRaises(ValueError):
                    validate_expression(phrase + "？", ExpressionIntent(kind="field_question"), self._state())

    def test_question_kind_requires_trailing_question_mark(self):
        with self.assertRaises(ValueError):
            validate_expression("那是在什么情况下。", ExpressionIntent(kind="field_question"), self._state())

    def test_non_question_kind_rejects_trailing_question_mark(self):
        with self.assertRaises(ValueError):
            validate_expression("已经记下了？", ExpressionIntent(kind="revision_notice"), self._state())

    def test_probe_rejects_a_quoted_span_absent_from_notice_and_facts(self):
        intent = ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？")
        with self.assertRaises(ValueError):
            validate_expression("你之前提到“想去上海工作”，后来呢？", intent, self._state())

    def test_probe_accepts_a_quoted_span_from_notice(self):
        intent = ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？")
        text = validate_expression("你觉得“遇到类似情况你会怎么做”？", intent, self._state())
        self.assertEqual(text, "你觉得“遇到类似情况你会怎么做”？")

    def test_probe_accepts_a_quoted_span_from_facts_for_review(self):
        intent = ExpressionIntent(
            kind="probe", notice="遇到类似情况你会怎么做？",
            facts_for_review=({"situation": "项目截止日期提前", "actual_action": "我重新安排了工作",
                                "decision_factors": [], "outcome": "按时完成"},),
        )
        text = validate_expression("你提到“重新安排了工作”，遇到类似情况你会怎么做？", intent, self._state())
        self.assertIn("重新安排了工作", text)

    def test_probe_rejects_a_characterizing_reply(self):
        intent = ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？")
        with self.assertRaises(ValueError):
            validate_expression("你之前那样处理，像是先判断环境再行动，遇到类似情况你会怎么做？", intent, self._state())

    def test_continue_after_fact_rejects_a_characterizing_reply(self):
        intent = ExpressionIntent(kind="continue_after_fact")
        with self.assertRaises(ValueError):
            validate_expression("看得出你倾向于先观察再决定，接下来发生了什么？", intent, self._state())

    def test_final_review_length_cap_scales_with_fact_count(self):
        facts_for_review = tuple(
            {"situation": f"情境详情编号{i}", "actual_action": f"行动详情编号{i}",
             "decision_factors": [], "outcome": f"结果详情编号{i}"}
            for i in range(3)
        )
        intent = ExpressionIntent(kind="final_review", facts_for_review=facts_for_review)
        recap = "、".join(fact["situation"] + fact["actual_action"] + fact["outcome"] for fact in facts_for_review)
        long_text = recap + "补充内容" * 30 + "有没有哪件记得不对？"
        self.assertLessEqual(len(long_text), 60 + 130 * len(facts_for_review))
        text = validate_expression(long_text, intent, self._state())
        self.assertEqual(text, long_text)
        with self.assertRaises(ValueError):
            validate_expression(long_text + "过长内容" * 200 + "？", intent, self._state())

    def test_non_final_review_kind_keeps_the_short_length_cap(self):
        with self.assertRaises(ValueError):
            validate_expression("那是在什么情况下？" + "补充" * 200, ExpressionIntent(kind="field_question"), self._state())

    def test_field_question_is_not_guarded_against_characterization_phrases(self):
        # The characterization guard is scoped to probe/continue_after_fact
        # only (design amendment); other question kinds are unaffected.
        text = validate_expression("你似乎提到过这件事，那是在什么情况下？", ExpressionIntent(kind="field_question"), self._state())
        self.assertIn("似乎", text)


class ThirdPartyQuestionInstructionTests(unittest.TestCase):
    """Defect 4: prompts must steer away from asking about another person's actions."""

    def test_compose_instruction_forbids_third_party_questions(self):
        client = StructuredClient([{"text": "你当时具体做了什么？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="third-party-compose").state
            policy.compose(ExpressionIntent(kind="continue_after_fact"), state)
        self.assertIn("never about what another person did or decided",
                      client.requests[0]["instruction"])

    def test_compose_instruction_for_probe_forbids_characterization(self):
        client = StructuredClient([{"text": "遇到类似情况你会怎么做？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="probe-compose").state
            policy.compose(ExpressionIntent(kind="probe", notice="遇到类似情况你会怎么做？"), state)
        self.assertIn("Never characterize the user's style", client.requests[0]["instruction"])

    def test_compose_instruction_for_continue_after_fact_forbids_characterization(self):
        client = StructuredClient([{"text": "接下来发生了什么？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="continue-compose").state
            policy.compose(ExpressionIntent(kind="continue_after_fact"), state)
        self.assertIn("Never characterize the user's style", client.requests[0]["instruction"])

    def test_respond_instruction_forbids_third_party_questions(self):
        from socionics_agent.interview.conversation import ConversationRoute
        client = StructuredClient([{"text": "你当时是怎么决定的？"}])
        policy = ProviderConversationPolicy(client, model="fixture")
        with TemporaryDirectory() as root:
            state = InterviewCoordinator(checkpoint_dir=root, run_id="third-party-respond").state
            policy.respond("我买了键盘", ConversationRoute("conversation"), state)
        self.assertIn("never about what another person did or decided",
                      client.requests[0]["instruction"])


class DeterministicQuestionMarkTests(unittest.TestCase):
    def test_question_and_conversation_kinds_end_with_a_question_mark(self):
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="deterministic-e2e")
            transcript = [
                coordinator.start(),
                coordinator.handle_user_input("我买了一个新键盘"),
                coordinator.handle_user_input("在办公室"),
                coordinator.handle_user_input("因为需要"),
                coordinator.handle_user_input("后来发现不合适"),
                coordinator.handle_user_input("有什么建议吗"),
            ]
            for result in transcript:
                if result.response is None:
                    continue
                # ``conversation`` kind is free text from the (here, deterministic offline)
                # conversation policy; only renderer-owned intents are governed by AC5.
                if result.response.kind in {"question", "narrative_request"}:
                    self.assertTrue(result.response.text.endswith(("?", "？")),
                                    f"{result.response.kind!r} did not end with a question: {result.response.text!r}")


class RetiredPhraseGrepTests(unittest.TestCase):
    def test_no_retired_phrase_remains_in_the_interview_package(self):
        package_dir = Path(__file__).resolve().parents[1] / "socionics_agent" / "interview"
        # conversation_provider.py legitimately holds the RETIRED_PHRASES catalog
        # itself (used to reject them); every other module must never emit one.
        for path in package_dir.glob("*.py"):
            if path.name == "conversation_provider.py":
                continue
            content = path.read_text(encoding="utf-8")
            for phrase in RETIRED_PHRASES:
                self.assertNotIn(phrase, content, f"{phrase!r} found in {path}")


if __name__ == "__main__":
    unittest.main()
