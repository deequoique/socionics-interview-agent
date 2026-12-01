"""English report stage: document labels, panel and scribe prompts, language propagation (12-01-en-report-stage)."""

from __future__ import annotations

import json
import re
import unittest
from types import SimpleNamespace

from socionics_agent import locale
from socionics_agent.context import doc_labels, document, labels, render
from socionics_agent.interview.observations import locate_verbatim_span
from socionics_agent.report.panel import client as panel_client
from socionics_agent.report.panel import prompts as panel_prompts
from socionics_agent.report.panel import schemas
from socionics_agent.report.panel.fake import FakePanelist
from socionics_agent.report.panel.normalize import normalize_output
from socionics_agent.report.panel.slots import MODE_AUTO_TOOL, MODE_JSON_SCHEMA
from socionics_agent.report.panel.protocol import DISCUSSION_SYSTEM, ROUND0_SYSTEM, Moderator
from socionics_agent.report.scribe import loop as scribe_loop
from socionics_agent.report.scribe import prompts as scribe_prompts
from socionics_agent.report.scribe import schema as scribe_schema
from socionics_agent.report.scribe.fake import FakeScribe, ScriptedCompletions
from socionics_agent.report.reasons import Quote, Reason
from socionics_agent.report.sampling import Verdict
from socionics_agent.report.scribe import build_scribe_input
from tests.test_panel_protocol import RUN_ID, VENDORS

CJK = re.compile(r"[　-〿一-鿿＀-￯]")
QUOTE_EN = "I like to write the plan down before I act"
QUESTION_EN = "How do you usually handle conflict?"


def _no_cjk(testcase: unittest.TestCase, text: str, where: str) -> None:
    match = CJK.search(text)
    testcase.assertIsNone(match, f"{where} contains CJK near {text[max(0, (match.start() if match else 0) - 20):][:40]!r}")


def _walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _walk_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _walk_strings(item)


def _document(question_text=QUESTION_EN, answer=QUOTE_EN) -> document.SubjectDocument:
    def seg(order, text, meta):
        return document.Segment.create(
            subject_key=RUN_ID, order=order, role="user_turn", text=text, anchors={"turn_id": f"t{order}"},
            meta={"turn_kind": "narrative", "turn_sequence": order, **meta},
        )

    return document.SubjectDocument(
        schema_version=document.SCHEMA_VERSION, subject_key=RUN_ID, source_kind="interview",
        provenance=document.Provenance(
            question_bank_version="core_24q.v1", theory_metadata_digest="d", probe_bank_digest=None,
            render_version=document.RENDER_VERSION,
        ),
        segments=(
            seg(0, answer, {"question_text": question_text}),
            seg(1, "Option B", {"question_text": "Pick one", "answer_kind": "choice", "options": ["Option A", "Option B"]}),
            document.Segment.create(
                subject_key=RUN_ID, order=2, role="answer", text="plain answer", anchors={"question_id": "Q1"},
                meta={"question_text": "What do you do?"},
            ),
        ),
        labels={},
    )


