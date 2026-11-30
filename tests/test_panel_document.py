"""Review-panel document (11-27-review-panel chunk 1): question pairing,
``render_panel``, ``render_full`` byte-identity and the evidence-only quote check."""

from __future__ import annotations

import unittest

from socionics_agent.context import build_interview, document, render
from socionics_agent.interview.models import ConversationTurn
from socionics_agent.probe_bank import load_probe_bank
from socionics_agent.report.panel import evidence
from tests.test_context_document import _FakeConfirmedFacts, _FakeFact, _fixed_fixture, _provenance


def _state(turns, observations=(), facts=()):
    return type(
        "_State", (), {
            "run_id": "run_p", "conversation_id": "conv_p", "turns": tuple(turns),
            "element_observations": tuple(observations),
            "confirmed_facts": _FakeConfirmedFacts(facts), "event_life_domains": {},
        },
    )()


def _turn(turn_id, speaker, text, sequence, **kwargs):
    return ConversationTurn(
        turn_id=turn_id, speaker=speaker, text=text, sequence=sequence, conversation_id="conv_p", **kwargs,
    )


def _user_segments(turns):
    doc = build_interview.from_interview_state(_state(turns), probe_bank=load_probe_bank())
    return [segment for segment in doc.segments if segment.role == "user_turn"]


class QuestionPairingTests(unittest.TestCase):
    def test_pairs_each_user_turn_with_preceding_assistant_turn(self) -> None:
        segments = _user_segments([
            _turn("t1", "assistant", "你好，说说最近的事", 1),
            _turn("t2", "user", "我昨天加班了", 2),
            _turn("t3", "assistant", "当时怎么想", 3),
            _turn("t4", "user", "想早点收工", 4),
        ])
        self.assertEqual(segments[0].meta["question_text"], "你好，说说最近的事")
        self.assertEqual(segments[1].meta["question_text"], "当时怎么想")

    def test_no_question_omits_key(self) -> None:
        segments = _user_segments([_turn("t1", "user", "我先说一件事", 1)])
        self.assertNotIn("question_text", segments[0].meta)

    def test_consecutive_assistant_turns_use_the_last(self) -> None:
        segments = _user_segments([
            _turn("t1", "assistant", "第一句", 1),
            _turn("t2", "assistant", "第二句", 2),
            _turn("t3", "user", "回答", 3),
        ])
        self.assertEqual(segments[0].meta["question_text"], "第二句")

    def test_assistant_turn_before_previous_user_turn_is_not_reused(self) -> None:
        segments = _user_segments([
            _turn("t1", "assistant", "问题一", 1),
            _turn("t2", "user", "答一", 2),
            _turn("t3", "user", "又补充一句", 3),
        ])
        self.assertNotIn("question_text", segments[1].meta)

    def test_excluded_turn_kind_does_not_reset_pairing_window(self) -> None:
        segments = _user_segments([
            _turn("t1", "assistant", "问题一", 1),
            _turn("t2", "user", "[fact_verification] 确认", 2, turn_kind="verification"),
            _turn("t3", "user", "真正的回答", 3),
        ])
        self.assertEqual(segments[0].meta["question_text"], "问题一")


def _panel_fixture(*, with_question: bool = True) -> document.SubjectDocument:
    answer = document.Segment.create(
        subject_key="r_p", order=0, role="answer", text="我会先安抚对方",
        anchors={"question_id": "q07"}, meta={
            "elements": ["Fe"], "explicit_demands": ["NR"], "natural_observation_opportunities": ["EX"],
            "element_content": [], "question_text": "你如何表达情绪？",
        },
    )
    meta = {"turn_kind": "narrative", "turn_sequence": 4, "elements": ["Ti"], "explicit_demands": ["NR"]}
    if with_question:
        meta["question_text"] = "当时你怎么想？"
    turn = document.Segment.create(
        subject_key="r_p", order=1, role="user_turn", text="我觉得应该按流程来，像 ILE 那样",
        anchors={"turn_id": "t4", "probe_item_id": "probe_x"}, meta=meta,
    )
    fact = document.Segment.create(
        subject_key="r_p", order=2, role="accepted_fact", text="情境: x\n行动: y\n结果: z",
        anchors={"confirmation_id": "c1"}, meta={"life_domain": "work"},
    )
    return document.SubjectDocument(
        schema_version=document.SCHEMA_VERSION, subject_key="r_p", source_kind="mixed",
        provenance=_provenance(), segments=(answer, turn, fact), labels={},
    )


