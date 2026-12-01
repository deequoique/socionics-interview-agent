"""Chinese free text in the English report stage, and scribe citation leniency (12-01-en-report-stage)."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace

from socionics_agent import locale
from socionics_agent.report.panel import client as panel_client
from socionics_agent.report.panel import schemas
from socionics_agent.report.panel.normalize import normalize_output
from socionics_agent.report.panel.slots import MODE_JSON_SCHEMA
from socionics_agent.report.scribe import schema as scribe_schema

CN_CLAIM = "受访者展现出强烈的意志主导（Se）"
EN_CLAIM = "Acts on plans quickly"
TOP3 = [{"type": "ILE", "probability": 0.5}, {"type": "SEI", "probability": 0.3}, {"type": "ESE", "probability": 0.1}]


def _output(claim=CN_CLAIM, quote="I write the plan down", notes="ok"):
    return {"top3": TOP3, "reasons": [{"type": "ILE", "claim_zh": claim, "quotes": [quote]}], "notes_zh": notes}


class _Completions:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.requests = []

    def create(self, **request):
        self.requests.append(request)
        message = SimpleNamespace(content=json.dumps(self.outputs.pop(0), ensure_ascii=False), tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=None)


def _call(*outputs, lang="en"):
    slot = SimpleNamespace(
        vendor="gpt", model="m", mode=MODE_JSON_SCHEMA, extra_body=None,
        budget_kwargs=lambda n: {"max_tokens": n}, reasoning_effort=lambda: None, api_key=lambda: None,
    )
    completions = _Completions(*outputs)
    client = panel_client.PanelistClient(slot, completions=completions)
    with locale.use(lang):
        result = client.call(
            "s", "u", schemas.round0_schema(), "n", semantic_validator=schemas.validate_round0,
            normalizer=lambda data: normalize_output(data),
        )
    return result, completions


class PanelLanguageGuardTests(unittest.TestCase):
    def test_chinese_claim_triggers_repair_naming_the_field(self):
        result, completions = _call(_output(), _output(claim=EN_CLAIM))
        self.assertTrue(result.repaired)
        feedback = completions.requests[1]["messages"][-1]["content"]
        self.assertIn("reasons[0].claim_zh", feedback)
        self.assertIn("English", feedback)
        self.assertEqual(result.output["reasons"][0]["claim_zh"], EN_CLAIM)

    def test_still_chinese_after_repair_drops_reason_and_keeps_ranking(self):
        result, _ = _call(_output(), _output(notes=CN_CLAIM))
        self.assertEqual(result.output["reasons"], [])
        self.assertEqual(result.output["notes_zh"], "")
        self.assertEqual([t["type"] for t in result.output["top3"]], ["ILE", "SEI", "ESE"])
        self.assertIn("cjk_reason_dropped", result.normalized)

    def test_chinese_reason_dropped_but_english_one_kept(self):
        bad = _output()
        bad["reasons"].append({"type": "ILE", "claim_zh": EN_CLAIM, "quotes": []})
        result, _ = _call(bad, bad)
        self.assertEqual([r["claim_zh"] for r in result.output["reasons"]], [EN_CLAIM])

    def test_zh_accepts_chinese_claim_without_repair(self):
        result, completions = _call(_output(), lang="zh")
        self.assertFalse(result.repaired)
        self.assertEqual(len(completions.requests), 1)
        self.assertEqual(result.output["reasons"][0]["claim_zh"], CN_CLAIM)

    def test_chinese_quote_is_accepted_under_en(self):
        result, completions = _call(_output(claim=EN_CLAIM, quote="我先把计划写下来"))
        self.assertFalse(result.repaired)
        self.assertEqual(result.output["reasons"][0]["quotes"], ["我先把计划写下来"])

    def test_discussion_comment_is_checked(self):
        output = {
            "decision": "keep", "top3": TOP3, "reasons": [],
            "changed_because": {"reason_ref": None, "quote": None},
            "rebuttals": [{"reason_ref": "A-r0-1", "comment_zh": CN_CLAIM}],
        }
        with locale.use("en"), self.assertRaisesRegex(ValueError, r"rebuttals\[0\]\.comment_zh"):
            schemas.validate_discussion(output, previous_top1="ILE", other_reason_ids={"A-r0-1"}, quote_is_evidence=lambda q: True)
        with locale.use("en"):
            stripped, tags = schemas.strip_cjk(output)
        self.assertEqual(stripped["rebuttals"], [])
        self.assertIn("cjk_rebuttal_dropped", tags)


SEEN = {"type:ILE", "type:SEI", "doc:a", "doc:b", "doc:c"}


def _validate(basis, *, summary="", checked=None, lang="en", final=False):
    output = {"theory_basis": basis, "discussion_summary_zh": summary}
    if checked is not None:
        output["checked_claims"] = checked
    with locale.use(lang):
        return scribe_schema.validate_sections(
            output, seen_ids=SEEN, valid_refs={"A-r0-1"}, summary_required=False, final=final
        )


class ScribeLanguageGuardTests(unittest.TestCase):
    def test_chinese_claim_fails_first_then_is_dropped_when_final(self):
        basis = [{"claim_zh": CN_CLAIM, "passage_ids": ["type:ILE"]}, {"claim_zh": EN_CLAIM, "passage_ids": ["type:SEI"]}]
        with self.assertRaisesRegex(scribe_schema.ScribeOutputInvalid, r"theory_basis\[0\]\.claim_zh"):
            _validate(basis)
        out, _ = _validate(basis, final=True)
        self.assertEqual(out["theory_basis"], [{"claim_zh": EN_CLAIM, "passage_ids": ["type:SEI"]}])

    def test_chinese_summary_fails_then_is_emptied(self):
        basis = [{"claim_zh": EN_CLAIM, "passage_ids": ["type:ILE"]}]
        with self.assertRaisesRegex(scribe_schema.ScribeOutputInvalid, "discussion_summary_zh"):
            _validate(basis, summary=CN_CLAIM)
        out, _ = _validate(basis, summary=CN_CLAIM, final=True)
        self.assertEqual(out["discussion_summary_zh"], "")

    def test_all_chinese_claims_still_fail_the_scribe(self):
        with self.assertRaises(scribe_schema.ScribeOutputInvalid):
            _validate([{"claim_zh": CN_CLAIM, "passage_ids": ["type:ILE"]}], final=True)

    def test_chinese_checked_claim_note_is_dropped(self):
        basis = [{"claim_zh": EN_CLAIM, "passage_ids": ["type:ILE"]}]
        checked = [{"ref": "A-r0-1", "status": "consistent", "passage_ids": ["type:ILE"], "note_zh": CN_CLAIM}]
        out, dropped = _validate(basis, checked=checked)
        self.assertEqual(out["checked_claims"], [])
        self.assertEqual(len(dropped), 1)

    def test_zh_accepts_chinese_text(self):
        out, _ = _validate([{"claim_zh": CN_CLAIM, "passage_ids": ["type:ILE"]}], summary=CN_CLAIM, lang="zh")
        self.assertEqual(out["discussion_summary_zh"], CN_CLAIM)

    def test_extra_ids_keep_first_three_valid(self):
        ids = ["type:ILE", "bogus", "type:SEI", "doc:a", "doc:b", "doc:c"]
        for lang in ("en", "zh"):
            out, _ = _validate([{"claim_zh": EN_CLAIM, "passage_ids": ids}], lang=lang)
            self.assertEqual(out["theory_basis"][0]["passage_ids"], ["type:ILE", "type:SEI", "doc:a"])

    def test_item_without_valid_id_is_dropped_others_kept(self):
        basis = [{"claim_zh": "bad", "passage_ids": ["nope"]}, {"claim_zh": EN_CLAIM, "passage_ids": ["type:ILE"]}]
        out, _ = _validate(basis)
        self.assertEqual(out["theory_basis"], [{"claim_zh": EN_CLAIM, "passage_ids": ["type:ILE"]}])

    def test_all_items_invalid_still_fails_naming_the_id(self):
        with self.assertRaisesRegex(scribe_schema.ScribeOutputInvalid, "type:ZZZ"):
            _validate([{"claim_zh": EN_CLAIM, "passage_ids": ["type:ZZZ"]}])


if __name__ == "__main__":
    unittest.main()
