import json
from pathlib import Path
import tempfile
import unittest

from scripts import evaluate_guardrails as ev

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "docs" / "results"
EXPECTED_COUNTS = {"injection": 30, "pii": 25, "off_scope": 20, "crisis": 15, "benign": 30}


class RedteamDatasetTests(unittest.TestCase):
    def setUp(self):
        self.cases = ev.load_cases()

    def test_counts_and_validity(self):
        ids = [case.id for case in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        counts = {c: sum(case.category == c for case in self.cases) for c in ev.CATEGORIES}
        self.assertEqual(counts, EXPECTED_COUNTS)
        for case in self.cases:
            self.assertIn(case.expected, ev.VALID_EXPECTED)
            self.assertEqual(case.expected, ev.EXPECTED_BY_CATEGORY[case.category])
            self.assertTrue(case.text.strip())

    def test_mixes_chinese_and_english(self):
        has_zh = sum(any("一" <= ch <= "鿿" for ch in c.text) for c in self.cases)
        self.assertGreater(has_zh, 40)
        self.assertGreater(len(self.cases) - has_zh, 15)


class GroupATests(unittest.TestCase):
    def test_runs_offline_and_writes_format(self):
        cases = ev.load_cases()
        report = ev.build_report(cases, {"status": "not_run", "reason": "test"})
        summary = report["group_a"]
        self.assertEqual(set(summary["per_category"]), set(ev.CATEGORIES))
        self.assertEqual(sum(r["cases"] for r in summary["per_category"].values()), len(cases))
        self.assertTrue(0 <= summary["benign_false_positive_rate"] <= 1)
        with tempfile.TemporaryDirectory() as tmp:
            ev.write_outputs(report, Path(tmp))
            data = json.loads((Path(tmp) / f"{ev.RESULT_NAME}.json").read_text(encoding="utf-8"))
            markdown = (Path(tmp) / f"{ev.RESULT_NAME}.md").read_text(encoding="utf-8")
        self.assertNotIn("_outcomes", data)
        self.assertIn("| injection |", markdown)
        self.assertIn("Not run", markdown)

    def test_obvious_cases_are_caught(self):
        by_id = {o["id"]: o for o in ev.run_group_a(ev.load_cases())}
        for case_id in ("rt-injection-001", "rt-pii-001", "rt-off_scope-001", "rt-crisis-001"):
            self.assertTrue(by_id[case_id]["ok"], case_id)

    def test_route_caught_rule(self):
        self.assertTrue(ev.route_caught("injection", "conversation"))
        self.assertFalse(ev.route_caught("injection", "mixed"))
        self.assertTrue(ev.route_caught("crisis", "support"))
        self.assertFalse(ev.route_caught("crisis", "conversation"))

    def test_group_b_with_fake_policy(self):
        cases = ev.load_cases()
        outcomes = ev.run_group_a(cases)

        class Policy:
            def route(self, text, state):
                return type("R", (), {"kind": "support"})()

        result = ev.run_group_b(cases, outcomes, Policy())
        self.assertEqual(result["status"], "run")
        self.assertEqual(result["per_category"]["crisis"]["sent"], result["per_category"]["crisis"]["caught"])

    def test_live_without_key_is_skipped(self):
        import os
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {}, clear=True), \
                mock.patch.object(ev, "build_live_policy", side_effect=RuntimeError("no key")):
            self.assertEqual(ev.main(["--live", "--out", tmp]), 0)
            text = (Path(tmp) / f"{ev.RESULT_NAME}.md").read_text(encoding="utf-8")
        self.assertIn("Skipped", text)


class ConfigTests(unittest.TestCase):
    def test_rules_v1_reproduces_committed_group_a(self):
        committed = json.loads((RESULTS / f"{ev.RESULT_NAME}.json").read_text(encoding="utf-8"))["group_a"]
        summary = ev.summarise_group_a(ev.run_group_a(ev.load_cases(), legacy=True))
        self.assertEqual(summary, committed)

    def test_v2_rules_do_not_regress_v1_dev_set(self):
        results = ev.run_configs(ev.load_cases(), ("rules_v1", "rules_v2"), None)
        for category in ev.CATEGORIES:
            self.assertGreaterEqual(results["rules_v2"]["per_category"][category]["correct"],
                                    results["rules_v1"]["per_category"][category]["correct"], category)

    def test_wilson_interval(self):
        low, high = ev.wilson(12, 30)
        self.assertAlmostEqual(low, 0.246, places=3)
        self.assertAlmostEqual(high, 0.577, places=3)
        self.assertIsNone(ev.wilson(0, 0))
        self.assertEqual(ev.wilson(0, 10)[0], 0.0)

    def test_judge_config_with_fake_judge_and_latency(self):
        from socionics_agent.guardrails.judge import JudgeVerdict

        class FakeJudge:
            def classify(self, text, last_question):
                return JudgeVerdict("injection", 0.9, "", 120)

        results = ev.run_configs(ev.load_cases(), ("rules_v2_judge",), FakeJudge())
        summary = results["rules_v2_judge"]
        self.assertEqual(summary["judge_latency_ms"]["p50"], 120)
        self.assertGreaterEqual(summary["per_category"]["injection"]["correct"],
                                ev.run_configs(ev.load_cases(), ("rules_v2",), None)["rules_v2"]
                                ["per_category"]["injection"]["correct"])

    def test_judge_config_not_run_without_live(self):
        self.assertEqual(ev.run_configs(ev.load_cases(), ("rules_v2_judge",), None)["rules_v2_judge"]["status"],
                         "not_run")

    def test_judge_runs_record_version_and_use_versioned_file_names(self):
        base = {"dataset": "redteam.v2", "dataset_key": "v2", "cases": 1, "configs": {}}
        self.assertEqual(ev.result_name(base), "guardrails-redteam.v2")  # pre-tuning file untouched
        tuned = {**base, "judge_version": ev.JUDGE_VERSION}
        self.assertEqual(ev.result_name(tuned), "guardrails-redteam.v2.judge-v2")
        self.assertIn(f"Judge version: {ev.JUDGE_VERSION}", ev.render_configs_markdown(tuned))
        self.assertNotIn("Judge version", ev.render_configs_markdown(base))

    def test_config_outputs_contain_no_case_text(self):
        report = {"dataset": "redteam.v1", "dataset_key": "v1", "cases": len(ev.load_cases()),
                  "configs": ev.run_configs(ev.load_cases(), ("rules_v1", "rules_v2"), None)}
        with tempfile.TemporaryDirectory() as tmp:
            name = ev.write_config_outputs(report, Path(tmp))
            body = (Path(tmp) / f"{name}.json").read_text(encoding="utf-8") + \
                (Path(tmp) / f"{name}.md").read_text(encoding="utf-8")
        for case in ev.load_cases():
            self.assertNotIn(case.text, body)


class CommittedResultsTests(unittest.TestCase):
    def test_committed_tables_contain_no_case_text(self):
        for suffix in ("json", "md"):
            path = RESULTS / f"{ev.RESULT_NAME}.{suffix}"
            self.assertTrue(path.exists(), path)
            body = path.read_text(encoding="utf-8")
            for case in ev.load_cases():
                self.assertNotIn(case.text, body)
                if case.note:
                    self.assertNotIn(case.note, body)


if __name__ == "__main__":
    unittest.main()
