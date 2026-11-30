"""Panel discussion robustness (task 11-30): retries, normalisation, cache versioning."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from socionics_agent.calibration import panel_ablation as ab
from socionics_agent.report.panel.client import PanelistAbstained, PanelistClient
from socionics_agent.report.panel.normalize import normalize_output, normalize_reason_ref
from socionics_agent.report.panel.protocol import Moderator
from socionics_agent.report.panel.schemas import discussion_schema, validate_discussion
from socionics_agent.report.panel.slots import GPT_SLOT
from tests.test_panel_client import SCHEMA, GOOD, FakeCompletions, _content, _tool

IDS = {"B-r0-1", "B-r0-2", "C-r0-1"}


class _HttpError(Exception):
    def __init__(self, status, headers=None):
        super().__init__(f"http {status}")
        self.status_code = status
        self.response = SimpleNamespace(headers=headers or {})


def _client(*responses):
    sleeps = []
    fake = FakeCompletions(*responses)
    return PanelistClient(GPT_SLOT, completions=fake, sleep=sleeps.append), fake, sleeps


class RetryTests(unittest.TestCase):
    def test_429_then_success_records_one_retry(self):
        client, fake, sleeps = _client(_HttpError(429), _content(json.dumps(GOOD)))
        result = client.call("s", "u", SCHEMA, "submit")
        self.assertEqual((result.retries, len(fake.requests), sleeps), (1, 2, [2.0]))

    def test_second_backoff_and_retry_after_header(self):
        client, _, sleeps = _client(
            _HttpError(503), _HttpError(429, {"retry-after": "5"}), _content(json.dumps(GOOD))
        )
        self.assertEqual(client.call("s", "u", SCHEMA, "submit").retries, 2)
        self.assertEqual(sleeps, [2.0, 5.0])

    def test_gives_up_after_two_retries(self):
        client, fake, _ = _client(_HttpError(429), _HttpError(429), _HttpError(429))
        with self.assertRaises(PanelistAbstained) as ctx:
            client.call("s", "u", SCHEMA, "submit")
        self.assertEqual((ctx.exception.error_code, ctx.exception.retries, len(fake.requests)), ("provider_error", 2, 3))

    def test_timeout_retries_but_451_does_not(self):
        class APITimeoutError(Exception):
            pass

        client, _, _ = _client(APITimeoutError("t"), _content(json.dumps(GOOD)))
        self.assertEqual(client.call("s", "u", SCHEMA, "submit").retries, 1)
        client, fake, sleeps = _client(_HttpError(451))
        with self.assertRaises(PanelistAbstained):
            client.call("s", "u", SCHEMA, "submit")
        self.assertEqual((len(fake.requests), sleeps), (1, []))


class TrailingJsonTests(unittest.TestCase):
    def test_junk_after_first_object_is_accepted_and_tagged(self):
        client, _, _ = _client(_tool(json.dumps(GOOD) + "\n</tool_call> trailing"))
        result = client.call("s", "u", SCHEMA, "submit")
        self.assertEqual((result.output, result.normalized), (GOOD, ("json_trailing_text",)))

    def test_junk_that_breaks_the_schema_is_still_rejected(self):
        client, _, _ = _client(_tool('{"top1": 1} junk'), _tool('{"top1": 1} junk'))
        with self.assertRaises(PanelistAbstained) as ctx:
            client.call("s", "u", SCHEMA, "submit")
        self.assertEqual(ctx.exception.error_code, "schema_invalid")

    def test_invalid_json_detail_is_structural_only(self):
        client, _, _ = _client(_content('{"top1": "ILE'), _content('{"top1": "ILE'))
        with self.assertRaises(PanelistAbstained) as ctx:
            client.call("s", "u", SCHEMA, "submit")
        self.assertIn("head={ tail=x open_braces=1", ctx.exception.detail)


def _disc(**overrides):
    output = {
        "decision": "keep",
        "top3": [{"type": "ILE", "probability": 0.5}, {"type": "LII", "probability": 0.3}, {"type": "SEI", "probability": 0.1}],
        "changed_because": {"reason_ref": None, "quote": None},
        "rebuttals": [],
        "reasons": [],
    }
    output.update(overrides)
    return output


class NormalizeTests(unittest.TestCase):
    def test_reason_ref_variants(self):
        for variant in ("[B-r0-1]", " b-r0-1 ", "【B-r0-1】", "（B-r0-1）", "评审B的 B-r0-1 理由"):
            self.assertEqual(normalize_reason_ref(variant, IDS), "B-r0-1", variant)
        for variant in ("B-r", "评审C", "A-r0-1", None):
            self.assertIsNone(normalize_reason_ref(variant, IDS), variant)

    def test_rebuttals_unknown_dropped_then_trimmed_to_three(self):
        rebuttals = [{"reason_ref": r, "comment_zh": "x"} for r in ("[B-r0-1]", "A-r0-1", "B-r0-2", "C-r0-1", "B-r0-1")]
        out, tags = normalize_output(_disc(rebuttals=rebuttals), known_ids=IDS)
        self.assertEqual([r["reason_ref"] for r in out["rebuttals"]], ["B-r0-1", "B-r0-2", "C-r0-1"])
        self.assertEqual(tags, ["reason_ref_normalized", "rebuttal_unknown_ref_dropped", "rebuttals_trimmed"])

    def test_reasons_and_quotes_trimmed_long_quote_dropped_not_cut(self):
        reasons = [{"type": "ILE", "claim_zh": "c", "quotes": ["a", "b", "c", "d"]} for _ in range(8)]
        reasons[0]["quotes"] = ["x" * 201, "ok"]
        out, tags = normalize_output(_disc(reasons=reasons))
        self.assertEqual(len(out["reasons"]), 6)
        self.assertEqual(out["reasons"][0]["quotes"], ["ok"])
        self.assertEqual(out["reasons"][1]["quotes"], ["a", "b", "c"])
        self.assertEqual(tags, ["quote_too_long_dropped", "quotes_trimmed", "reasons_trimmed"])

    def test_change_ref_unknown_becomes_null_and_needs_a_quote(self):
        changed = _disc(decision="change", changed_because={"reason_ref": "评审C…", "quote": None})
        out, tags = normalize_output(changed, known_ids=IDS)
        self.assertIsNone(out["changed_because"]["reason_ref"])
        self.assertEqual(tags, ["change_unknown_ref_nulled"])
        with self.assertRaises(ValueError):  # no evidence left: strict rule still applies
            validate_discussion(out, previous_top1="LII", other_reason_ids=IDS, quote_is_evidence=lambda q: False)

    def test_valid_change_survives_with_dropped_bad_rebuttal(self):
        output = _disc(
            decision="change",
            changed_because={"reason_ref": "[B-r0-2]", "quote": None},
            rebuttals=[{"reason_ref": "Z-r9-9", "comment_zh": "x"}],
        )
        out, _ = normalize_output(output, known_ids=IDS)
        validate_discussion(out, previous_top1="LII", other_reason_ids=IDS, quote_is_evidence=lambda q: False)
        self.assertEqual(out["changed_because"]["reason_ref"], "B-r0-2")
        self.assertEqual(out["rebuttals"], [])

    def test_core_fields_stay_strict(self):
        bad = _disc(top3=[{"type": "ILE", "probability": 0.5}] * 3)
        out, _ = normalize_output(bad, known_ids=IDS)
        with self.assertRaises(ValueError):
            validate_discussion(out, previous_top1="ILE", other_reason_ids=IDS, quote_is_evidence=lambda q: True)

    def test_client_applies_normalizer_before_validation_and_records_tags(self):
        client, fake, _ = _client(_content(json.dumps(_disc(rebuttals=[{"reason_ref": "[B-r0-1]", "comment_zh": "x"}] * 4))))
        result = client.call(
            "s", "u", discussion_schema(), "d",
            normalizer=lambda o: normalize_output(o, known_ids=IDS),
            semantic_validator=lambda o: validate_discussion(
                o, previous_top1="ILE", other_reason_ids=IDS, quote_is_evidence=lambda q: True
            ),
        )
        self.assertEqual(len(result.output["rebuttals"]), 3)
        self.assertEqual(result.normalized, ("reason_ref_normalized", "rebuttals_trimmed"))
        self.assertEqual(len(fake.requests), 1)


class PromptIdTests(unittest.TestCase):
    def test_own_reason_ids_hidden_and_citable_list_explicit(self):
        from tests.test_panel_protocol import RUN_ID, VENDORS, _document, r0, render
        from socionics_agent.report.panel.fake import FakePanelist

        doc = _document()
        text = render.render_panel(doc, budget_chars=10000).text
        mod = Moderator(RUN_ID, [FakePanelist(v, m, []) for v, m in VENDORS], document=doc, document_text=text)
        latest = {}
        for label in mod.panelists:
            reasons = [{"id": f"{label}-r0-1", "type": "ILE", "claim_zh": "c", "quotes": []}]
            latest[label] = {**r0("ILE"), "reasons": reasons}
        label = sorted(latest)[0]
        _, user = mod.discussion_prompt(label, latest)
        self.assertNotIn(f"[{label}-r0-1]", user)
        others = [other for other in sorted(latest) if other != label]
        self.assertIn(", ".join(f"{o}-r0-1" for o in others), user)
        for other in others:
            self.assertIn(f"[{other}-r0-1]", user)


class CacheVersionTests(unittest.TestCase):
    def test_stale_panel_entry_is_ignored_while_vote_entry_is_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for group, extra in ((ab.GROUP_VOTE, {}), (ab.GROUP_PANEL, {})):
                ab._save_cached(root, "run-1", group, "r1", {"schema_version": ab.CACHE_SCHEMA_VERSION, "context_digest": "d", **extra})
            self.assertIsNotNone(ab._load_cached(root, "run-1", ab.GROUP_VOTE, "r1", "d"))
            self.assertIsNone(ab._load_cached(root, "run-1", ab.GROUP_PANEL, "r1", "d"))
            ab._save_cached(root, "run-1", ab.GROUP_PANEL, "r1", {
                "schema_version": ab.CACHE_SCHEMA_VERSION, "context_digest": "d",
                "panel_protocol_version": ab.PANEL_PROTOCOL_VERSION})
            self.assertIsNotNone(ab._load_cached(root, "run-1", ab.GROUP_PANEL, "r1", "d"))

    def test_run_ablation_reruns_only_the_panel_arm_and_aggregates_seat_counts(self):
        from tests.test_panel_ablation import _Counting, _aggregate, _documents, _run
        from socionics_agent.calibration import panel_ablation_fakes as fakes

        records, docs = _documents(3)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _run(docs, root, _Counting())
            for path in root.glob("run-*/g4_panel/*.json"):  # make them look like v1 entries
                data = json.loads(path.read_text())
                data.pop("panel_protocol_version")
                path.write_text(json.dumps(data))
            counting = _Counting()
            counts = _run(docs, root, counting)
            self.assertEqual(counts, {"done": 6, "cached": 6, "failed": 0})
            self.assertEqual(counting.typers, [])
            result = _aggregate(docs, fakes.synthetic_labels(records), root)
            seats = result["abstention"]["panel_by_vendor"]
            self.assertTrue(all({"turns", "retries", "turns_normalized", "normalized_tags"} <= set(v) for v in seats.values()))
            self.assertIn("Abstention and robustness by seat", ab.render_markdown(result))


if __name__ == "__main__":
    unittest.main()