class LabelPromptConsistencyTests(unittest.TestCase):
    def test_every_label_in_the_prompts_appears_in_the_rendered_document(self):
        for lang in ("zh", "en"):
            with self.subTest(lang=lang), locale.use(lang):
                rendered = render.render_panel(_document(), budget_chars=10000).text
                for label in doc_labels.panel_prompt_labels():
                    self.assertIn(label, rendered)
                    self.assertIn(label, panel_prompts.round0_system())

    def test_question_prefix_is_rendered_for_questionnaire_answers(self):
        segment = document.Segment.create(
            subject_key=RUN_ID, order=0, role="answer", text="my answer", anchors={"question_id": "Q1"},
            meta={"question_text": "What do you do?", "elements": ["Te"]},
        )
        doc = document.SubjectDocument(
            schema_version=document.SCHEMA_VERSION, subject_key=RUN_ID, source_kind="questionnaire",
            provenance=document.Provenance(
                question_bank_version="v", theory_metadata_digest="d", probe_bank_digest=None,
                render_version=document.RENDER_VERSION,
            ),
            segments=(segment,), labels={},
        )
        for lang in ("zh", "en"):
            with self.subTest(lang=lang), locale.use(lang):
                text = render.render_full(doc, budget_chars=10000).text
                table = doc_labels.doc_labels()
                self.assertIn(f"{table['question_prefix']} What do you do?", text)
                self.assertIn(f"{table['answer_prefix']} my answer", text)

    def test_zh_constants_equal_zh_prompts(self):
        with locale.use("zh"):
            self.assertEqual(ROUND0_SYSTEM, panel_prompts.round0_system())
            self.assertEqual(DISCUSSION_SYSTEM, panel_prompts.discussion_system())

    def test_mask_token_follows_language(self):
        with locale.use("en"):
            self.assertEqual(labels.mask("I am an INTJ"), "I am an [type code]")
        with locale.use("zh"):
            self.assertEqual(labels.mask("I am an INTJ"), f"I am an {labels.MASK_TOKEN}")

    def test_prompt_numbers_follow_language(self):
        with locale.use("en"):
            self.assertIn("500 characters", panel_prompts.round0_system())
        with locale.use("zh"):
            self.assertIn("200 字", panel_prompts.round0_system())


class NoChineseInEnglishTests(unittest.TestCase):
    def test_english_texts_have_no_cjk(self):
        tables = {
            "doc labels": dict(doc_labels.EN),
            "panel scaffold": dict(panel_prompts._EN_SCAFFOLD),
            "panel invalid": panel_client._INVALID_MESSAGES["en"],
            "panel schema messages": schemas._MESSAGES["en"],
            "scribe loop messages": scribe_prompts._MESSAGES["en"],
            "scribe schema messages": scribe_schema._MESSAGES["en"],
        }
        for name, table in tables.items():
            for key, text in table.items():
                _no_cjk(self, text, f"{name}.{key}")
        with locale.use("en"):
            for name, text in {
                "round0": panel_prompts.round0_system(),
                "discussion": panel_prompts.discussion_system(),
                "scribe": scribe_prompts.system_prompt(6, "submit_report_sections"),
                "refs": scribe_prompts.refs_instruction({"A-r0-1"}),
                "auto tool": panel_client._AUTO_TOOL_INSTRUCTIONS["en"],
                "truncated": panel_client._TRUNCATED_REPAIR_PROMPTS["en"],
            }.items():
                _no_cjk(self, text, name)
            _no_cjk(self, json.dumps(schemas.round0_schema()), "round0 schema")
            _no_cjk(self, json.dumps(schemas.discussion_schema()), "discussion schema")
            _no_cjk(self, json.dumps(scribe_schema.submit_schema({"A-r0-1"})), "scribe schema")
            self.assertEqual(schemas.round0_schema()["properties"]["notes_zh"]["description"], "Write this in English.")

    def test_zh_schema_is_unchanged(self):
        with locale.use("zh"):
            self.assertEqual(schemas.round0_schema()["properties"]["notes_zh"], {"type": "string"})

    def test_english_scribe_prompt_does_not_ask_for_chinese(self):
        with locale.use("en"):
            self.assertIn("English", scribe_prompts.system_prompt(6, "x"))


