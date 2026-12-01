"""Pure-unit regression tests for report generation (``09-26-report-
generation``): document-typer validation, sampling, reasons, the report
builder, and the type-display loader. No HTTP, no database, no provider --
see ``tests.test_web_reports`` for the end-to-end HTTP path.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.context.document import (
    RENDER_VERSION,
    SCHEMA_VERSION,
    Provenance,
    Segment,
    SubjectDocument,
)
from socionics_agent.context.render import render_full
from socionics_agent.errors import SchemaError, ValidationError
from socionics_agent.report import builder, document_typer, reasons, sampling, texts_zh, type_display

from tests.test_reasoning_effort_config import _RecordingClient

_MISSING = object()


@contextmanager
def _env(**changes):
    """Temporarily set (or, with ``None``, unset) environment variables."""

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


def _segment(subject_key: str, order: int, turn_id: str, text: str) -> Segment:
    return Segment.create(
        subject_key=subject_key,
        order=order,
        role="user_turn",
        text=text,
        anchors={"turn_id": turn_id},
        meta={"turn_kind": "narrative", "turn_sequence": order + 1},
    )


def _document(subject_key: str, texts: list[str]) -> SubjectDocument:
    segments = tuple(
        _segment(subject_key, index, f"t{index}", text) for index, text in enumerate(texts)
    )
    provenance = Provenance(
        question_bank_version=None,
        theory_metadata_digest=None,
        probe_bank_digest=None,
        render_version=RENDER_VERSION,
    )
    return SubjectDocument(
        schema_version=SCHEMA_VERSION,
        subject_key=subject_key,
        source_kind="interview",
        provenance=provenance,
        segments=segments,
        labels={},
    )


def _sample(
    index: int,
    *,
    valid: bool = True,
    top3: tuple[tuple[str, float], ...] = (),
    raw_reasons: tuple[document_typer.RawReason, ...] = (),
) -> document_typer.Sample:
    return document_typer.Sample(index=index, valid=valid, top3=top3, reasons=raw_reasons, elapsed_ms=1.0)


class DocumentTyperValidationTests(unittest.TestCase):
    """Fail-closed parsing (mirrors ``bayes_calibrate._validate_direct_typing``)."""

    def _valid_payload(self) -> dict:
        return {
            "top3": [
                {"type": "LII", "score": 0.8},
                {"type": "ILE", "score": 0.5},
                {"type": "SLI", "score": 0.2},
            ],
            "reasons": [
                {"type": "LII", "claim_zh": "偏好独立分析", "quotes": ["我自己想清楚了才做决定"]},
            ],
            "notes_zh": "内部备注",
        }

    def test_valid_payload_parses(self):
        result = document_typer.parse_document_typing(self._valid_payload())
        self.assertEqual(result.top3[0], ("LII", 0.8))
        self.assertEqual(len(result.reasons), 1)
        self.assertEqual(result.reasons[0].type_code, "LII")

    def test_string_payload_is_parsed_as_json(self):
        result = document_typer.parse_document_typing(json.dumps(self._valid_payload()))
        self.assertEqual(result.notes_zh, "内部备注")

    def test_duplicate_top3_types_rejected(self):
        payload = self._valid_payload()
        payload["top3"][1]["type"] = "LII"
        with self.assertRaises(ValidationError):
            document_typer.parse_document_typing(payload)

    def test_non_increasing_scores_enforced(self):
        payload = self._valid_payload()
        payload["top3"][1]["score"] = 0.95
        with self.assertRaises(ValidationError):
            document_typer.parse_document_typing(payload)

    def test_unknown_type_code_rejected(self):
        payload = self._valid_payload()
        payload["top3"][0]["type"] = "XYZ"
        with self.assertRaises(ValidationError):
            document_typer.parse_document_typing(payload)

    def test_too_many_reasons_rejected(self):
        payload = self._valid_payload()
        payload["reasons"] = [
            {"type": "LII", "claim_zh": f"理由{i}", "quotes": ["示例"]} for i in range(7)
        ]
        with self.assertRaises(SchemaError):
            document_typer.parse_document_typing(payload)

    def test_too_many_quotes_per_reason_rejected(self):
        payload = self._valid_payload()
        payload["reasons"][0]["quotes"] = ["一", "二", "三", "四"]
        with self.assertRaises(SchemaError):
            document_typer.parse_document_typing(payload)

    def test_quote_too_long_rejected(self):
        payload = self._valid_payload()
        payload["reasons"][0]["quotes"] = ["x" * 201]
        with self.assertRaises(SchemaError):
            document_typer.parse_document_typing(payload)

    def test_unknown_top_level_field_rejected(self):
        payload = self._valid_payload()
        payload["extra"] = "not allowed"
        with self.assertRaises(SchemaError):
            document_typer.parse_document_typing(payload)

    def test_build_request_shape(self):
        request = document_typer.build_request("document text here")
        self.assertEqual(
            set(request), {"contract", "output_schema", "document_text"},
        )
        self.assertEqual(request["contract"], document_typer.DOCUMENT_TYPER_CONTRACT_VERSION)
        self.assertEqual(request["document_text"], "document text here")


class SamplingDecideTests(unittest.TestCase):
    """AC2: vote shares and verdict wording."""

    def test_four_of_five_is_judged_with_share_point_eight(self):
        samples = [
            _sample(0, top3=(("LII", 0.9), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(1, top3=(("LII", 0.8), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(2, top3=(("LII", 0.7), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(3, top3=(("LII", 0.6), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(4, top3=(("ILE", 0.9), ("LII", 0.2), ("SLI", 0.1))),
        ]
        verdict, candidates = sampling.decide(samples, min_share=0.6)
        self.assertEqual(verdict.kind, "judged")
        self.assertEqual(verdict.type_code, "LII")
        self.assertAlmostEqual(verdict.share, 0.8)
        lii_candidate = next(c for c in candidates if c.type_code == "LII")
        self.assertAlmostEqual(lii_candidate.share, 0.8)

    def test_two_of_five_unique_max_is_leaning(self):
        samples = [
            _sample(0, top3=(("LII", 0.9), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(1, top3=(("LII", 0.8), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(2, top3=(("ILE", 0.9), ("LII", 0.2), ("SLI", 0.1))),
            _sample(3, top3=(("SLI", 0.9), ("LII", 0.2), ("ILE", 0.1))),
            _sample(4, top3=(("EIE", 0.9), ("LII", 0.2), ("ILE", 0.1))),
        ]
        verdict, _candidates = sampling.decide(samples, min_share=0.6)
        self.assertEqual(verdict.kind, "leaning")
        self.assertEqual(verdict.type_code, "LII")
        self.assertAlmostEqual(verdict.share, 0.4)

    def test_two_two_one_tie_is_undecided(self):
        samples = [
            _sample(0, top3=(("LII", 0.9), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(1, top3=(("LII", 0.8), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(2, top3=(("ILE", 0.9), ("LII", 0.2), ("SLI", 0.1))),
            _sample(3, top3=(("ILE", 0.8), ("LII", 0.2), ("SLI", 0.1))),
            _sample(4, top3=(("SLI", 0.9), ("LII", 0.2), ("ILE", 0.1))),
        ]
        verdict, candidates = sampling.decide(samples, min_share=0.6)
        self.assertEqual(verdict.kind, "undecided")
        self.assertIsNone(verdict.type_code)
        self.assertIsNone(verdict.share)
        self.assertTrue(candidates)  # candidates are still reported even though undecided

    def test_invalid_samples_excluded_from_denominator(self):
        samples = [
            _sample(0, top3=(("LII", 0.9), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(1, top3=(("LII", 0.8), ("ILE", 0.2), ("SLI", 0.1))),
            _sample(2, valid=False),
            _sample(3, valid=False),
            _sample(4, valid=False),
        ]
        verdict, _candidates = sampling.decide(samples, min_share=0.6)
        self.assertEqual(verdict.kind, "judged")
        self.assertEqual(verdict.type_code, "LII")
        self.assertAlmostEqual(verdict.share, 1.0)

    def test_no_valid_samples_is_undecided(self):
        samples = [_sample(0, valid=False), _sample(1, valid=False)]
        verdict, candidates = sampling.decide(samples, min_share=0.6)
        self.assertEqual(verdict.kind, "undecided")
        self.assertEqual(candidates, ())

    def test_single_valid_sample_is_judged_with_share_one(self):
        # N=1: a lone valid sample is its own unanimous vote -- ``judged``,
        # never ``leaning``/``undecided``, regardless of ``min_share``.
        samples = [_sample(0, top3=(("LII", 0.9), ("ILE", 0.2), ("SLI", 0.1)))]
        verdict, candidates = sampling.decide(samples, min_share=0.6)
        self.assertEqual(verdict.kind, "judged")
        self.assertEqual(verdict.type_code, "LII")
        self.assertAlmostEqual(verdict.share, 1.0)
        self.assertEqual({c.type_code for c in candidates}, {"LII", "ILE", "SLI"})


class ReasonsSelectTests(unittest.TestCase):
    """AC1: verbatim-only survival, segment references, dedupe, and the cap."""

    def setUp(self):
        self.document = _document(
            "run_reason_test",
            [
                "今天我一个人把项目方案定了下来，没有再多问别人的意见。",
                "同事建议我再等等，我还是坚持了自己的想法，后来重新看了一遍数据。",
            ],
        )
        self.rendered = render_full(self.document, label_policy="mask", budget_chars=10_000)

    def test_verbatim_quotes_survive_non_verbatim_dropped_and_reasons_without_quotes_vanish(self):
        verbatim_quote_a = "没有再多问别人的意见"  # substring of segment 0
        verbatim_quote_b = "重新看了一遍数据"  # substring of segment 1
        fabricated_quote = "这句话根本不在文档任何位置"

        samples = [
            _sample(
                0,
                top3=(("LII", 0.9), ("ILE", 0.05), ("SLI", 0.05)),
                raw_reasons=(
                    document_typer.RawReason(
                        type_code="LII", claim_zh="独立决策", quotes=(verbatim_quote_a,),
                    ),
                ),
            ),
            _sample(
                1,
                top3=(("LII", 0.8), ("ILE", 0.1), ("SLI", 0.1)),
                raw_reasons=(
                    document_typer.RawReason(
                        type_code="LII", claim_zh="独立决策", quotes=(verbatim_quote_a,),
                    ),
                ),
            ),
            _sample(
                2,
                top3=(("LII", 0.7), ("ILE", 0.2), ("SLI", 0.1)),
                raw_reasons=(
                    document_typer.RawReason(
                        type_code="LII", claim_zh="会反思并调整看法", quotes=(verbatim_quote_b, fabricated_quote),
                    ),
                ),
            ),
            _sample(
                3,
                # Votes for a different type first: excluded from the pool
                # entirely even though this reason names the verdict type.
                top3=(("ILE", 0.6), ("LII", 0.3), ("SLI", 0.1)),
                raw_reasons=(
                    document_typer.RawReason(type_code="LII", claim_zh="不应出现", quotes=(verbatim_quote_b,)),
                ),
            ),
            _sample(4, valid=False),
        ]
        verdict = sampling.Verdict(kind="judged", type_code="LII", share=0.75)

        result = reasons.select(samples, verdict, self.rendered.text, self.rendered.manifest)

        self.assertEqual(len(result), 2)
        claims = [reason.claim_zh for reason in result]
        self.assertEqual(claims, ["独立决策", "会反思并调整看法"])  # higher frequency (2 samples) first

        merged = result[0]
        self.assertEqual(len(merged.quotes), 1)  # the two samples' identical quote is deduped, not doubled
        self.assertEqual(merged.quotes[0].text, verbatim_quote_a)

        second = result[1]
        self.assertEqual([quote.text for quote in second.quotes], [verbatim_quote_b])  # fabricated quote dropped

    def test_quote_maps_to_the_segment_it_actually_came_from(self):
        quote = "我还是坚持了自己的想法"  # substring of segment 1 only
        segment_1_id = self.document.segments[1].segment_id
        samples = [
            _sample(
                0,
                top3=(("LII", 0.9), ("ILE", 0.05), ("SLI", 0.05)),
                raw_reasons=(document_typer.RawReason(type_code="LII", claim_zh="坚持己见", quotes=(quote,)),),
            ),
        ]
        verdict = sampling.Verdict(kind="judged", type_code="LII", share=1.0)

        result = reasons.select(samples, verdict, self.rendered.text, self.rendered.manifest)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].quotes[0].segment_ref, segment_1_id)

    def test_quote_maps_correctly_even_when_an_earlier_segment_is_dropped_by_budget(self):
        # Budget trimming can drop a segment anywhere in the document, not
        # just from the end (PRD R4, ``render.select_dropped_segments``: for
        # questionnaire-role segments it drops the *longest* ones first,
        # regardless of position) -- ``_segment_spans`` must re-derive
        # offsets from only the *included* manifest entries, or a dropped
        # earlier segment would silently shift every later one's span.
        def _import_segment(order: int, text: str) -> Segment:
            return Segment.create(
                subject_key="run_budget_drop_test", order=order, role="import_free_text",
                text=text, anchors={"chunk": order}, meta={},
            )

        texts = [
            "占位" * 80,  # segment 0: by far the longest -> dropped first
            "中等长度的第二段内容用于占位测试。",  # segment 1: kept
            "这句独特引用藏在第三段落里面。",  # segment 2: kept, holds our quote
        ]
        segments = tuple(_import_segment(i, t) for i, t in enumerate(texts))
        provenance = Provenance(
            question_bank_version=None, theory_metadata_digest=None, probe_bank_digest=None,
            render_version=RENDER_VERSION,
        )
        document = SubjectDocument(
            schema_version=SCHEMA_VERSION, subject_key="run_budget_drop_test", source_kind="questionnaire",
            provenance=provenance, segments=segments, labels={},
        )
        # Tight enough to force segment 0 (169 chars) out but not segment 1
        # or 2 (26 + 24 chars); asserted explicitly below rather than only
        # implied by the quote's surviving segment_ref.
        rendered = render_full(document, label_policy="mask", budget_chars=110)
        manifest_by_id = {entry.segment_id: entry for entry in rendered.manifest}
        self.assertFalse(manifest_by_id[segments[0].segment_id].included)
        self.assertTrue(manifest_by_id[segments[1].segment_id].included)
        self.assertTrue(manifest_by_id[segments[2].segment_id].included)

        quote = "这句独特引用藏在第三段落里面"
        samples = [
            _sample(
                0,
                top3=(("LII", 0.9), ("ILE", 0.05), ("SLI", 0.05)),
                raw_reasons=(document_typer.RawReason(type_code="LII", claim_zh="第三段引用", quotes=(quote,)),),
            ),
        ]
        verdict = sampling.Verdict(kind="judged", type_code="LII", share=1.0)

        result = reasons.select(samples, verdict, rendered.text, rendered.manifest)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].quotes[0].segment_ref, segments[2].segment_id)

    def test_reason_with_only_non_verbatim_quotes_vanishes_entirely(self):
        samples = [
            _sample(
                0,
                top3=(("LII", 0.9), ("ILE", 0.05), ("SLI", 0.05)),
                raw_reasons=(
                    document_typer.RawReason(type_code="LII", claim_zh="虚构理由", quotes=("完全编造的引用",)),
                ),
            ),
        ]
        verdict = sampling.Verdict(kind="judged", type_code="LII", share=1.0)
        result = reasons.select(samples, verdict, self.rendered.text, self.rendered.manifest)
        self.assertEqual(result, ())

    def test_undecided_tie_pools_reasons_from_both_tied_types_and_excludes_others(self):
        quote_lii = "没有再多问别人的意见"
        quote_ile = "重新看了一遍数据"
        quote_other = "同事建议我再等等"
        samples = [
            # LII and ILE are tied at 2 top1 votes each; SLI is a clear
            # (non-tied) minority at 1 -- a genuine 2-way tie for first.
            _sample(
                0,
                top3=(("LII", 0.6), ("ILE", 0.3), ("SLI", 0.1)),
                raw_reasons=(document_typer.RawReason(type_code="LII", claim_zh="LII 的理由", quotes=(quote_lii,)),),
            ),
            _sample(1, top3=(("LII", 0.55), ("ILE", 0.3), ("SLI", 0.1))),
            _sample(
                2,
                top3=(("ILE", 0.6), ("LII", 0.3), ("SLI", 0.1)),
                raw_reasons=(document_typer.RawReason(type_code="ILE", claim_zh="ILE 的理由", quotes=(quote_ile,)),),
            ),
            _sample(3, top3=(("ILE", 0.55), ("LII", 0.3), ("SLI", 0.1))),
            _sample(
                4,
                # Third-ranked overall (never tied for first): its reasons
                # must not appear even though this sample is itself valid.
                top3=(("SLI", 0.6), ("LII", 0.3), ("ILE", 0.1)),
                raw_reasons=(document_typer.RawReason(type_code="SLI", claim_zh="SLI 的理由", quotes=(quote_other,)),),
            ),
        ]
        verdict = sampling.Verdict(kind="undecided", type_code=None, share=None)
        result = reasons.select(samples, verdict, self.rendered.text, self.rendered.manifest)
        claims = {reason.claim_zh for reason in result}
        self.assertEqual(claims, {"LII 的理由", "ILE 的理由"})

    def test_keeps_at_most_five_most_frequent_reasons(self):
        # 7 distinct, non-overlapping quotes with strictly decreasing
        # frequency (7, 6, 5, 4, 3, 2, 1 supporting samples); only the top 5
        # by frequency should survive.
        document_text = "".join(f"独特句子{i}标记" for i in range(7))
        samples: list[document_typer.Sample] = []
        index = 0
        for i in range(7):
            for _ in range(7 - i):
                samples.append(
                    _sample(
                        index,
                        top3=(("LII", 0.9), ("ILE", 0.05), ("SLI", 0.05)),
                        raw_reasons=(
                            document_typer.RawReason(
                                type_code="LII", claim_zh=f"claim{i}", quotes=(f"独特句子{i}标记",),
                            ),
                        ),
                    )
                )
                index += 1
        verdict = sampling.Verdict(kind="judged", type_code="LII", share=1.0)
        result = reasons.select(samples, verdict, document_text, ())
        self.assertEqual(len(result), 5)
        self.assertEqual([reason.claim_zh for reason in result], [f"claim{i}" for i in range(5)])


class BuilderTests(unittest.TestCase):
    def test_zero_reasons_downgrades_judged_to_undecided_with_caveat(self):
        verdict = sampling.Verdict(kind="judged", type_code="LII", share=0.8)
        candidates = (sampling.Candidate(type_code="LII", share=0.8, mean_score=0.85),)
        report = builder.build(
            run_id="run_downgrade",
            verdict=verdict,
            candidates=candidates,
            reasons=(),
            samples=(),
            document_digest="deadbeef",
            context_digest="beadfeed",
            model="fake-model",
            contract="fake-contract",
            runtime_final_report=None,
        )
        self.assertEqual(report.verdict.kind, "undecided")
        self.assertIsNone(report.verdict.type_code)
        self.assertEqual(report.caveats_zh[0], texts_zh.CAVEAT_NO_REASONS)
        self.assertIsNone(report.to_dict()["verdict"]["display"])

    def test_round_trips_through_to_dict_and_from_dict(self):
        verdict = sampling.Verdict(kind="judged", type_code="LII", share=0.8)
        candidates = (sampling.Candidate(type_code="LII", share=0.8, mean_score=0.85),)
        reason = reasons.Reason(
            claim_zh="示例理由", quotes=(reasons.Quote(text="原文片段", segment_ref="seg_abc"),),
        )
        sample = _sample(0, top3=(("LII", 0.8), ("ILE", 0.1), ("SLI", 0.1)))
        report = builder.build(
            run_id="run_roundtrip",
            verdict=verdict,
            candidates=candidates,
            reasons=(reason,),
            samples=(sample,),
            document_digest="dig1",
            context_digest="dig2",
            model="m1",
            contract="c1",
            runtime_final_report={"outcome": "concluded"},
        )
        payload = report.to_dict()
        restored = builder.ReportCard.from_dict(payload)
        self.assertEqual(restored.to_dict(), payload)
        self.assertEqual(payload["verdict"]["display"]["name_zh"], type_display.get_display("LII").name_zh)


_VALID_DOCUMENT_TYPING_RESPONSE = {
    "top3": [{"type": "LII", "score": 0.8}, {"type": "ILE", "score": 0.5}, {"type": "SLI", "score": 0.2}],
    "reasons": [{"type": "LII", "claim_zh": "示例理由", "quotes": ["示例引用"]}],
    "notes_zh": "note",
}


class ProviderDocumentTyperTests(unittest.TestCase):
    """Mirrors ``tests.test_provider_judge``'s request-shape assertions."""

    def test_request_uses_strict_json_schema_and_stage_reasoning_effort(self):
        client = _RecordingClient(_VALID_DOCUMENT_TYPING_RESPONSE)
        typer = document_typer.ProviderDocumentTyper(client, model="fixture-typer")
        with _env(SOCIONICS_REPORT_REASONING_EFFORT="high"):
            typer.infer(document_typer.build_request("some document text"))
        kwargs = client.responses.calls[-1]

        text_format = kwargs["text"]["format"]
        self.assertEqual(text_format["type"], "json_schema")
        self.assertTrue(text_format["strict"])
        self.assertEqual(text_format["schema"], document_typer.DOCUMENT_TYPER_JSON_SCHEMA)
        self.assertEqual(kwargs["reasoning"], {"effort": "high"})
        self.assertEqual(kwargs["model"], "fixture-typer")


