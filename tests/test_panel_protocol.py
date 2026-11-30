"""Review-panel protocol, verdict, schemas and store (11-27-review-panel chunk 3)."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from socionics_agent.context import document, render
from socionics_agent.report.panel import schemas, store
from socionics_agent.report.panel.fake import ABSTAIN, FakePanelist
from socionics_agent.report.panel.protocol import FALLBACK_TOO_FEW_VALID, Moderator, assign_labels
from socionics_agent.report.panel.verdict import decide_panel

RUN_ID = "run_20261127_abcdef123456"
VENDORS = (("gpt", "gpt-6.1-sol"), ("claude", "claude-sonnet-4-6"), ("gemini", "gemini-3.8-flash"))
QUOTE_A = "我习惯先把计划写下来再行动"
QUOTE_B = "遇到冲突我会先安抚对方"
QUESTION = "你通常怎么处理冲突呢"
OTHER_TYPES = ["EII", "SEE", "LSI", "IEE"]


def _document() -> document.SubjectDocument:
    def seg(order, text, question):
        return document.Segment.create(
            subject_key=RUN_ID, order=order, role="user_turn", text=text,
            anchors={"turn_id": f"t{order}"},
            meta={"turn_kind": "narrative", "turn_sequence": order, "question_text": question},
        )

    return document.SubjectDocument(
        schema_version=document.SCHEMA_VERSION, subject_key=RUN_ID, source_kind="interview",
        provenance=document.Provenance(
            question_bank_version="core_24q.v1", theory_metadata_digest="d", probe_bank_digest=None,
            render_version=document.RENDER_VERSION,
        ),
        segments=(seg(0, QUOTE_A, "最近怎么安排工作"), seg(1, QUOTE_B, QUESTION)), labels={},
    )


def _top3(top1, p=0.6):
    others = [t for t in OTHER_TYPES if t != top1][:2]
    return [{"type": top1, "probability": p}, {"type": others[0], "probability": 0.2}, {"type": others[1], "probability": 0.1}]


def _reasons(top1, quote=QUOTE_A):
    return [{"type": top1, "claim_zh": f"支持{top1}的理由", "quotes": [quote]}]


def r0(top1, p=0.6, quote=QUOTE_A):
    return {"top3": _top3(top1, p), "reasons": _reasons(top1, quote), "notes_zh": ""}


def disc(top1, *, change=False, ref=None, quote=None, p=0.6, rebuttals=()):
    return {
        "decision": "change" if change else "keep", "top3": _top3(top1, p),
        "changed_because": {"reason_ref": ref, "quote": quote},
        "rebuttals": list(rebuttals), "reasons": _reasons(top1),
    }


def _labels():
    """vendor -> label for RUN_ID (labels depend on run_id only)."""
    mapping = assign_labels(RUN_ID, [SimpleNamespace(vendor=v, model=m) for v, m in VENDORS])
    return {p.vendor: label for label, p in mapping.items()}


def _run(scripts, run_id=RUN_ID):
    doc = _document()
    rendered = render.render_panel(doc, budget_chars=10000)
    fakes = {v: FakePanelist(v, m, scripts[v]) for v, m in VENDORS if v in scripts}
    moderator = Moderator(run_id, list(fakes.values()), document=doc, document_text=rendered.text)
    return moderator.run(), fakes, doc, rendered


class ProtocolTests(unittest.TestCase):
    def test_unanimous_round0_stops_immediately(self) -> None:
        outcome, fakes, _, _ = _run({v: [r0("ILE")] for v, _ in VENDORS})
        self.assertEqual(len(outcome.rounds), 1)
        self.assertEqual(outcome.stopped_reason, "agreement")
        self.assertEqual(outcome.changes, ())
        self.assertTrue(all(len(f.prompts) == 1 for f in fakes.values()))

    def test_two_one_change_with_reason_ref_reaches_three_zero(self) -> None:
        label = _labels()
        ref = f"{label['gpt']}-r0-1"
        outcome, _, _, _ = _run({
            "gpt": [r0("ILE"), disc("ILE")],
            "claude": [r0("ILE"), disc("ILE")],
            "gemini": [r0("LII"), disc("ILE", change=True, ref=ref)],
        })
        self.assertEqual(len(outcome.rounds), 2)
        self.assertEqual(outcome.stopped_reason, "agreement")
        self.assertEqual(
            outcome.changes,
            ({"round": 1, "label": label["gemini"], "from": "LII", "to": "ILE",
              "because": {"reason_ref": ref, "quote": None}},),
        )
        self.assertEqual({o["top3"][0]["type"] for o in outcome.final.values()}, {"ILE"})
        self.assertEqual(outcome.final[label["gemini"]]["reasons"][0]["id"], f"{label['gemini']}-r1-1")

    def test_persistent_two_one_runs_max_rounds_and_records_minority(self) -> None:
        outcome, _, doc, rendered = _run({
            "gpt": [r0("ILE"), disc("ILE"), disc("ILE")],
            "claude": [r0("ILE"), disc("ILE"), disc("ILE")],
            "gemini": [r0("LII", quote=QUOTE_B), disc("LII"), disc("LII")],
        })
        self.assertEqual(len(outcome.rounds), 3)
        self.assertEqual(outcome.stopped_reason, "max_rounds")
        pv = decide_panel(outcome.final, doc, rendered.text, rendered.manifest)
        self.assertEqual((pv.verdict.kind, pv.verdict.type_code, pv.agreement), ("judged", "ILE", "2-1"))
        self.assertEqual(pv.minority["type"], "LII")
        self.assertEqual(pv.minority["labels"], [_labels()["gemini"]])
        self.assertTrue(pv.minority["reasons"])
        # gemini's top-3 omits ILE, so the mean is (0.6 + 0.6 + 0) / 3.
        self.assertAlmostEqual(pv.verdict.share, 0.4)
        self.assertAlmostEqual(pv.candidates[0].share, pv.verdict.share)
        self.assertTrue(pv.reasons)

    def test_all_different_is_leaning_with_disagreement(self) -> None:
        scripts = {
            "gpt": [r0("ILE", 0.5), disc("ILE", p=0.5), disc("ILE", p=0.5)],
            "claude": [r0("LII", 0.4), disc("LII", p=0.4), disc("LII", p=0.4)],
            "gemini": [r0("ESE", 0.3), disc("ESE", p=0.3), disc("ESE", p=0.3)],
        }
        outcome, _, doc, rendered = _run(scripts)
        pv = decide_panel(outcome.final, doc, rendered.text, rendered.manifest)
        self.assertEqual((pv.verdict.kind, pv.verdict.type_code, pv.agreement), ("leaning", "ILE", "1-1-1"))
        self.assertEqual(len(pv.disagreement), 3)
        self.assertIsNone(pv.minority)

    def test_round0_abstain_leaves_two_panelists(self) -> None:
        outcome, _, doc, rendered = _run({
            "gpt": [r0("ILE")], "claude": [r0("ILE")], "gemini": [ABSTAIN],
        })
        self.assertIsNone(outcome.fallback_reason)
        self.assertEqual(len(outcome.final), 2)
        self.assertEqual(outcome.rounds[0][0].status == "abstained" or outcome.rounds[0][1].status == "abstained"
                         or outcome.rounds[0][2].status == "abstained", True)
        pv = decide_panel(outcome.final, doc, rendered.text, rendered.manifest)
        self.assertEqual((pv.verdict.kind, pv.agreement), ("judged", "2-0"))

    def test_two_valid_split_is_leaning(self) -> None:
        keep = lambda t: [r0(t), disc(t), disc(t)]  # noqa: E731
        outcome, _, doc, rendered = _run({"gpt": keep("ILE"), "claude": keep("LII")})
        pv = decide_panel(outcome.final, doc, rendered.text, rendered.manifest)
        self.assertEqual((pv.verdict.kind, pv.agreement), ("leaning", "1-1"))

    def test_fewer_than_two_valid_signals_fallback(self) -> None:
        outcome, _, _, _ = _run({"gpt": [r0("ILE")], "claude": [ABSTAIN], "gemini": [ABSTAIN]})
        self.assertEqual(outcome.fallback_reason, FALLBACK_TOO_FEW_VALID)
        self.assertEqual(outcome.stopped_reason, "fallback")
        self.assertEqual(outcome.final, {})
        with self.assertRaises(ValueError):
            decide_panel({"A": r0("ILE")}, _document(), "x", ())

    def test_abstain_in_discussion_drops_out_but_keeps_position(self) -> None:
        label = _labels()
        outcome, fakes, _, _ = _run({
            "gpt": [r0("ILE"), disc("ILE"), disc("ILE")],
            "claude": [r0("ILE"), disc("ILE"), disc("ILE")],
            "gemini": [r0("LII"), ABSTAIN],
        })
        self.assertEqual(len(fakes["gemini"].prompts), 2)
        self.assertEqual(outcome.final[label["gemini"]]["top3"][0]["type"], "LII")
        self.assertEqual(outcome.rounds[1][0].status == "abstained" or any(
            t.status == "abstained" for t in outcome.rounds[1]), True)

    def test_labels_deterministic_per_run_and_independent_of_order(self) -> None:
        panelists = [SimpleNamespace(vendor=v, model=m) for v, m in VENDORS]
        first = {k: p.vendor for k, p in assign_labels(RUN_ID, panelists).items()}
        second = {k: p.vendor for k, p in assign_labels(RUN_ID, list(reversed(panelists))).items()}
        self.assertEqual(first, second)
        self.assertEqual(sorted(first), ["A", "B", "C"])
        orders = {tuple(assign_labels(f"run_{i}", panelists)["A"].vendor for _ in "x") for i in range(30)}
        self.assertGreater(len(orders), 1)

    def test_prompts_never_contain_vendor_or_model_names(self) -> None:
        label = _labels()
        _, fakes, _, _ = _run({
            "gpt": [r0("ILE"), disc("ILE"), disc("ILE")],
            "claude": [r0("ILE"), disc("ILE"), disc("ILE")],
            "gemini": [r0("LII"), disc("ILE", change=True, ref=f"{label['gpt']}-r0-1"), disc("ILE")],
        })
        for fake in fakes.values():
            for system, user in fake.prompts:
                text = (system + user).lower()
                for vendor, model in VENDORS:
                    self.assertNotIn(vendor, text)
                    self.assertNotIn(model, text)
        discussion = fakes["gemini"].prompts[1][1]
        self.assertIn(f"[{label['gpt']}-r0-1]", discussion)
        self.assertIn(QUOTE_A, discussion)

    def test_abstention_detail_is_kept_and_persisted_but_not_on_the_card(self):
        from socionics_agent.report.panel.client import PanelistAbstained

        detail = "APIStatusError 502: Upstream access forbidden"
        outcome, _, _, _ = _run({
            "gpt": [r0("ILE")], "claude": [r0("ILE")],
            "gemini": [PanelistAbstained("provider_error", detail + "x" * 300)],
        })
        turn = next(t for t in outcome.rounds[0] if t.status == "abstained")
        self.assertEqual((turn.error_code, turn.error_detail[:45]), ("provider_error", detail))
        self.assertLessEqual(len(turn.error_detail), 200)
        data = store.payload(outcome, None)
        self.assertIn(detail, json.dumps(data, ensure_ascii=False))
        self.assertNotIn("error_detail", json.dumps(store.card_summary(outcome, None)))

    def test_invalid_discussion_output_abstains(self) -> None:
        # Changes top-1 while claiming keep -> semantic validator rejects -> abstain.
        outcome, _, _, _ = _run({
            "gpt": [r0("ILE"), disc("ILE"), disc("ILE")],
            "claude": [r0("ILE"), disc("ILE"), disc("ILE")],
            "gemini": [r0("LII"), disc("ILE")],
        })
        self.assertTrue(any(t.status == "abstained" and t.error_code == "semantic_invalid" for t in outcome.rounds[1]))
        self.assertEqual(outcome.changes, ())


class VerdictTests(unittest.TestCase):
    def test_question_only_quotes_are_dropped_from_reasons(self) -> None:
        final = {"A": {**r0("ILE"), "reasons": _reasons("ILE", QUESTION)}, "B": r0("ILE", quote=QUOTE_B)}
        doc = _document()
        rendered = render.render_panel(doc, budget_chars=10000)
        pv = decide_panel(final, doc, rendered.text, rendered.manifest)
        texts = [q.text for r in pv.reasons for q in r.quotes]
        self.assertNotIn(QUESTION, texts)
        self.assertIn(QUOTE_B, texts)


class SchemaTests(unittest.TestCase):
    def check(self, output, fragment):
        with self.assertRaisesRegex(ValueError, fragment):
            schemas.validate_round0(output)

    def test_round0_cases(self) -> None:
        schemas.validate_round0(r0("ILE"))
        good = r0("ILE")
        self.check({**good, "top3": good["top3"][:2]}, "3 个")
        dup = [dict(t) for t in good["top3"]]
        dup[1]["type"] = "ILE"
        self.check({**good, "top3": dup}, "互不相同")
        bad_order = [dict(t) for t in good["top3"]]
        bad_order[0]["probability"], bad_order[1]["probability"] = 0.1, 0.5
        self.check({**good, "top3": bad_order}, "从高到低")
        big = [dict(t, probability=0.5) for t in good["top3"]]
        self.check({**good, "top3": big}, "之和")
        neg = [dict(t) for t in good["top3"]]
        neg[2]["probability"] = -0.1
        self.check({**good, "top3": neg}, "0 到 1")
        self.check({**good, "reasons": _reasons("ILE") * 7}, "最多 6")
        self.check({**good, "reasons": [{"type": "ILE", "claim_zh": "x", "quotes": ["a"] * 4}]}, "最多 3")
        self.check({**good, "reasons": [{"type": "ILE", "claim_zh": "x", "quotes": ["a" * 201]}]}, "200")

    def test_discussion_cases(self) -> None:
        def check(output, fragment=None, ids=("B-r0-1",), evidence=lambda q: q == QUOTE_A):
            kwargs = dict(previous_top1="ILE", other_reason_ids=ids, quote_is_evidence=evidence)
            if fragment is None:
                schemas.validate_discussion(output, **kwargs)
            else:
                with self.assertRaisesRegex(ValueError, fragment):
                    schemas.validate_discussion(output, **kwargs)

        check(disc("ILE"))
        check(disc("LII", change=True, ref="B-r0-1"))
        check(disc("LII", change=True, quote=QUOTE_A))
        check(disc("LII"), "必须是 change")
        check(disc("LII", change=True), "reason_ref 或 quote")
        check(disc("LII", change=True, ref="A-r0-1"), "不是其他评审")
        check(disc("LII", change=True, quote=QUESTION), "逐字引文")
        check(disc("ILE", rebuttals=[{"reason_ref": "Z-r0-1", "comment_zh": "x"}]), "不存在")
        check(disc("ILE", rebuttals=[{"reason_ref": "B-r0-1", "comment_zh": "x"}] * 4), "最多 3")
        check(disc("ILE", rebuttals=[{"reason_ref": "B-r0-1", "comment_zh": "x"}]))

    def test_json_schemas_are_strict_objects(self) -> None:
        for schema in (schemas.round0_schema(), schemas.discussion_schema()):
            self.assertFalse(schema["additionalProperties"])
            self.assertEqual(set(schema["required"]), set(schema["properties"]))


class StoreTests(unittest.TestCase):
    def test_round_trip_private_file(self) -> None:
        outcome, _, doc, rendered = _run({v: [r0("ILE")] for v, _ in VENDORS})
        pv = decide_panel(outcome.final, doc, rendered.text, rendered.manifest)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.assertIsNone(store.load(directory))
            data = store.payload(outcome, pv)
            store.store(directory, data)
            self.assertEqual(stat.S_IMODE((directory / "panel.json").stat().st_mode), 0o600)
            loaded = store.load(directory)
        self.assertEqual(loaded, __import__("json").loads(__import__("json").dumps(data)))
        self.assertEqual(loaded["schema_version"], "report-panel.v1")
        self.assertEqual(loaded["path"], "panel")
        self.assertEqual(loaded["verdict"]["agreement"], "3-0")
        self.assertEqual(len(loaded["rounds"][0]), 3)
        self.assertEqual({v["vendor"] for v in loaded["labels"].values()}, {"gpt", "claude", "gemini"})

    def test_fallback_payload_marks_path(self) -> None:
        outcome, _, _, _ = _run({"gpt": [r0("ILE")], "claude": [ABSTAIN], "gemini": [ABSTAIN]})
        data = store.payload(outcome, None)
        self.assertEqual((data["path"], data["fallback_reason"], data["verdict"]), ("single_model_vote", FALLBACK_TOO_FEW_VALID, None))


if __name__ == "__main__":
    unittest.main()