class LanguagePropagationTests(unittest.TestCase):
    def test_server_params_env_carries_language(self):
        try:
            import mcp  # noqa: F401
        except ImportError:
            self.skipTest("mcp not installed")
        for lang in ("en", "zh"):
            with locale.use(lang):
                params = scribe_loop._server_params()
                self.assertEqual(params.env["SOCIONICS_LANGUAGE"], lang)
                self.assertIn("PATH", params.env)

    def test_panel_seat_threads_see_the_language(self):
        seen = []

        class Recording(FakePanelist):
            def call(self, *args, **kwargs):
                seen.append(locale.language())
                return super().call(*args, **kwargs)

        def r0(top1):
            return {
                "top3": [{"type": top1, "probability": 0.6}, {"type": "EII", "probability": 0.2},
                         {"type": "SEE", "probability": 0.1}],
                "reasons": [], "notes_zh": "",
            }

        doc = _document()
        with locale.use("en"):
            text = render.render_panel(doc, budget_chars=10000).text
            fakes = [Recording(v, m, [r0("ILE")]) for v, m in VENDORS]
            Moderator(RUN_ID, fakes, document=doc, document_text=text).run()
        self.assertEqual(seen, ["en"] * 3)
        for fake in fakes:
            system, user = fake.prompts[0]
            _no_cjk(self, system + user, "round0 prompt")

    def test_panelist_client_thread_sees_the_language(self):
        seen = []

        class Completions:
            def create(self, **request):
                seen.append(locale.language())
                message = SimpleNamespace(content=json.dumps({"ok": True}), tool_calls=None)
                return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None)

        slot = SimpleNamespace(
            vendor="gpt", model="m", mode=MODE_JSON_SCHEMA, extra_body=None,
            budget_kwargs=lambda n: {"max_tokens": n}, reasoning_effort=lambda: None, api_key=lambda: None,
        )
        client = panel_client.PanelistClient(slot, completions=Completions())
        with locale.use("en"):
            client.call("s", "u", {"type": "object"}, "n")
        self.assertEqual(seen, ["en"])

    def test_repair_and_auto_tool_texts_follow_language(self):
        slot = SimpleNamespace(
            vendor="claude", model="m", mode=MODE_AUTO_TOOL, extra_body=None,
            budget_kwargs=lambda n: {"max_tokens": n}, reasoning_effort=lambda: None, api_key=lambda: None,
        )
        client = panel_client.PanelistClient(slot, completions=object())
        with locale.use("en"):
            request = client.build_request([{"role": "user", "content": "hi"}], {"type": "object"}, "panel_round0")
        _no_cjk(self, request["messages"][-1]["content"], "auto tool instruction")
        self.assertIn("panel_round0", request["messages"][-1]["content"])


class QuoteTests(unittest.TestCase):
    def test_curly_quotes_and_apostrophes_still_match_verbatim(self):
        text = 'She said "I don\'t mind", and I replied: it\'s fine.'
        located = locate_verbatim_span("“I don’t mind”, and I replied: it’s fine", text)
        self.assertIsNotNone(located)
        self.assertIsNotNone(locate_verbatim_span("I dont mind and I replied its fine", text))

    def test_english_quote_of_normal_length_is_kept(self):
        quote = "word " * 60  # 300 chars
        output = {"reasons": [{"type": "ILE", "claim_zh": "x", "quotes": [quote.strip()]}]}
        with locale.use("en"):
            kept, tags = normalize_output(output)
        self.assertEqual(kept["reasons"][0]["quotes"], [quote.strip()])
        self.assertEqual(tags, [])
        with locale.use("zh"):
            kept, tags = normalize_output(output)
        self.assertEqual(kept["reasons"][0]["quotes"], [])
        self.assertIn("quote_too_long_dropped", tags)

    def test_validator_limits_and_messages_follow_language(self):
        reasons = [{"type": "ILE", "claim_zh": "x", "quotes": ["a" * 300]}]
        with locale.use("en"):
            schemas._validate_reasons(reasons)  # within 500
            with self.assertRaises(ValueError) as ctx:
                schemas._validate_reasons([{"type": "ILE", "claim_zh": "x", "quotes": ["a" * 501]}])
            _no_cjk(self, str(ctx.exception), "validator message")
        with locale.use("zh"), self.assertRaises(ValueError):
            schemas._validate_reasons(reasons)

    def test_summary_limit_follows_language(self):
        output = {"theory_basis": [{"claim_zh": "c", "passage_ids": ["type:ILE"]}], "discussion_summary_zh": "s" * 500}
        with locale.use("en"):
            scribe_schema.validate_sections(output, seen_ids={"type:ILE"}, valid_refs=(), summary_required=False)
        with locale.use("zh"), self.assertRaises(scribe_schema.ScribeOutputInvalid):
            scribe_schema.validate_sections(output, seen_ids={"type:ILE"}, valid_refs=(), summary_required=False)