class TypeDisplayLoaderTests(unittest.TestCase):
    def test_default_registry_has_all_sixteen_codes(self):
        registry = type_display.load_type_display()
        self.assertEqual(len(registry), 16)
        for code, entry in registry.items():
            self.assertEqual(entry.code, code)
            self.assertTrue(entry.name_zh.strip())
            self.assertTrue(entry.one_line_zh.strip())

    def test_get_display_returns_the_matching_entry(self):
        entry = type_display.get_display("LII")
        self.assertEqual(entry.code, "LII")

    def test_missing_code_fails_the_loader(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "type-display.json"
            payload = json.loads(type_display.DEFAULT_TYPE_DISPLAY_PATH.read_text(encoding="utf-8"))
            payload["types"] = [item for item in payload["types"] if item["code"] != "LII"]
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(ValidationError):
                type_display.load_type_display(path)

    def test_empty_name_fails_the_loader(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "type-display.json"
            payload = json.loads(type_display.DEFAULT_TYPE_DISPLAY_PATH.read_text(encoding="utf-8"))
            payload["types"][0]["name_zh"] = ""
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaises(SchemaError):
                type_display.load_type_display(path)


if __name__ == "__main__":
    unittest.main()


class ImportOrderTests(unittest.TestCase):
    """``socionics_agent.report.runner`` must be importable on its own: ``web/app.py``
    imports it, so its own web imports are lazy (a module-level ``from ..web import db``
    made a report-first import fail with a circular ImportError)."""

    def test_report_runner_imports_cleanly_before_the_web_package(self) -> None:
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "-c", "import socionics_agent.report.runner"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class IdenticalClaimMergeTests(unittest.TestCase):
    def test_two_clusters_with_the_same_claim_become_one_reason_with_both_quotes(self) -> None:
        from socionics_agent.report.reasons import Quote, Reason, _merge_identical_claims

        first = Reason(claim_zh="同一条理由", quotes=(Quote(text="第一句", segment_ref="seg_a"),))
        second = Reason(claim_zh="同一条理由", quotes=(Quote(text="第二句", segment_ref="seg_b"),))
        other = Reason(claim_zh="另一条理由", quotes=(Quote(text="第三句", segment_ref="seg_c"),))
        merged = _merge_identical_claims([(first, 2), (second, 3), (other, 1)])
        self.assertEqual([reason.claim_zh for reason, _ in merged], ["同一条理由", "另一条理由"])
        self.assertEqual([quote.text for quote in merged[0][0].quotes], ["第一句", "第二句"])
        self.assertEqual(merged[0][1], 3)



class QuoteContainmentDedupeTests(unittest.TestCase):
    def _merged(self, *texts: str) -> list[str]:
        from socionics_agent.report.reasons import Quote, Reason, _merge_identical_claims

        parts = [
            (Reason(claim_zh="同一条理由", quotes=(Quote(text=text, segment_ref=f"seg_{i}"),)), 1)
            for i, text in enumerate(texts)
        ]
        return [quote.text for quote in _merge_identical_claims(parts)[0][0].quotes]

    def test_shorter_first_is_replaced_by_longer_in_its_position(self) -> None:
        self.assertEqual(self._merged("甲乙丙丁戊", "无关的话", "乙丙丁"), ["甲乙丙丁戊", "无关的话"])
        self.assertEqual(self._merged("乙丙丁", "无关的话", "甲乙丙丁戊"), ["甲乙丙丁戊", "无关的话"])

    def test_longer_first_drops_contained_fragment(self) -> None:
        self.assertEqual(self._merged("甲乙丙丁戊", "乙丙丁"), ["甲乙丙丁戊"])

    def test_exact_duplicates_collapse(self) -> None:
        self.assertEqual(self._merged("甲乙丙", "甲乙丙"), ["甲乙丙"])

    def test_partial_overlap_keeps_both(self) -> None:
        self.assertEqual(self._merged("甲乙丙丁", "丁戊己庚"), ["甲乙丙丁", "丁戊己庚"])

    def test_punctuation_and_whitespace_only_differences_collapse(self) -> None:
        self.assertEqual(self._merged("我很生气。", "我很生气 "), ["我很生气。"])
        self.assertEqual(self._merged("他说我没听。", "我跟他讲道理，他说我没听。"), ["我跟他讲道理，他说我没听。"])

    def test_cap_applies_after_dedupe(self) -> None:
        result = self._merged("一一一一", "二二二二", "一一", "三三三三", "二二", "四四四四")
        self.assertEqual(result, ["一一一一", "二二二二", "三三三三"])

    def test_cluster_level_dedupe_keeps_longer_segment_ref(self) -> None:
        from socionics_agent.report.reasons import Quote, _dedupe_quotes

        result = _dedupe_quotes([Quote("乙丙", "seg_a")], [Quote("甲乙丙丁", "seg_b")])
        self.assertEqual(result, [Quote("甲乙丙丁", "seg_b")])


class DocumentTyperLanguageTests(unittest.TestCase):
    def _payload_with_quote(self, quote: str) -> dict:
        return {
            "top3": [{"type": "LII", "score": 0.8}, {"type": "ILE", "score": 0.5}, {"type": "SLI", "score": 0.2}],
            "reasons": [{"type": "LII", "claim_zh": "claim", "quotes": [quote]}],
            "notes_zh": "note",
        }

    def test_quote_limit_follows_language(self):
        from socionics_agent import locale

        long_quote = "x" * 300
        with locale.use("en"):
            document_typer.parse_document_typing(self._payload_with_quote(long_quote))
        with locale.use("zh"):
            with self.assertRaises(SchemaError):
                document_typer.parse_document_typing(self._payload_with_quote(long_quote))

    def test_instruction_is_english_only_under_en(self):
        import re

        from socionics_agent import locale

        with locale.use("en"):
            text = document_typer.typer_instruction()
        self.assertIsNone(re.search(r"[一-鿿]", text))
        self.assertIn("English", text)
        self.assertNotIn("Chinese", text)
        with locale.use("zh"):
            self.assertEqual(document_typer.typer_instruction(), document_typer._TYPER_INSTRUCTION)
