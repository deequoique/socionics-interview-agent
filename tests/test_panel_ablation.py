import json
import tempfile
import unittest
from pathlib import Path

from socionics_agent.calibration import panel_ablation as ab
from socionics_agent.calibration import panel_ablation_fakes as fakes
from socionics_agent.context.build_questionnaire import load_question_bank
from socionics_agent.theory_metadata import load_theory_metadata

REPO = Path(__file__).resolve().parents[1]
RUNS = ["run-1", "run-2"]
SENTINEL = "SENTINEL_REFERENCE_LABEL"


def _documents(count=3):
    records = fakes.synthetic_records(count)
    docs = ab.build_documents(records, metadata=load_theory_metadata(), bank=load_question_bank(), budget_chars=12000)
    return records, docs


class _Counting:
    """Wraps the fake factories, counting provider calls and keeping every prompt."""

    def __init__(self):
        self.typers, self.panelists = [], []

    def typer(self, run, rid):
        typer = fakes.FakeTyper(run, rid)
        self.typers.append(typer)
        return typer

    def panel(self, run, rid):
        panel = fakes.fake_panelists(run, rid)
        self.panelists.extend(panel)
        return panel

    def calls(self):
        return sum(len(t.requests) for t in self.typers) + sum(len(p.prompts) for p in self.panelists)


def _run(docs, root, factory, **kwargs):
    return ab.run_ablation(docs, cache_root=root, run_names=RUNS, typer_factory=factory.typer,
                           panelists_factory=factory.panel, **kwargs)


def _aggregate(docs, labels, root):
    return ab.aggregate(docs, labels, cache_root=root, run_names=RUNS, min_share=0.6,
                        subset="synthetic", generated_on="2026-01-01")


class AblationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def test_full_aggregate_with_dynamics_and_wrong_to_right_change(self):
        records, docs = _documents(6)
        labels = fakes.synthetic_labels(records)
        counts = _run(docs, self.root, _Counting())
        self.assertEqual(counts, {"done": 24, "cached": 0, "failed": 0})
        result = _aggregate(docs, labels, self.root)
        for name in ("g1", "g2", "g3", "g4"):
            self.assertIn("verdict_agreement", result["groups"][name]["stability"])
            self.assertEqual(result["groups"][name]["reference_agreement"]["n_predictions"], 12)
        dyn = result["discussion_dynamics"]
        self.assertGreater(dyn["changes"], 0)
        self.assertEqual(dyn["changes"], dyn["wrong_to_right"] + dyn["right_to_wrong"] + dyn["wrong_to_wrong"])
        self.assertGreaterEqual(dyn["wrong_to_right"], 1)
        self.assertLess(dyn["round0_unanimous"], dyn["final_unanimous"])
        self.assertEqual(result["cost"]["g2"]["calls_per_document"], 5.0)
        self.assertIn("gemini", result["abstention"]["panel_by_vendor_and_round"])
        self.assertEqual(result["baseline"]["n"], 6)
        self.assertIn("24q_direct", " ".join(result["decision_notes"]))
        self.assertIn("| G4 |", ab.render_markdown(result))

    def test_resume_makes_no_duplicate_calls(self):
        _, docs = _documents()
        first = _Counting()
        _run(docs, self.root, first)
        self.assertGreater(first.calls(), 0)
        second = _Counting()
        counts = _run(docs, self.root, second)
        self.assertEqual(second.calls(), 0)
        self.assertEqual(counts, {"done": 0, "cached": 12, "failed": 0})

    def test_interrupted_run_only_repeats_missing_work(self):
        _, docs = _documents()
        _run(docs, self.root, _Counting())
        victim = ab.cache_path(self.root, "run-2", ab.GROUP_PANEL, "synthetic_01")
        victim.unlink()
        again = _Counting()
        counts = _run(docs, self.root, again)
        self.assertEqual(counts, {"done": 1, "cached": 11, "failed": 0})
        self.assertEqual(len(again.typers), 0)

    def test_failures_are_logged_and_retried(self):
        _, docs = _documents(1)

        class Broken(_Counting):
            def typer(self, run, rid):
                raise RuntimeError("boom")

        counts = _run(docs, self.root, Broken())
        self.assertEqual(counts["failed"], 2)
        lines = (self.root / "run-1" / "failures.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["exception_class"], "RuntimeError")
        retry = _run(docs, self.root, _Counting())
        self.assertEqual(retry["failed"], 0)
        self.assertEqual(retry["cached"], 2)

    def test_abstention_detail_lands_in_cache_and_failure_log(self):
        from socionics_agent.report.panel.client import PanelistAbstained
        from socionics_agent.report.panel.fake import FakePanelist

        _, docs = _documents(1)
        detail = "APIStatusError 502: Upstream access forbidden"

        class Outage(_Counting):
            def panel(self, run, rid):
                return [FakePanelist(v, "m", [PanelistAbstained("provider_error", detail)])
                        for v in ("gpt", "claude", "gemini")]

        _run(docs, self.root, Outage())
        failures = [json.loads(line) for line in (self.root / "run-1" / "failures.jsonl").read_text().splitlines()]
        self.assertIn(detail, failures[0]["detail"])

        class OneDown(_Counting):
            def panel(self, run, rid):
                good = fakes.fake_panelists(run, rid)
                down = FakePanelist("gemini", "m", [PanelistAbstained("provider_error", detail)])
                return [good[0], good[1], down]

        _run(docs, self.root, OneDown())
        cached = next((self.root / "run-1" / ab.GROUP_PANEL).glob("*.json")).read_text()
        self.assertIn(detail, cached)

    def test_no_request_contains_a_reference_label(self):
        records, docs = _documents()
        labels = {r.respondent_id: SENTINEL for r in records}
        factory = _Counting()
        _run(docs, self.root, factory)
        for document, _ in docs.values():
            self.assertEqual(document.labels, {})
        prompts = [json.dumps(r, ensure_ascii=False) for t in factory.typers for r in t.requests]
        prompts += [system + user for p in factory.panelists for system, user in p.prompts]
        self.assertTrue(prompts)
        self.assertFalse(any(SENTINEL in prompt for prompt in prompts))
        # The scorer is the only consumer of labels.
        self.assertEqual(_aggregate(docs, labels, self.root)["baseline"]["exact"], 1.0)

    def test_aggregate_contains_no_ids_or_text(self):
        records, docs = _documents()
        _run(docs, self.root, _Counting())
        result = _aggregate(docs, fakes.synthetic_labels(records), self.root)
        blob = json.dumps(result, ensure_ascii=False) + ab.render_markdown(result)
        for record in records:
            self.assertNotIn(record.respondent_id, blob)
            for answer in record.answers:
                self.assertNotIn(answer.text, blob)
        self.assertNotIn("respondent_id", blob)

    def test_all_undecided_never_counts_as_stable(self):
        by_run = {"a": {"x": dict(ab.UNDECIDED)}, "b": {"x": dict(ab.UNDECIDED)}}
        self.assertEqual(ab._stability(by_run, ["a", "b"])["verdict_agreement"], 0.0)


class CommittedAggregatesPrivacyTests(unittest.TestCase):
    def test_committed_results_hold_no_ids_or_answers(self):
        files = [REPO / f"docs/results/panel-ablation.{v}.{ext}" for v in ("v1", "v2") for ext in ("json", "md")]
        existing = [f for f in files if f.exists()]
        if not existing:
            self.skipTest("no committed aggregates yet")
        blob = "\n".join(f.read_text(encoding="utf-8") for f in existing)
        self.assertNotIn("respondent_id", blob)
        visible = REPO / "data/normalized/agent-visible.core_24q.all.jsonl"
        if visible.exists():
            for line in visible.read_text(encoding="utf-8").splitlines():
                row = json.loads(line)
                self.assertNotIn(row["respondent_id"], blob)


class CliTests(unittest.TestCase):
    def test_fake_cli_writes_both_outputs(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("evaluate_panel_ablation", REPO / "scripts/evaluate_panel_ablation.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as out:
            module._log = lambda message: None
            self.assertEqual(module.main(["--fake", "--out", out]), 0)
            data = json.loads((Path(out) / "panel-ablation.v2.json").read_text())
            self.assertEqual(data["setup"]["documents"], 6)
            self.assertTrue((Path(out) / "panel-ablation.v2.md").exists())


if __name__ == "__main__":
    unittest.main()