class EnglishRunTests(unittest.TestCase):
    def test_discussion_prompt_and_scribe_input_have_no_cjk(self):
        def out(top1, other):
            return {
                "top3": [{"type": top1, "probability": 0.6}, {"type": other, "probability": 0.2},
                         {"type": "SEE", "probability": 0.1}],
                "reasons": [{"type": top1, "claim_zh": f"Supports {top1}", "quotes": [QUOTE_EN]}],
                "notes_zh": "",
            }

        doc = _document()
        scripts = {"gpt": [out("ILE", "EII")], "claude": [out("LII", "EII")], "gemini": [out("ILE", "EII")]}
        with locale.use("en"):
            text = render.render_panel(doc, budget_chars=10000).text
            _no_cjk(self, text, "panel document")
            fakes = [FakePanelist(v, m, scripts[v]) for v, m in VENDORS]
            moderator = Moderator(RUN_ID, fakes, document=doc, document_text=text)
            outcome = moderator.run()
            latest = {t.label: t.output for t in outcome.rounds[0] if t.status == "valid"}
            system, user = moderator.discussion_prompt(sorted(latest)[0], latest)
        _no_cjk(self, system + user, "discussion prompt")
        self.assertIn("Quote:", user)

    @unittest.skipUnless(scribe_loop.mcp_available(), "mcp not installed")
    def test_scribe_requests_in_english_have_no_cjk(self):
        reasons = (Reason("Writes the plan first", (Quote("I write the plan down", None),)),)
        scribe_input = build_scribe_input(Verdict(kind="judged", type_code="ILE", share=0.6), reasons)
        with locale.use("en"):
            scribe = FakeScribe()
            result = scribe.run(scribe_input)
            requests = scribe.completions.requests
        system = requests[0]["messages"][0]["content"]
        _no_cjk(self, system, "scribe system prompt")
        self.assertIn("English", system)
        if result.status == "ok":
            for text in _walk_strings(result.output):
                _no_cjk(self, text, "scribe output")


class ScribeSummaryLimitTests(unittest.TestCase):
    def test_limits_by_language(self):
        self.assertEqual(scribe_schema.MAX_SUMMARY_CHARS_BY_LANGUAGE, {"zh": 300, "en": 1200})
        with locale.use("en"):
            self.assertEqual(scribe_schema.max_summary_chars(), 1200)
        with locale.use("zh"):
            self.assertEqual(scribe_schema.max_summary_chars(), 300)

    def test_en_prompt_states_word_and_char_limit(self):
        with locale.use("en"):
            prompt = scribe_prompts.system_prompt(5, "submit")
        self.assertIn("at most 150 words", prompt)
        self.assertIn(f"under {scribe_schema.MAX_SUMMARY_CHARS_BY_LANGUAGE['en']} characters", prompt)
        with locale.use("zh"):
            self.assertNotIn("150", scribe_prompts.system_prompt(5, "submit"))

    def test_summary_schema_field_per_language(self):
        with locale.use("en"):
            field = scribe_schema.submit_schema()["properties"]["discussion_summary_zh"]
        self.assertEqual(field["maxLength"], 1200)
        self.assertIn("150 words", field["description"])
        with locale.use("zh"):
            field = scribe_schema.submit_schema()["properties"]["discussion_summary_zh"]
        self.assertEqual(field, {"type": "string"})


if __name__ == "__main__":
    unittest.main()
