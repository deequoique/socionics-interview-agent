"""``socionics_agent.context``: per-run document view (PRD ``09-26-context-document``).

Covers the document model (round trips, validation), both builders (AC1,
AC2), label masking (AC4), deterministic rendering and budget trimming
(AC3), the real 24Q corpus smoke test (AC5, skipped when the private file
is absent), the new ``config.context_budget_chars()`` accessor (this task
may not edit ``tests/test_config.py``), and a static import-graph guard
(review gate: no ``socionics_agent.web``/provider import from this package).
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent import config
from socionics_agent.calibration.corpus import (
    DEFAULT_NORMALIZED_PATH,
    NormalizedAnswer,
    NormalizedRecord,
    load_partitions,
)
from socionics_agent.constants import QUESTION_IDS
from socionics_agent.context import build_interview, build_questionnaire, document, labels, render
from socionics_agent.errors import SchemaError, ValidationError
from socionics_agent.facts import RawElementObservation
from socionics_agent.interview.models import ConversationTurn
from socionics_agent.interview.observations import ElementObservation
from socionics_agent.probe_bank import load_probe_bank
from socionics_agent.theory_metadata import load_theory_metadata

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def _env(**changes):
    _MISSING = object()
    saved = {key: os.environ.get(key, _MISSING) for key in changes}
    try:
        for key, value in changes.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        for key, value in saved.items():
            if value is _MISSING:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


# --- document.py: model ------------------------------------------------------


class SegmentTests(unittest.TestCase):
    def test_create_round_trips_through_to_dict_from_dict(self) -> None:
        segment = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="line one\n\nline two",
            anchors={"question_id": "q01"}, meta={"elements": ["Fe"]},
        )
        self.assertTrue(segment.segment_id.startswith("seg_"))
        self.assertEqual(segment.paragraphs, ((0, 8), (10, 18)))
        restored = document.Segment.from_dict(segment.to_dict())
        self.assertEqual(restored, segment)

    def test_stable_id_depends_on_subject_role_and_anchors_only(self) -> None:
        first = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="text one", anchors={"question_id": "q01"}, meta={},
        )
        same_anchor_different_text = document.Segment.create(
            subject_key="r_a", order=5, role="answer", text="a completely different text", anchors={"question_id": "q01"}, meta={"x": 1},
        )
        different_anchor = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="text one", anchors={"question_id": "q02"}, meta={},
        )
        self.assertEqual(first.segment_id, same_anchor_different_text.segment_id)
        self.assertNotEqual(first.segment_id, different_anchor.segment_id)

    def test_rejects_unknown_role(self) -> None:
        with self.assertRaises(ValidationError):
            document.Segment.create(subject_key="r_a", order=0, role="bogus", text="x", anchors={}, meta={})

    def test_rejects_empty_text(self) -> None:
        with self.assertRaises(SchemaError):
            document.Segment.create(subject_key="r_a", order=0, role="answer", text="   ", anchors={}, meta={})


class ParagraphSplitTests(unittest.TestCase):
    def test_single_paragraph_no_blank_lines(self) -> None:
        self.assertEqual(document.split_paragraphs("hello world"), ((0, 11),))

    def test_two_paragraphs_separated_by_blank_line(self) -> None:
        text = "para one\n\npara two"
        self.assertEqual(document.split_paragraphs(text), ((0, 8), (10, 18)))
        self.assertEqual(text[0:8], "para one")
        self.assertEqual(text[10:18], "para two")

    def test_multi_line_paragraph_keeps_internal_newline(self) -> None:
        text = "line1\nline2\n\nline3"
        paragraphs = document.split_paragraphs(text)
        self.assertEqual(paragraphs, ((0, 11), (13, 18)))
        self.assertEqual(text[0:11], "line1\nline2")

    def test_empty_text_has_no_paragraphs(self) -> None:
        self.assertEqual(document.split_paragraphs(""), ())


def _provenance(**overrides) -> document.Provenance:
    base = dict(
        question_bank_version="core_24q.v1", theory_metadata_digest="digest", probe_bank_digest=None,
        render_version=document.RENDER_VERSION,
    )
    base.update(overrides)
    return document.Provenance(**base)


class SubjectDocumentTests(unittest.TestCase):
    def test_to_dict_from_dict_round_trip(self) -> None:
        segment = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="hi", anchors={"question_id": "q01"}, meta={},
        )
        doc = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="questionnaire",
            provenance=_provenance(), segments=(segment,), labels={"reference_label": "ILE"},
        )
        restored = document.SubjectDocument.from_dict(doc.to_dict())
        self.assertEqual(restored.subject_key, doc.subject_key)
        self.assertEqual(restored.labels, doc.labels)
        self.assertEqual(len(restored.segments), 1)

    def test_document_digest_stable_for_same_inputs(self) -> None:
        segment = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="hi", anchors={"question_id": "q01"}, meta={},
        )
        doc1 = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="questionnaire",
            provenance=_provenance(), segments=(segment,), labels={},
        )
        doc2 = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="questionnaire",
            provenance=_provenance(), segments=(segment,), labels={},
        )
        self.assertEqual(doc1.document_digest(), doc2.document_digest())

    def test_rejects_non_contiguous_order(self) -> None:
        segment = document.Segment.create(
            subject_key="r_a", order=5, role="answer", text="hi", anchors={"question_id": "q01"}, meta={},
        )
        with self.assertRaises(ValidationError):
            document.SubjectDocument(
                schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="questionnaire",
                provenance=_provenance(), segments=(segment,), labels={},
            )

    def test_rejects_non_string_reference_label(self) -> None:
        segment = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="hi", anchors={"question_id": "q01"}, meta={},
        )
        with self.assertRaises(SchemaError):
            document.SubjectDocument(
                schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="questionnaire",
                provenance=_provenance(), segments=(segment,), labels={"reference_label": 123},
            )


class MergeTests(unittest.TestCase):
    def test_merge_orders_questionnaire_before_interview(self) -> None:
        answer = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="answer text", anchors={"question_id": "q01"}, meta={},
        )
        turn = document.Segment.create(
            subject_key="r_a", order=0, role="user_turn", text="turn text", anchors={"turn_id": "t1"}, meta={},
        )
        doc_questionnaire = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="questionnaire",
            provenance=_provenance(), segments=(answer,), labels={"reference_label": "ILE"},
        )
        doc_interview = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="interview",
            provenance=_provenance(question_bank_version=None, theory_metadata_digest=None), segments=(turn,), labels={},
        )
        merged = document.merge([doc_interview, doc_questionnaire])
        self.assertEqual(merged.source_kind, "mixed")
        self.assertEqual([segment.role for segment in merged.segments], ["answer", "user_turn"])
        self.assertEqual([segment.order for segment in merged.segments], [0, 1])
        self.assertEqual(merged.labels["reference_label"], "ILE")

    def test_merge_rejects_mismatched_subject_key(self) -> None:
        segment_a = document.Segment.create(
            subject_key="r_a", order=0, role="answer", text="x", anchors={"question_id": "q01"}, meta={},
        )
        segment_b = document.Segment.create(
            subject_key="r_b", order=0, role="answer", text="y", anchors={"question_id": "q01"}, meta={},
        )
        doc_a = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_a", source_kind="questionnaire",
            provenance=_provenance(), segments=(segment_a,), labels={},
        )
        doc_b = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_b", source_kind="questionnaire",
            provenance=_provenance(), segments=(segment_b,), labels={},
        )
        with self.assertRaises(ValueError):
            document.merge([doc_a, doc_b])


# --- build_questionnaire.py (AC1) --------------------------------------------


class FromNormalizedRecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.metadata = load_theory_metadata()
        self.bank = build_questionnaire.load_question_bank()

    def test_full_24_answers_in_order_with_metadata(self) -> None:
        record = NormalizedRecord(
            respondent_id="r_full0000000000000001", reference_label="ILE", quality_status="core_24q",
            is_retest=False,
            answers=tuple(NormalizedAnswer(question_id=qid, text=f"回答 {qid}") for qid in QUESTION_IDS),
        )
        doc = build_questionnaire.from_normalized_record(record, metadata=self.metadata, bank=self.bank)
        self.assertEqual(len(doc.segments), 24)
        self.assertEqual([segment.anchors["question_id"] for segment in doc.segments], list(QUESTION_IDS))
        self.assertEqual(doc.provenance.missing_question_ids, ())
        self.assertEqual(doc.labels["reference_label"], "ILE")
        q07 = doc.segments[QUESTION_IDS.index("q07")]
        self.assertEqual(q07.meta["elements"], ["Fe"])
        self.assertEqual(q07.meta["explicit_demands"], [])
        self.assertEqual(q07.meta["natural_observation_opportunities"], ["EX", "ST"])
        self.assertIsInstance(q07.meta["question_text"], str)

    def test_sparse_record_keeps_only_present_questions(self) -> None:
        record = NormalizedRecord(
            respondent_id="r_sparse000000000000001", reference_label=None, quality_status="core_24q",
            is_retest=False, answers=(NormalizedAnswer(question_id="q07", text="仅有一题的回答"),),
        )
        doc = build_questionnaire.from_normalized_record(record, metadata=self.metadata, bank=self.bank)
        self.assertEqual(len(doc.segments), 1)
        self.assertEqual(doc.segments[0].anchors["question_id"], "q07")
        self.assertEqual(len(doc.provenance.missing_question_ids), 23)
        self.assertNotIn("q07", doc.provenance.missing_question_ids)
        self.assertEqual(doc.labels, {})

    def test_bank_is_optional(self) -> None:
        record = NormalizedRecord(
            respondent_id="r_nobank0000000000000001", reference_label=None, quality_status="core_24q",
            is_retest=False, answers=(NormalizedAnswer(question_id="q01", text="答案"),),
        )
        doc = build_questionnaire.from_normalized_record(record, metadata=self.metadata, bank=None)
        self.assertIsNone(doc.segments[0].meta["question_text"])
        self.assertIsNone(doc.provenance.question_bank_version)


class FromImportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.metadata = load_theory_metadata()
        self.bank = build_questionnaire.load_question_bank()

    def test_requires_subject_key(self) -> None:
        with self.assertRaises(SchemaError):
            build_questionnaire.from_import({"answers": []}, metadata=self.metadata, bank=self.bank)

    def test_answers_produce_answer_segments(self) -> None:
        payload = {
            "subject_key": "run_1", "answers": [{"question_id": "q07", "text": "导入的回答"}],
            "self_report_type": "ILE", "demographics": {"age": 30},
        }
        doc = build_questionnaire.from_import(payload, metadata=self.metadata, bank=self.bank)
        self.assertEqual(len(doc.segments), 1)
        self.assertEqual(doc.segments[0].role, "answer")
        self.assertEqual(doc.segments[0].text, "导入的回答")
        # Reference/profile fields never leak into any segment or label.
        self.assertEqual(doc.labels, {})
        rendered_text = render.render_full(doc, budget_chars=10000, label_policy="keep").text
        self.assertNotIn("ILE", rendered_text)

    def test_free_text_produces_import_free_text_segment(self) -> None:
        payload = {"subject_key": "run_2", "free_text": "这是一段粘贴进来的问卷原文，不分题目。"}
        doc = build_questionnaire.from_import(payload, metadata=self.metadata, bank=self.bank)
        self.assertEqual([segment.role for segment in doc.segments], ["import_free_text"])
        self.assertEqual(len(doc.provenance.missing_question_ids), 24)

    def test_invalid_question_id_rejected(self) -> None:
        payload = {"subject_key": "run_3", "answers": [{"question_id": "q99", "text": "x"}]}
        with self.assertRaises(SchemaError):
            build_questionnaire.from_import(payload, metadata=self.metadata, bank=self.bank)


# --- build_interview.py (AC2) ------------------------------------------------


class _FakeConfirmedFacts:
    """Minimal duck-typed stand-in for ``ConfirmedFacts`` (real class needs a
    full ``FactVerification`` audit trail unrelated to what this builder
    reads)."""

    def __init__(self, facts, *, denied_confirmation_ids=()):
        self._facts = tuple(facts)
        self._denied = frozenset(denied_confirmation_ids)

    def active_facts(self):
        return tuple(fact for fact in self._facts if fact.confirmation_id not in self._denied)


class _FakeFact:
    def __init__(self, *, confirmation_id, situation, actual_action, outcome, decision_factors=()):
        self.confirmation_id = confirmation_id
        self.fact = type(
            "_EventFact", (), {
                "situation": situation, "actual_action": actual_action,
                "outcome": outcome, "decision_factors": decision_factors,
            },
        )()


class FromInterviewStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bank = load_probe_bank()
        self.probe = next(item for item in self.bank.items if item.role == "element_probe" and item.demands)

    def _observation(self, *, anchor_turn_id: str, probe_item_id: str) -> ElementObservation:
        return ElementObservation.from_raw_reflective(
            RawElementObservation(
                element=self.probe.element, attitude="acted_with", dimension_marker="cites_norms",
                evidence_span="按流程来", confidence=0.8,
            ),
            anchor_turn_id=anchor_turn_id, index=0, probe_item_id=probe_item_id, extraction_version="test.v1",
        )

    def test_excludes_verification_and_tags_probe_answer(self) -> None:
        turns = (
            ConversationTurn(turn_id="t1", speaker="assistant", text="你好", sequence=1, conversation_id="conv1"),
            ConversationTurn(turn_id="t2", speaker="user", text="今天和同事吵了一架", sequence=2, conversation_id="conv1"),
            ConversationTurn(turn_id="t3", speaker="assistant", text="当时你怎么想", sequence=3, conversation_id="conv1"),
            ConversationTurn(turn_id="t4", speaker="user", text="我觉得应该按流程来", sequence=4, conversation_id="conv1"),
            ConversationTurn(
                turn_id="t5", speaker="user", text="[fact_verification] 确认一下",
                sequence=5, conversation_id="conv1", turn_kind="verification",
            ),
        )
        observation = self._observation(anchor_turn_id="t4", probe_item_id=self.probe.item_id)
        active = _FakeFact(confirmation_id="c1", situation="deadline", actual_action="replanned", outcome="done", decision_factors=("time",))
        withdrawn = _FakeFact(confirmation_id="c2", situation="other", actual_action="other action", outcome="other outcome")
        confirmed_facts = _FakeConfirmedFacts((active, withdrawn), denied_confirmation_ids=("c2",))

        state = type(
            "_State", (), {
                "run_id": "run_conv1", "conversation_id": "conv1", "turns": turns,
                "element_observations": (observation,),
                "confirmed_facts": confirmed_facts, "event_life_domains": {"c1": "work"},
            },
        )()

        doc = build_interview.from_interview_state(state, probe_bank=self.bank)
        self.assertEqual(doc.subject_key, "run_conv1")
        roles = [segment.role for segment in doc.segments]
        self.assertEqual(roles, ["user_turn", "user_turn", "accepted_fact"])
        turn_ids = [segment.anchors["turn_id"] for segment in doc.segments if segment.role == "user_turn"]
        self.assertEqual(turn_ids, ["t2", "t4"])

        probe_answer_segment = next(segment for segment in doc.segments if segment.anchors.get("turn_id") == "t4")
        self.assertEqual(probe_answer_segment.meta["elements"], [self.probe.element])
        self.assertEqual(probe_answer_segment.meta["explicit_demands"], list(self.probe.demands))

        non_probe_segment = next(segment for segment in doc.segments if segment.anchors.get("turn_id") == "t2")
        self.assertNotIn("elements", non_probe_segment.meta)

        fact_segments = [segment for segment in doc.segments if segment.role == "accepted_fact"]
        self.assertEqual(len(fact_segments), 1)
        self.assertEqual(fact_segments[0].anchors["confirmation_id"], "c1")
        self.assertEqual(fact_segments[0].meta["life_domain"], "work")
        self.assertIn("done", fact_segments[0].text)

    def test_unknown_probe_item_id_is_ignored_gracefully(self) -> None:
        turns = (ConversationTurn(turn_id="t1", speaker="user", text="一段回答", sequence=1, conversation_id="conv1"),)
        observation = self._observation(anchor_turn_id="t1", probe_item_id="probe_does_not_exist")
        state = type(
            "_State", (), {
                "run_id": "run_conv1", "conversation_id": "conv1", "turns": turns,
                "element_observations": (observation,),
                "confirmed_facts": _FakeConfirmedFacts(()), "event_life_domains": {},
            },
        )()
        doc = build_interview.from_interview_state(state, probe_bank=self.bank)
        self.assertNotIn("elements", doc.segments[0].meta)

    def test_subject_key_falls_back_to_conversation_id_when_run_id_missing(self) -> None:
        """Older duck-typed state doubles without ``run_id`` still work (see
        ``build_interview._subject_key``); real ``InterviewState`` always has
        ``run_id``, so this path is a fallback, not the normal case."""

        turns = (ConversationTurn(turn_id="t1", speaker="user", text="一段回答", sequence=1, conversation_id="conv_only"),)
        state = type(
            "_State", (), {
                "conversation_id": "conv_only", "turns": turns, "element_observations": (),
                "confirmed_facts": _FakeConfirmedFacts(()), "event_life_domains": {},
            },
        )()
        doc = build_interview.from_interview_state(state, probe_bank=self.bank)
        self.assertEqual(doc.subject_key, "conv_only")

    def test_merges_with_import_document_sharing_run_id(self) -> None:
        """PRD R3: ``merge`` requires the import document (``subject_key`` =
        run id) and the interview document to share one subject key -- this
        only holds because ``from_interview_state`` reads ``run_id``."""

        turns = (ConversationTurn(turn_id="t1", speaker="user", text="访谈里的一段回答", sequence=1, conversation_id="conv1"),)
        state = type(
            "_State", (), {
                "run_id": "run_shared", "conversation_id": "conv1", "turns": turns,
                "element_observations": (), "confirmed_facts": _FakeConfirmedFacts(()), "event_life_domains": {},
            },
        )()
        interview_doc = build_interview.from_interview_state(state, probe_bank=self.bank)
        self.assertEqual(interview_doc.subject_key, "run_shared")

        import_payload = {"subject_key": "run_shared", "answers": [{"question_id": "q07", "text": "导入的问卷回答"}]}
        import_doc = build_questionnaire.from_import(
            import_payload, metadata=load_theory_metadata(), bank=build_questionnaire.load_question_bank(),
        )

        merged = document.merge([import_doc, interview_doc])
        self.assertEqual(merged.subject_key, "run_shared")
        self.assertEqual(merged.source_kind, "mixed")
        self.assertEqual([segment.role for segment in merged.segments], ["answer", "user_turn"])


# --- labels.py (AC4) ----------------------------------------------------------


class MaskTests(unittest.TestCase):
    def test_masks_socionics_and_mbti_codes_but_not_file(self) -> None:
        text = "他自评是 ILE，也有人说像 INTJ，还提到了 file 和 self 这两个词。"
        masked = labels.mask(text)
        self.assertNotIn("ILE", masked)
        self.assertNotIn("INTJ", masked)
        self.assertIn("file", masked)
        self.assertIn("self", masked)
        self.assertEqual(masked.count(labels.MASK_TOKEN), 2)

    def test_mbti_codes_are_case_insensitive(self) -> None:
        self.assertEqual(labels.mask("intj"), labels.MASK_TOKEN)
        self.assertEqual(labels.mask("Intj"), labels.MASK_TOKEN)
        self.assertEqual(labels.mask("INTJ"), labels.MASK_TOKEN)

    def test_socionics_codes_are_case_sensitive_uppercase_only(self) -> None:
        # Lowercase Socionics codes double as ordinary English words and
        # must not be masked inside a respondent's own prose.
        self.assertEqual(labels.mask("I see, no lie"), "I see, no lie")
        self.assertEqual(labels.mask("lii"), "lii")
        self.assertIn(labels.MASK_TOKEN, labels.mask("我是SEE"))

    def test_empty_text_untouched(self) -> None:
        self.assertEqual(labels.mask(""), "")


# --- render.py (AC3) -----------------------------------------------------------


def _fixed_fixture() -> document.SubjectDocument:
    answer = document.Segment.create(
        subject_key="r_fixed", order=0, role="answer", text="固定的回答文本",
        anchors={"question_id": "q07"}, meta={
            "elements": ["Fe"], "explicit_demands": [], "natural_observation_opportunities": ["EX", "ST"],
            "element_content": [], "question_text": "你如何表达情绪？",
        },
    )
    turn = document.Segment.create(
        subject_key="r_fixed", order=1, role="user_turn", text="固定的用户发言",
        anchors={"turn_id": "t4", "probe_item_id": "probe_x"},
        meta={"turn_kind": "narrative", "turn_sequence": 4, "elements": ["Ti"], "explicit_demands": ["NR"]},
    )
    fact = document.Segment.create(
        subject_key="r_fixed", order=2, role="accepted_fact", text="情境: x\n行动: y\n结果: z",
        anchors={"confirmation_id": "c1"}, meta={"life_domain": "work"},
    )
    return document.SubjectDocument(
        schema_version=document.SCHEMA_VERSION, subject_key="r_fixed", source_kind="mixed",
        provenance=_provenance(probe_bank_digest="probe-digest"), segments=(answer, turn, fact), labels={},
    )


class RenderFullTests(unittest.TestCase):
    def test_pinned_digest_for_fixed_fixture(self) -> None:
        rendered = render.render_full(_fixed_fixture(), budget_chars=10000)
        self.assertEqual(
            rendered.context_digest,
            "10f90576ed6dba86c0f7ef01132a887a50759735d3feb29a497eed7a6078e352",
        )

    def test_render_is_byte_identical_across_calls(self) -> None:
        first = render.render_full(_fixed_fixture(), budget_chars=10000)
        second = render.render_full(_fixed_fixture(), budget_chars=10000)
        self.assertEqual(first.text, second.text)
        self.assertEqual(first.context_digest, second.context_digest)

    def test_expected_layout_lines_present(self) -> None:
        rendered = render.render_full(_fixed_fixture(), budget_chars=10000, label_policy="keep")
        self.assertIn("[q07 | 元素: Fe | 题面要求: 无 | 可自然观察: EX, ST]", rendered.text)
        self.assertIn("[第4轮 | 用户发言 | 回应探针: Ti (NR)]", rendered.text)
        self.assertIn("[事件 1 | 领域: work]", rendered.text)

    def test_small_budget_drops_interview_segments_first(self) -> None:
        full = render.render_full(_fixed_fixture(), budget_chars=10000)
        header_chars = len(render._header_line(_fixed_fixture()))
        answer_chars = next(entry.chars for entry in full.manifest if entry.role == "answer")
        budget = header_chars + answer_chars + len("\n\n") + 1
        trimmed = render.render_full(_fixed_fixture(), budget_chars=budget)
        included_roles = {entry.role for entry in trimmed.manifest if entry.included}
        dropped_roles = {entry.role for entry in trimmed.manifest if not entry.included}
        self.assertIn("answer", included_roles)
        self.assertTrue(dropped_roles & {"user_turn", "accepted_fact"})

    def test_reference_label_never_rendered_regardless_of_policy(self) -> None:
        segment = document.Segment.create(
            subject_key="r_x", order=0, role="answer", text="纯文本回答，不含类型代码",
            anchors={"question_id": "q01"}, meta={},
        )
        doc = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key="r_x", source_kind="questionnaire",
            provenance=_provenance(), segments=(segment,), labels={"reference_label": "ILE"},
        )
        for policy in ("mask", "keep"):
            rendered = render.render_full(doc, budget_chars=10000, label_policy=policy)
            self.assertNotIn("ILE", rendered.text)

    def test_invalid_label_policy_rejected(self) -> None:
        with self.assertRaises(ValueError):
            render.render_full(_fixed_fixture(), label_policy="bogus", budget_chars=10000)

    def test_invalid_budget_rejected(self) -> None:
        with self.assertRaises(ValueError):
            render.render_full(_fixed_fixture(), budget_chars=0)


class SelectDroppedSegmentsTests(unittest.TestCase):
    def test_everything_fits_drops_nothing(self) -> None:
        entries = [("s1", "answer", 10), ("s2", "user_turn", 10)]
        self.assertEqual(render.select_dropped_segments(entries, header_chars=5, budget_chars=100), frozenset())

    def test_drops_interview_from_the_end_first(self) -> None:
        entries = [("s1", "user_turn", 10), ("s2", "user_turn", 10), ("s3", "answer", 10)]
        # header(5) + 3*(10+2) = 41; budget 30 must drop from the tail of
        # the interview part (s2) before touching the questionnaire part.
        dropped = render.select_dropped_segments(entries, header_chars=5, budget_chars=30)
        self.assertIn("s2", dropped)
        self.assertNotIn("s3", dropped)

    def test_drops_longest_questionnaire_segment_when_still_over_budget(self) -> None:
        entries = [("s1", "answer", 50), ("s2", "answer", 5)]
        dropped = render.select_dropped_segments(entries, header_chars=5, budget_chars=20)
        self.assertIn("s1", dropped)
        self.assertNotIn("s2", dropped)


# --- Real 24Q corpus smoke test (AC5) -----------------------------------------


class RealCorpusSmokeTests(unittest.TestCase):
    @unittest.skipUnless(DEFAULT_NORMALIZED_PATH.exists(), "private corpus file not present")
    def test_all_98_records_build_and_render_without_error(self) -> None:
        partitions = load_partitions()
        records = partitions["development"] + partitions["frozen"] + partitions["excluded"]
        self.assertEqual(len(records), 98)
        metadata = load_theory_metadata()
        bank = build_questionnaire.load_question_bank()
        for record in records:
            doc = build_questionnaire.from_normalized_record(record, metadata=metadata, bank=bank)
            rendered = render.render_full(doc, budget_chars=config.context_budget_chars())
            self.assertIsInstance(rendered.text, str)
            self.assertGreater(len(rendered.text), 0)


# --- scripts/build_context_docs.py CLI (env-var configuration convention) ----


class BuildContextDocsScriptTests(unittest.TestCase):
    """Configuration lives in environment variables, not CLI flags: the
    script has no ``--calibration-dir``/``--budget-chars`` options, so these
    tests point it at a private temporary directory through
    ``SOCIONICS_CALIBRATION_DIR`` and never touch the real ``data/`` tree."""

    def test_no_calibration_dir_or_budget_chars_flags(self) -> None:
        from scripts import build_context_docs as script

        for argv in (["--calibration-dir", "/tmp/x"], ["--budget-chars", "500"]):
            with self.assertRaises(SystemExit), patch("sys.stderr", new_callable=io.StringIO):
                script.main(argv)

    def test_cli_writes_under_env_calibration_dir_and_prints_counts_only(self) -> None:
        from scripts import build_context_docs as script

        record = NormalizedRecord(
            respondent_id="r_cli_test0000000000001", reference_label="ILE", quality_status="core_24q",
            is_retest=False, answers=(NormalizedAnswer(question_id="q07", text="脚本测试用的回答文本"),),
        )
        with TemporaryDirectory() as root, patch.object(
            script, "load_partitions", return_value={"development": (record,), "frozen": (), "excluded": ()},
        ), patch.dict(os.environ, {"SOCIONICS_CALIBRATION_DIR": root}, clear=False):
            with patch("sys.stdout", new_callable=io.StringIO) as fake_stdout:
                exit_code = script.main([])
            output = fake_stdout.getvalue()
            self.assertTrue(script.document_cache_path(root, record.respondent_id).exists())

        self.assertEqual(exit_code, 0)
        self.assertNotIn("脚本测试用的回答文本", output)
        summary = json.loads(output)
        self.assertEqual(summary["built"], 1)
        self.assertEqual(summary["errors"], 0)
        real_data_path = ROOT / "data" / "calibration" / "context" / f"{record.respondent_id}.json"
        self.assertFalse(real_data_path.exists())

    def test_inspect_prints_rendered_text_only_with_inspect_flag(self) -> None:
        from scripts import build_context_docs as script

        record = NormalizedRecord(
            respondent_id="r_cli_inspect000000001", reference_label=None, quality_status="core_24q",
            is_retest=False, answers=(NormalizedAnswer(question_id="q07", text="仅供检查的回答文本"),),
        )
        with TemporaryDirectory() as root, patch.object(
            script, "load_partitions", return_value={"development": (record,), "frozen": (), "excluded": ()},
        ), patch.dict(os.environ, {"SOCIONICS_CALIBRATION_DIR": root}, clear=False):
            with patch("sys.stdout", new_callable=io.StringIO) as fake_stdout:
                exit_code = script.main(["--inspect", record.respondent_id])
            output = fake_stdout.getvalue()
            self.assertFalse(script.document_cache_path(root, record.respondent_id).exists())

        self.assertEqual(exit_code, 0)
        self.assertIn("仅供检查的回答文本", output)


# --- config.context_budget_chars() (this task may not edit test_config.py) ---


class ContextBudgetCharsConfigTests(unittest.TestCase):
    def test_default_and_validation(self) -> None:
        with _env(SOCIONICS_CONTEXT_BUDGET_CHARS=None):
            self.assertEqual(config.context_budget_chars(), config.DEFAULT_CONTEXT_BUDGET_CHARS)
            self.assertEqual(config.DEFAULT_CONTEXT_BUDGET_CHARS, 12000)
        with _env(SOCIONICS_CONTEXT_BUDGET_CHARS="500"):
            self.assertEqual(config.context_budget_chars(), 500)
        with _env(SOCIONICS_CONTEXT_BUDGET_CHARS="0"):
            with self.assertRaises(config.ConfigurationError):
                config.context_budget_chars()
        with _env(SOCIONICS_CONTEXT_BUDGET_CHARS="-5"):
            with self.assertRaises(config.ConfigurationError):
                config.context_budget_chars()
        with _env(SOCIONICS_CONTEXT_BUDGET_CHARS="not-a-number"):
            with self.assertRaises(config.ConfigurationError):
                config.context_budget_chars()


# --- Import-graph guard (review gate) -----------------------------------------


class ImportGraphTests(unittest.TestCase):
    def test_context_package_never_imports_web_or_provider_modules(self) -> None:
        forbidden_prefixes = ("socionics_agent.web", "socionics_agent.openai_adapter", "socionics_agent.openai_tools_adapter")
        context_dir = ROOT / "socionics_agent" / "context"
        offenders: list[str] = []
        for path in sorted(context_dir.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    module = node.module
                    if node.level and node.level > 0:
                        continue  # relative import within the package/repo, never web/provider
                    if any(module == prefix or module.startswith(prefix + ".") for prefix in forbidden_prefixes):
                        offenders.append(f"{path.name}: {module}")
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if any(alias.name == prefix or alias.name.startswith(prefix + ".") for prefix in forbidden_prefixes):
                            offenders.append(f"{path.name}: {alias.name}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