class RenderPanelTests(unittest.TestCase):
    def test_layout_pairs_question_and_strips_tags(self) -> None:
        text = render.render_panel(_panel_fixture(), budget_chars=10000).text
        self.assertIn("[q07]\n问: 你如何表达情绪？\n答: 我会先安抚对方", text)
        self.assertIn("[第4轮 | 用户发言]\n提问（不是证据）: 当时你怎么想？\n回答: 我", text)
        self.assertIn("[事件 1 | 领域: work]", text)
        for forbidden in ("回应探针", "元素:", "题面要求", "可自然观察"):
            self.assertNotIn(forbidden, text)

    def test_user_turn_without_question_is_bare(self) -> None:
        text = render.render_panel(_panel_fixture(with_question=False), budget_chars=10000).text
        self.assertIn("[第4轮 | 用户发言]\n我觉得", text)
        self.assertNotIn("提问（不是证据）", text)

    def test_type_codes_masked(self) -> None:
        text = render.render_panel(_panel_fixture(), budget_chars=10000).text
        self.assertNotIn("ILE", text)
        self.assertIn("[类型代码]", text)

    def test_deterministic(self) -> None:
        first = render.render_panel(_panel_fixture(), budget_chars=10000)
        second = render.render_panel(_panel_fixture(), budget_chars=10000)
        self.assertEqual(first.context_digest, second.context_digest)
        self.assertEqual(first.text, second.text)

    def test_trimming_drops_question_with_its_answer(self) -> None:
        full = render.render_panel(_panel_fixture(), budget_chars=10000)
        header = len(render._header_line(_panel_fixture()))
        answer = next(entry for entry in full.manifest if entry.role == "answer")
        # Room for the questionnaire answer only: interview blocks go first.
        trimmed = render.render_panel(_panel_fixture(), budget_chars=header + answer.chars + 2 + 1)
        self.assertIn("你如何表达情绪？", trimmed.text)
        self.assertNotIn("当时你怎么想？", trimmed.text)
        self.assertNotIn("我觉得应该按流程来", trimmed.text)

    def test_manifest_offsets_work_with_reasons_helper(self) -> None:
        from socionics_agent.report.reasons import _segment_spans

        rendered = render.render_panel(_panel_fixture(), budget_chars=10000)
        spans = _segment_spans(rendered.text, rendered.manifest)
        self.assertEqual(len(spans), 3)
        start, end = spans[1][1], spans[1][2]
        self.assertTrue(rendered.text[start:end].startswith("[第4轮 | 用户发言]"))

    def test_render_full_ignores_question_text(self) -> None:
        with_question = render.render_full(_panel_fixture(), budget_chars=10000)
        without = render.render_full(_panel_fixture(with_question=False), budget_chars=10000)
        self.assertEqual(with_question.text, without.text)
        self.assertNotIn("提问（不是证据）", with_question.text)

    def test_render_full_digest_unchanged_for_fixed_fixture(self) -> None:
        self.assertEqual(
            render.render_full(_fixed_fixture(), budget_chars=10000).context_digest,
            "10f90576ed6dba86c0f7ef01132a887a50759735d3feb29a497eed7a6078e352",
        )


class EvidenceTests(unittest.TestCase):
    def test_question_only_quote_rejected_and_answer_quote_accepted(self) -> None:
        doc = _panel_fixture()
        self.assertEqual(evidence.filter_evidence_quotes(["当时你怎么想"], doc), ())
        self.assertEqual(evidence.filter_evidence_quotes(["你如何表达情绪"], doc), ())
        self.assertEqual(evidence.filter_evidence_quotes(["先安抚对方"], doc), ("先安抚对方",))
        self.assertEqual(evidence.filter_evidence_quotes(["按流程来"], doc), ("按流程来",))

    def test_accepts_fact_text_and_normalizes_punctuation(self) -> None:
        doc = _panel_fixture()
        self.assertEqual(evidence.filter_evidence_quotes(["行动: y"], doc), ("行动: y",))
        self.assertEqual(evidence.filter_evidence_quotes(["先，安抚 对方"], doc), ("先安抚对方",))

    def test_masked_quote_matches_masked_evidence(self) -> None:
        doc = _panel_fixture()
        self.assertEqual(evidence.filter_evidence_quotes(["像 [类型代码] 那样"], doc), ("像 [类型代码] 那样",))

    def test_unknown_quote_rejected(self) -> None:
        self.assertEqual(evidence.filter_evidence_quotes(["完全没出现过"], _panel_fixture()), ())


if __name__ == "__main__":
    unittest.main()
