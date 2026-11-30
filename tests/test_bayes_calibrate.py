"""``scripts/bayes_calibrate.py``: calibration-export aggregation (PRD R6, AC4)
and the 24Q-corpus calibration mode (PRD R10/R11, ``09-20-bayes-24q-calibration``, AC8).

Covers the ``--source interview`` per-file summary, observed-count
aggregation from labelled files only, and the proposed-table shape (prior
pseudo-counts + observed counts); and the ``--source 24q`` theory-prior
baseline, leave-one-out fit, judge side-by-side (fake judge), report shape,
and freeze/exclusion honouring, all against synthetic cached observations
-- never the real corpus or a network call.
"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.calibration.corpus import NormalizedAnswer, NormalizedRecord
from socionics_agent.facts import RawElementObservation
from socionics_agent.interview.judge import DeterministicJudge
from socionics_agent.interview.observations import ElementObservation

from scripts.bayes_calibrate import (
    _DEFAULT_CONFUSION_PATH,
    DeterministicDirectTyper,
    _validate_direct_typing,
    build_24q_report,
    build_direct_typing_request,
    build_report,
    direct_cache_path,
    direct_typing_side_by_side,
    fit_confusion_model,
    leave_one_out_cv,
    load_direct_cached,
    main,
    observed_counts_24q,
    render_24q_markdown,
    theory_prior_metrics,
)
from scripts.extract_24q_observations import save_cache
from socionics_agent.errors import SchemaError, ValidationError
from socionics_agent.interview.bayes import BayesParams, ConfusionModel


def _write(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


_LABELLED_PAYLOAD = {
    "run_id": "run-a",
    "conversation_id": "conv-a",
    "reference_type": "ILI",
    "observations": [
        {
            "observation_id": "o1",
            "element": "Ti",
            "attitude": "acted_with",
            "dimension_marker": "temporal_framing",
            "confidence": 0.8,
            "source_kind": "event_fact",
        },
        {
            "observation_id": "o2",
            "element": "Se",
            "attitude": "avoided",
            "dimension_marker": "precedent_only",
            "confidence": 0.7,
            "source_kind": "event_fact",
        },
    ],
    "substitution_hints": [
        {"hint_id": "h1", "probe_item_id": "p1", "element": "Se", "observed_elements": ["Ti"], "turn_id": "t1"},
    ],
    "judgements": [
        {"judgement_id": "j1", "top3": [{"type": "ILI", "score": 0.6}]},
    ],
    "shadow_posterior": {
        "top3": [{"type": "ILI", "probability": 0.5}],
        "entropy": 1.2,
        "margin": 0.2,
        "n_observations": 2,
    },
}

_UNLABELLED_PAYLOAD = {
    "run_id": "run-b",
    "conversation_id": "conv-b",
    "reference_type": None,
    "observations": [
        {
            "observation_id": "o3",
            "element": "Fe",
            "attitude": "sought_from_others",
            "dimension_marker": "situational_adaptation",
            "confidence": 0.6,
            "source_kind": "reflective_probe",
        },
    ],
    "substitution_hints": [],
    "judgements": [],
    "shadow_posterior": None,
}


class BuildReportTests(unittest.TestCase):
    def test_per_file_summary_and_labelled_count(self) -> None:
        with TemporaryDirectory() as root:
            _write(Path(root) / "run-a.json", _LABELLED_PAYLOAD)
            _write(Path(root) / "run-b.json", _UNLABELLED_PAYLOAD)
            report = build_report(root)

            self.assertEqual(report["file_count"], 2)
            self.assertEqual(report["labelled_file_count"], 1)
            by_run = {entry["run_id"]: entry for entry in report["files"]}
            self.assertEqual(by_run["run-a"]["n_observations"], 2)
            self.assertEqual(by_run["run-a"]["n_hints"], 1)
            self.assertEqual(by_run["run-a"]["n_judgements"], 1)
            self.assertEqual(by_run["run-a"]["reference_type"], "ILI")
            self.assertEqual(by_run["run-a"]["shadow_top1"], "ILI")
            self.assertEqual(by_run["run-b"]["reference_type"], None)
            self.assertIsNone(by_run["run-b"]["shadow_top1"])

    def test_observed_counts_only_from_labelled_files(self) -> None:
        with TemporaryDirectory() as root:
            _write(Path(root) / "run-a.json", _LABELLED_PAYLOAD)
            _write(Path(root) / "run-b.json", _UNLABELLED_PAYLOAD)
            report = build_report(root)

            observed = report["observed_counts"]
            attitude_total = sum(
                sum(row.values()) for row in observed["attitude_given_block"].values()
            )
            dimension_total = sum(
                sum(row.values()) for row in observed["dimension_given_level"].values()
            )
            # Exactly the 2 observations from the labelled file are counted;
            # the unlabelled file's 1 observation never contributes.
            self.assertEqual(attitude_total, 2)
            self.assertEqual(dimension_total, 2)

    def test_proposed_table_adds_prior_pseudo_counts_to_observed_counts(self) -> None:
        with TemporaryDirectory() as root:
            _write(Path(root) / "run-a.json", _LABELLED_PAYLOAD)
            report = build_report(root)

            proposed = report["proposed_table"]
            self.assertEqual(proposed["status"], "proposal_only_not_written")
            # Ti in ILI is a strong (id-block, 4D) position: acted_with should
            # exceed the frozen prior's own id-block acted_with pseudo-count (5).
            id_row = proposed["attitude_given_block"]["id"]
            self.assertGreater(id_row["acted_with"], 5)
            self.assertIn("rationale", id_row)

    def test_empty_directory_yields_zero_files(self) -> None:
        with TemporaryDirectory() as root:
            report = build_report(Path(root) / "does-not-exist")
            self.assertEqual(report["file_count"], 0)
            self.assertEqual(report["labelled_file_count"], 0)

    def test_never_writes_data_rules(self) -> None:
        with TemporaryDirectory() as root:
            _write(Path(root) / "run-a.json", _LABELLED_PAYLOAD)
            rules_path = Path("data/rules/bayes-confusion.v0.1.json")
            before = rules_path.read_bytes()
            build_report(root)
            after = rules_path.read_bytes()
            self.assertEqual(before, after)


class MainCliTests(unittest.TestCase):
    def test_out_flag_writes_json_file(self) -> None:
        with TemporaryDirectory() as root:
            _write(Path(root) / "run-a.json", _LABELLED_PAYLOAD)
            out_path = Path(root) / "report.json"
            exit_code = main([root, "--out", str(out_path)])
            self.assertEqual(exit_code, 0)
            payload = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["file_count"], 1)


def _corpus_record(respondent_id: str, reference_label: str, *, is_retest: bool = False) -> NormalizedRecord:
    return NormalizedRecord(
        respondent_id=respondent_id,
        reference_label=reference_label,
        quality_status="core_24q",
        is_retest=is_retest,
        answers=(NormalizedAnswer(question_id="q01", text=f"{respondent_id} answer text"),),
    )


def _write_24q_cache(
    calibration_dir: str, respondent_id: str, reference_label: str, observations: list[dict],
) -> None:
    save_cache(
        calibration_dir,
        {
            "respondent_id": respondent_id,
            "reference_label": reference_label,
            "quality_status": "core_24q",
            "observations": observations,
            "dropped_non_verbatim": 0,
        },
    )


_ILI_OBSERVATIONS = [
    {
        "question_id": "q01", "element": "Ti", "attitude": "acted_with",
        "dimension_marker": "temporal_framing", "evidence_span": "answer", "confidence": 0.8,
    },
]
_LIE_OBSERVATIONS = [
    {
        "question_id": "q01", "element": "Te", "attitude": "acted_with",
        "dimension_marker": "temporal_framing", "evidence_span": "text", "confidence": 0.7,
    },
]
_SEE_OBSERVATIONS = [
    {
        "question_id": "q01", "element": "Se", "attitude": "acted_with",
        "dimension_marker": "temporal_framing", "evidence_span": "text", "confidence": 0.6,
    },
]


class ObservedCounts24QTests(unittest.TestCase):
    def test_counts_are_confidence_weighted_and_positioned_by_reference_label(self) -> None:
        record = _corpus_record("r_ili", "ILI")
        observation = ElementObservation.from_raw_questionnaire(
            RawElementObservation(
                element="Ti", attitude="acted_with", dimension_marker="temporal_framing",
                evidence_span="answer", confidence=0.8,
            ),
            respondent_id="r_ili", question_id="q01", index=0, extraction_version="24q-corpus.v1",
        )
        attitude, dimension = observed_counts_24q([(record, (observation,))])
        # Ti in ILI is a 4D id-position element: acted_with lands in the id block, temporal_framing in 4D.
        self.assertEqual(attitude["id"]["acted_with"], 0.8)
        self.assertEqual(dimension["4D"]["temporal_framing"], 0.8)
        self.assertEqual(attitude["ego"]["acted_with"], 0.0)

    def test_unlabelled_record_never_contributes(self) -> None:
        record = _corpus_record("r_unlabelled", "ILI")
        object.__setattr__(record, "reference_label", None)
        observation = ElementObservation.from_raw_questionnaire(
            RawElementObservation(
                element="Ti", attitude="acted_with", dimension_marker="temporal_framing",
                evidence_span="answer", confidence=0.8,
            ),
            respondent_id="r_unlabelled", question_id="q01", index=0, extraction_version="24q-corpus.v1",
        )
        attitude, dimension = observed_counts_24q([(record, (observation,))])
        self.assertEqual(sum(sum(row.values()) for row in attitude.values()), 0.0)
        self.assertEqual(sum(sum(row.values()) for row in dimension.values()), 0.0)


class Build24QReportTests(unittest.TestCase):
    def test_theory_prior_baseline_and_observed_counts_shape(self) -> None:
        records = [
            _corpus_record("r_1", "ILI"),
            _corpus_record("r_2", "LIE"),
            _corpus_record("r_3", "SEE"),
        ]
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_1", "ILI", _ILI_OBSERVATIONS)
            _write_24q_cache(root, "r_2", "LIE", _LIE_OBSERVATIONS)
            _write_24q_cache(root, "r_3", "SEE", _SEE_OBSERVATIONS)

            report = build_24q_report(records, calibration_dir=root, do_fit=True)

            self.assertEqual(report["source"], "24q")
            self.assertEqual(report["n_records_in_partition"], 3)
            self.assertEqual(report["n_respondents_with_cached_observations"], 3)
            self.assertEqual(report["n_respondents_missing_cache"], 0)
            baseline = report["theory_prior_baseline"]
            self.assertEqual(baseline["n_respondents"], 3)
            self.assertIsInstance(baseline["hit_at_1"], float)
            self.assertIsInstance(baseline["mean_entropy"], float)
            self.assertIn("ILI", baseline["per_type_recall"])
            self.assertIn("leave_one_out_fit", report)
            self.assertEqual(report["leave_one_out_fit"]["n_respondents"], 3)
            counts = report["observed_counts"]
            self.assertIn("attitude_given_block", counts)
            self.assertIn("dimension_given_level", counts)
            self.assertGreater(sum(sum(row.values()) for row in counts["attitude_given_block"].values()), 0)

    def test_missing_cache_is_counted_not_failed(self) -> None:
        records = [_corpus_record("r_1", "ILI"), _corpus_record("r_2", "LIE")]
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_1", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(records, calibration_dir=root, do_fit=True)
            self.assertEqual(report["n_respondents_with_cached_observations"], 1)
            self.assertEqual(report["n_respondents_missing_cache"], 1)
            # Only one respondent with observations: no leave-one-out fit (needs >=2).
            self.assertNotIn("leave_one_out_fit", report)

    def test_retest_duplicates_collapse_to_first_record(self) -> None:
        records = [_corpus_record("r_1", "ILI"), _corpus_record("r_1", "ILI", is_retest=True)]
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_1", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(records, calibration_dir=root, do_fit=False)
            self.assertEqual(report["n_respondents_with_cached_observations"], 1)

    def test_never_writes_data_rules(self) -> None:
        records = [_corpus_record("r_1", "ILI"), _corpus_record("r_2", "LIE")]
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_1", "ILI", _ILI_OBSERVATIONS)
            _write_24q_cache(root, "r_2", "LIE", _LIE_OBSERVATIONS)
            before = _DEFAULT_CONFUSION_PATH.read_bytes()
            build_24q_report(records, calibration_dir=root, do_fit=True)
            after = _DEFAULT_CONFUSION_PATH.read_bytes()
            self.assertEqual(before, after)


def _observations_dataset() -> list[tuple[NormalizedRecord, tuple[ElementObservation, ...]]]:
    ili_observation = ElementObservation.from_raw_questionnaire(
        RawElementObservation(
            element="Ti", attitude="acted_with", dimension_marker="temporal_framing",
            evidence_span="answer", confidence=0.8,
        ),
        respondent_id="r_ili", question_id="q01", index=0, extraction_version="24q-corpus.v1",
    )
    lie_observation = ElementObservation.from_raw_questionnaire(
        RawElementObservation(
            element="Te", attitude="acted_with", dimension_marker="temporal_framing",
            evidence_span="text", confidence=0.7,
        ),
        respondent_id="r_lie", question_id="q01", index=0, extraction_version="24q-corpus.v1",
    )
    return [
        (_corpus_record("r_ili", "ILI"), (ili_observation,)),
        (_corpus_record("r_lie", "LIE"), (lie_observation,)),
    ]


class TheoryPriorMetricsTests(unittest.TestCase):
    def test_metrics_shape_and_bounds(self) -> None:
        params = BayesParams(confusion=ConfusionModel.load(_DEFAULT_CONFUSION_PATH))
        metrics = theory_prior_metrics(_observations_dataset(), params)
        self.assertEqual(metrics["n_respondents"], 2)
        self.assertGreaterEqual(metrics["hit_at_1"], 0.0)
        self.assertLessEqual(metrics["hit_at_1"], 1.0)
        self.assertGreaterEqual(metrics["hit_at_3"], metrics["hit_at_1"])
        self.assertIn("ILI", metrics["per_type_recall"])
        self.assertIn("LIE", metrics["per_type_recall"])


class FitConfusionModelTests(unittest.TestCase):
    def test_fitted_rows_are_normalized_and_never_overwrite_the_base_file(self) -> None:
        base = ConfusionModel.load(_DEFAULT_CONFUSION_PATH)
        before = _DEFAULT_CONFUSION_PATH.read_bytes()

        fitted = fit_confusion_model(_observations_dataset(), base, confusion_path=_DEFAULT_CONFUSION_PATH)

        self.assertEqual(fitted.status, "proposed_fit_not_frozen")
        for row in fitted.attitude_given_block.values():
            self.assertAlmostEqual(sum(row.values()), 1.0, places=9)
        for row in fitted.dimension_given_level.values():
            self.assertAlmostEqual(sum(row.values()), 1.0, places=9)
        # Ti/ILI and Te/LIE are both id-block (4D) positions: acted_with/temporal_framing observed
        # twice should raise the id-block's acted_with share above the frozen prior's own share.
        self.assertGreater(fitted.attitude_given_block["id"]["acted_with"], base.attitude_given_block["id"]["acted_with"])
        self.assertEqual(_DEFAULT_CONFUSION_PATH.read_bytes(), before)


class LeaveOneOutCvTests(unittest.TestCase):
    def test_n_respondents_and_bounded_hit_rates(self) -> None:
        result = leave_one_out_cv(_observations_dataset(), confusion_path=_DEFAULT_CONFUSION_PATH)
        self.assertEqual(result["n_respondents"], 2)
        self.assertGreaterEqual(result["hit_at_1"], 0.0)
        self.assertLessEqual(result["hit_at_1"], 1.0)
        self.assertGreaterEqual(result["hit_at_3"], result["hit_at_1"])


class JudgeSideBySide24QTests(unittest.TestCase):
    def test_fake_judge_hit_and_agreement(self) -> None:
        records = [_corpus_record("r_a", "ILI")]

        def _fake_infer(request):
            obs_id = request["element_profile"]["Ti"]["observations"][0]["observation_id"]
            return {
                "top3": [{"type": "ILI", "score": 0.6}, {"type": "LIE", "score": 0.3}, {"type": "SEE", "score": 0.1}],
                "pairwise": [
                    {
                        "a": "ILI", "b": "LIE", "distinguishing_element": "Ti",
                        "contrast": {"pos_a": "demonstrative", "pos_b": "ignoring"},
                        "evidence_observation_ids": [obs_id],
                    },
                    {
                        "a": "LIE", "b": "SEE", "distinguishing_element": "Ti",
                        "contrast": {"pos_a": "ignoring", "pos_b": "vulnerable"},
                        "evidence_observation_ids": [obs_id],
                    },
                ],
                "confidence": 0.5,
                "undecided_between": None,
                "cited_observation_ids": [obs_id],
                "notes_zh": "测试",
            }

        judge = DeterministicJudge(function=_fake_infer)
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, judge_provider=judge, judge_repeats=2,
            )
        side_by_side = report["judge_side_by_side"]
        self.assertEqual(side_by_side["n_calls"], 2)
        self.assertEqual(side_by_side["n_failures"], 0)
        self.assertEqual(side_by_side["hit_at_1"], 1.0)
        self.assertEqual(side_by_side["hit_at_3"], 1.0)

    def test_invalid_judge_output_is_counted_as_failure_not_raised(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        judge = DeterministicJudge(function=lambda request: {"not": "a valid judgement"})
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, judge_provider=judge, judge_repeats=1,
            )
        side_by_side = report["judge_side_by_side"]
        self.assertEqual(side_by_side["n_calls"], 1)
        self.assertEqual(side_by_side["n_failures"], 1)
        self.assertIsNone(side_by_side["hit_at_1"])

    def test_failing_judge_records_class_and_truncated_message(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        # Missing "top3" trips SchemaError inside _validate_judgement: our own message, safe to
        # record (truncated), unlike a provider-facing AdapterError.
        judge = DeterministicJudge(function=lambda request: {"not": "a valid judgement"})
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, judge_provider=judge, judge_repeats=1,
            )
        side_by_side = report["judge_side_by_side"]
        self.assertEqual(len(side_by_side["failures"]), 1)
        failure = side_by_side["failures"][0]
        self.assertEqual(failure["respondent_id"], "r_a")
        self.assertEqual(failure["exception_class"], "SchemaError")
        self.assertIsNone(failure["code"])
        self.assertIsInstance(failure["message"], str)
        self.assertLessEqual(len(failure["message"]), 120)
        self.assertEqual(side_by_side["failure_counts"], {"SchemaError": 1})

    def test_adapter_error_failure_never_carries_provider_text(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        from socionics_agent.adapters import AdapterError

        def _raise(request):
            raise AdapterError("secret provider text should never leak", code="rate_limited")

        judge = DeterministicJudge(function=_raise)
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, judge_provider=judge, judge_repeats=1,
            )
        failure = report["judge_side_by_side"]["failures"][0]
        self.assertEqual(failure["exception_class"], "AdapterError")
        self.assertEqual(failure["code"], "rate_limited")
        self.assertIsNone(failure["message"])
        self.assertNotIn("secret provider text", json.dumps(report))

    def test_per_type_recall_and_predicted_counts(self) -> None:
        records = [_corpus_record("r_a", "ILI")]

        def _fake_infer(request):
            obs_id = request["element_profile"]["Ti"]["observations"][0]["observation_id"]
            return {
                "top3": [{"type": "ILI", "score": 0.6}, {"type": "LIE", "score": 0.3}, {"type": "SEE", "score": 0.1}],
                "pairwise": [
                    {
                        "a": "ILI", "b": "LIE", "distinguishing_element": "Ti",
                        "contrast": {"pos_a": "demonstrative", "pos_b": "ignoring"},
                        "evidence_observation_ids": [obs_id],
                    },
                    {
                        "a": "LIE", "b": "SEE", "distinguishing_element": "Ti",
                        "contrast": {"pos_a": "ignoring", "pos_b": "vulnerable"},
                        "evidence_observation_ids": [obs_id],
                    },
                ],
                "confidence": 0.5,
                "undecided_between": None,
                "cited_observation_ids": [obs_id],
                "notes_zh": "测试",
            }

        judge = DeterministicJudge(function=_fake_infer)
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, judge_provider=judge, judge_repeats=1,
            )
        side_by_side = report["judge_side_by_side"]
        self.assertEqual(side_by_side["per_type_recall"], {"ILI": 1.0})
        self.assertEqual(side_by_side["predicted_counts"], {"ILI": 1})

    def test_repeat_stability_reported_when_repeats_greater_than_one(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        calls = {"n": 0}

        # Ti positions: ILI=demonstrative, LIE=ignoring, SEE=vulnerable (used to keep the
        # judge's pairwise contrast valid regardless of which type ends up first/second).
        _ti_position = {"ILI": "demonstrative", "LIE": "ignoring", "SEE": "vulnerable"}

        def _fake_infer(request):
            calls["n"] += 1
            obs_id = request["element_profile"]["Ti"]["observations"][0]["observation_id"]
            # First call disagrees with the rest: modal top-1 is ILI, stability should be 2/3.
            top1 = "LIE" if calls["n"] == 1 else "ILI"
            other = "ILI" if top1 == "LIE" else "LIE"
            return {
                "top3": [{"type": top1, "score": 0.6}, {"type": other, "score": 0.3}, {"type": "SEE", "score": 0.1}],
                "pairwise": [
                    {
                        "a": top1, "b": other, "distinguishing_element": "Ti",
                        "contrast": {"pos_a": _ti_position[top1], "pos_b": _ti_position[other]},
                        "evidence_observation_ids": [obs_id],
                    },
                    {
                        "a": other, "b": "SEE", "distinguishing_element": "Ti",
                        "contrast": {"pos_a": _ti_position[other], "pos_b": _ti_position["SEE"]},
                        "evidence_observation_ids": [obs_id],
                    },
                ],
                "confidence": 0.5,
                "undecided_between": None,
                "cited_observation_ids": [obs_id],
                "notes_zh": "测试",
            }

        judge = DeterministicJudge(function=_fake_infer)
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, judge_provider=judge, judge_repeats=3,
            )
        side_by_side = report["judge_side_by_side"]
        self.assertIn("per_respondent_stability", side_by_side)
        self.assertAlmostEqual(side_by_side["per_respondent_stability"]["r_a"], 2 / 3)
        self.assertAlmostEqual(side_by_side["mean_stability"], 2 / 3)

    def test_no_stability_fields_when_repeats_is_one(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        judge = DeterministicJudge(function=lambda request: {"not": "a valid judgement"})
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, judge_provider=judge, judge_repeats=1,
            )
        side_by_side = report["judge_side_by_side"]
        self.assertNotIn("per_respondent_stability", side_by_side)
        self.assertNotIn("mean_stability", side_by_side)


class Render24QMarkdownTests(unittest.TestCase):
    def test_renders_a_table_with_available_stages(self) -> None:
        report = {
            "n_records_in_partition": 2,
            "n_respondents_with_cached_observations": 2,
            "n_respondents_missing_cache": 0,
            "theory_prior_baseline": {"n_respondents": 2, "hit_at_1": 0.5, "hit_at_3": 1.0},
        }
        markdown = render_24q_markdown(report)
        self.assertIn("theory_prior_baseline", markdown)
        self.assertIn("0.500", markdown)
        self.assertIn("leave_one_out_fit", markdown)

    def test_renders_judge_failure_counts_table(self) -> None:
        report = {
            "n_records_in_partition": 1,
            "n_respondents_with_cached_observations": 1,
            "n_respondents_missing_cache": 0,
            "theory_prior_baseline": {"n_respondents": 1, "hit_at_1": 1.0, "hit_at_3": 1.0},
            "judge_side_by_side": {
                "n_calls": 2, "n_failures": 1, "hit_at_1": 1.0, "hit_at_3": 1.0,
                "failure_counts": {"SchemaError": 1},
            },
        }
        markdown = render_24q_markdown(report)
        self.assertIn("judge failures", markdown)
        self.assertIn("SchemaError", markdown)
        self.assertIn("| 1 |", markdown)


class Main24QCliTests(unittest.TestCase):
    def test_frozen_and_excluded_never_reach_development_processing(self) -> None:
        with TemporaryDirectory() as root:
            root_path = Path(root)
            normalized_path = root_path / "normalized.internal.jsonl"
            freeze_path = root_path / "freeze-manifest.json"
            exclusions_path = root_path / "development-exclusions.json"
            calibration_dir = root_path / "calibration"
            out_path = root_path / "report.json"

            records = [
                {
                    "respondent_id": "r_dev", "reference_label": "ILI", "quality_status": "core_24q",
                    "is_retest": False, "answers": [{"question_id": "q01", "text": "r_dev answer"}],
                },
                {
                    "respondent_id": "r_frozen", "reference_label": "LIE", "quality_status": "core_24q",
                    "is_retest": False, "answers": [{"question_id": "q01", "text": "r_frozen answer"}],
                },
                {
                    "respondent_id": "r_excluded", "reference_label": "SEE", "quality_status": "core_24q",
                    "is_retest": False, "answers": [{"question_id": "q01", "text": "r_excluded answer"}],
                },
            ]
            normalized_path.write_text(
                "\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\n",
                encoding="utf-8",
            )
            freeze_path.write_text(
                json.dumps({"entries": [{"partition": "frozen", "respondent_id": "r_frozen"}]}),
                encoding="utf-8",
            )
            exclusions_path.write_text(
                json.dumps({"entries": [{"partition": "development_excluded", "respondent_id": "r_excluded"}]}),
                encoding="utf-8",
            )
            _write_24q_cache(str(calibration_dir), "r_dev", "ILI", _ILI_OBSERVATIONS)
            _write_24q_cache(str(calibration_dir), "r_frozen", "LIE", _LIE_OBSERVATIONS)
            _write_24q_cache(str(calibration_dir), "r_excluded", "SEE", _SEE_OBSERVATIONS)

            exit_code = main(
                [
                    "--source", "24q",
                    "--normalized-path", str(normalized_path),
                    "--freeze-manifest-path", str(freeze_path),
                    "--exclusions-path", str(exclusions_path),
                    "--calibration-dir", str(calibration_dir),
                    "--no-fit",
                    "--out", str(out_path),
                ]
            )
            self.assertEqual(exit_code, 0)
            report = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(report["n_records_in_partition"], 1)
            self.assertEqual(report["n_respondents_with_cached_observations"], 1)
            self.assertNotIn("frozen", str(report))

            frozen_out_path = root_path / "frozen-report.json"
            exit_code = main(
                [
                    "--source", "24q", "--frozen",
                    "--normalized-path", str(normalized_path),
                    "--freeze-manifest-path", str(freeze_path),
                    "--exclusions-path", str(exclusions_path),
                    "--calibration-dir", str(calibration_dir),
                    "--out", str(frozen_out_path),
                ]
            )
            self.assertEqual(exit_code, 0)
            frozen_report = json.loads(frozen_out_path.read_text(encoding="utf-8"))
            self.assertEqual(frozen_report["n_records_in_partition"], 1)
            self.assertEqual(frozen_report["n_respondents_with_cached_observations"], 1)
            # The frozen run must never fold in the LOO fit (evaluated once, no cross-validation).
            self.assertNotIn("leave_one_out_fit", frozen_report)

    def test_default_report_path_writes_json_and_markdown_under_calibration_dir(self) -> None:
        with TemporaryDirectory() as root:
            root_path = Path(root)
            normalized_path = root_path / "normalized.internal.jsonl"
            freeze_path = root_path / "freeze-manifest.json"
            exclusions_path = root_path / "development-exclusions.json"
            calibration_dir = root_path / "calibration"

            normalized_path.write_text(
                json.dumps(
                    {
                        "respondent_id": "r_dev", "reference_label": "ILI", "quality_status": "core_24q",
                        "is_retest": False, "answers": [{"question_id": "q01", "text": "r_dev answer"}],
                    },
                    ensure_ascii=False,
                )
                + "\n",
                encoding="utf-8",
            )
            freeze_path.write_text(json.dumps({"entries": []}), encoding="utf-8")
            exclusions_path.write_text(json.dumps({"entries": []}), encoding="utf-8")
            _write_24q_cache(str(calibration_dir), "r_dev", "ILI", _ILI_OBSERVATIONS)

            exit_code = main(
                [
                    "--source", "24q",
                    "--normalized-path", str(normalized_path),
                    "--freeze-manifest-path", str(freeze_path),
                    "--exclusions-path", str(exclusions_path),
                    "--calibration-dir", str(calibration_dir),
                    "--no-fit",
                ]
            )
            self.assertEqual(exit_code, 0)
            report_files = list((calibration_dir / "reports").glob("*-24q.json"))
            markdown_files = list((calibration_dir / "reports").glob("*-24q.md"))
            self.assertEqual(len(report_files), 1)
            self.assertEqual(len(markdown_files), 1)


def _direct_response(
    top1: str = "ILI", top2: str = "LIE", top3_type: str = "SEE",
    scores: tuple[float, float, float] = (0.7, 0.2, 0.1), notes: str = "测试",
) -> dict:
    return {
        "top3": [
            {"type": top1, "score": scores[0]},
            {"type": top2, "score": scores[1]},
            {"type": top3_type, "score": scores[2]},
        ],
        "notes_zh": notes,
    }


class BuildDirectTypingRequestTests(unittest.TestCase):
    def test_request_shape(self) -> None:
        request = build_direct_typing_request(
            "r_a", [("q01", "你觉得可以侵占他人的空间吗？", "从不")],
        )
        self.assertEqual(request["respondent_id"], "r_a")
        self.assertIn("output_schema", request)
        self.assertEqual(
            request["answers"],
            [{"question_id": "q01", "question_text": "你觉得可以侵占他人的空间吗？", "answer": "从不"}],
        )


class ValidateDirectTypingTests(unittest.TestCase):
    def test_valid_payload_parses(self) -> None:
        top3 = _validate_direct_typing(_direct_response())
        self.assertEqual(top3, (("ILI", 0.7), ("LIE", 0.2), ("SEE", 0.1)))

    def test_duplicate_types_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            _validate_direct_typing(_direct_response(top1="ILI", top2="ILI"))

    def test_increasing_score_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            _validate_direct_typing(_direct_response(scores=(0.2, 0.7, 0.1)))

    def test_unknown_type_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            _validate_direct_typing(_direct_response(top1="XXX"))

    def test_missing_notes_rejected(self) -> None:
        payload = _direct_response()
        del payload["notes_zh"]
        with self.assertRaises(SchemaError):
            _validate_direct_typing(payload)

    def test_wrong_length_rejected(self) -> None:
        payload = _direct_response()
        payload["top3"] = payload["top3"][:2]
        with self.assertRaises(SchemaError):
            _validate_direct_typing(payload)


class DirectTypingSideBySideTests(unittest.TestCase):
    def test_metrics_and_predicted_counts(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: _direct_response())
        with TemporaryDirectory() as root:
            report = direct_typing_side_by_side(records, direct_typer=typer, calibration_dir=root)
        self.assertEqual(report["n_calls"], 1)
        self.assertEqual(report["n_failures"], 0)
        self.assertEqual(report["hit_at_1"], 1.0)
        self.assertEqual(report["hit_at_3"], 1.0)
        self.assertEqual(report["per_type_recall"], {"ILI": 1.0})
        self.assertEqual(report["predicted_counts"], {"ILI": 1})

    def test_rerun_skips_cached_respondent(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: _direct_response())
        with TemporaryDirectory() as root:
            direct_typing_side_by_side(records, direct_typer=typer, calibration_dir=root)
            self.assertEqual(len(typer.requests), 1)
            report = direct_typing_side_by_side(records, direct_typer=typer, calibration_dir=root)
            # No new provider call: the cached (respondent, repeat) pair is read back instead.
            self.assertEqual(len(typer.requests), 1)
            self.assertEqual(report["n_calls"], 1)
            self.assertEqual(report["hit_at_1"], 1.0)
            self.assertTrue(direct_cache_path(root, "r_a", 0).exists())
            self.assertIsNotNone(load_direct_cached(root, "r_a", 0))

    def test_failure_is_counted_and_never_cached(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: {"not": "valid"})
        with TemporaryDirectory() as root:
            report = direct_typing_side_by_side(records, direct_typer=typer, calibration_dir=root)
            self.assertEqual(report["n_calls"], 0)
            self.assertEqual(report["n_failures"], 1)
            self.assertEqual(len(report["failures"]), 1)
            failure = report["failures"][0]
            self.assertEqual(failure["respondent_id"], "r_a")
            self.assertEqual(failure["exception_class"], "SchemaError")
            self.assertEqual(report["failure_counts"], {"SchemaError": 1})
            self.assertIsNone(report["hit_at_1"])
            # A failed call is never cached, so the next run retries it.
            self.assertFalse(direct_cache_path(root, "r_a", 0).exists())

    def test_adapter_error_never_carries_provider_text(self) -> None:
        from socionics_agent.adapters import AdapterError

        records = [_corpus_record("r_a", "ILI")]

        def _raise(request):
            raise AdapterError("secret provider text should never leak", code="rate_limited")

        typer = DeterministicDirectTyper(function=_raise)
        with TemporaryDirectory() as root:
            report = direct_typing_side_by_side(records, direct_typer=typer, calibration_dir=root)
        failure = report["failures"][0]
        self.assertEqual(failure["exception_class"], "AdapterError")
        self.assertEqual(failure["code"], "rate_limited")
        self.assertIsNone(failure["message"])
        self.assertNotIn("secret provider text", json.dumps(report))

    def test_agreement_with_judge_and_prior(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: _direct_response(top1="ILI"))
        with TemporaryDirectory() as root:
            report = direct_typing_side_by_side(
                records, direct_typer=typer, calibration_dir=root,
                judge_top1_by_respondent={"r_a": "ILI"},
                prior_top1_by_respondent={"r_a": "LIE"},
            )
        self.assertEqual(report["agreement_at_1_with_judge"], 1.0)
        self.assertEqual(report["agreement_at_1_with_prior"], 0.0)

    def test_repeat_stability_reported(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        calls = {"n": 0}

        def _fake_infer(request):
            calls["n"] += 1
            top1 = "LIE" if calls["n"] == 1 else "ILI"
            other = "ILI" if top1 == "LIE" else "LIE"
            return _direct_response(top1=top1, top2=other)

        typer = DeterministicDirectTyper(function=_fake_infer)
        with TemporaryDirectory() as root:
            report = direct_typing_side_by_side(
                records, direct_typer=typer, calibration_dir=root, repeats=3,
            )
        self.assertIn("per_respondent_stability", report)
        self.assertAlmostEqual(report["per_respondent_stability"]["r_a"], 2 / 3)
        self.assertAlmostEqual(report["mean_stability"], 2 / 3)

    def test_no_stability_fields_when_repeats_is_one(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: _direct_response())
        with TemporaryDirectory() as root:
            report = direct_typing_side_by_side(records, direct_typer=typer, calibration_dir=root)
        self.assertNotIn("per_respondent_stability", report)
        self.assertNotIn("mean_stability", report)

    def test_no_answer_text_in_cache_or_report(self) -> None:
        sentinel = "sentinel-answer-text-never-persisted"
        record = NormalizedRecord(
            respondent_id="r_a", reference_label="ILI", quality_status="core_24q", is_retest=False,
            answers=(NormalizedAnswer(question_id="q01", text=sentinel),),
        )
        typer = DeterministicDirectTyper(function=lambda request: _direct_response())
        with TemporaryDirectory() as root:
            report = direct_typing_side_by_side([record], direct_typer=typer, calibration_dir=root)
            self.assertNotIn(sentinel, json.dumps(report))
            cache_path = direct_cache_path(root, "r_a", 0)
            self.assertNotIn(sentinel, cache_path.read_text(encoding="utf-8"))
        # The sentinel text does reach the outgoing request (needed for the provider call itself);
        # only the persisted cache/report must stay free of it.
        self.assertIn(sentinel, json.dumps(typer.requests))

    def test_progress_lines_printed_to_stream(self) -> None:
        import io

        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: _direct_response())
        stream = io.StringIO()
        with TemporaryDirectory() as root:
            direct_typing_side_by_side(records, direct_typer=typer, calibration_dir=root, stream=stream)
        output = stream.getvalue()
        self.assertIn("[direct]", output)
        self.assertIn("r_a", output)
        self.assertIn("ok", output)


class Direct24QReportIntegrationTests(unittest.TestCase):
    def test_build_24q_report_includes_direct_raw_text_block(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: _direct_response())
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, direct_typer=typer, direct_repeats=1,
            )
        self.assertIn("direct_raw_text", report)
        self.assertEqual(report["direct_raw_text"]["hit_at_1"], 1.0)
        # theory_prior_baseline's own per_respondent_top1 is wired through automatically.
        self.assertIn("agreement_at_1_with_prior", report["direct_raw_text"])

    def test_markdown_includes_direct_raw_text_row(self) -> None:
        records = [_corpus_record("r_a", "ILI")]
        typer = DeterministicDirectTyper(function=lambda request: _direct_response())
        with TemporaryDirectory() as root:
            _write_24q_cache(root, "r_a", "ILI", _ILI_OBSERVATIONS)
            report = build_24q_report(
                records, calibration_dir=root, do_fit=False, direct_typer=typer, direct_repeats=1,
            )
        markdown = render_24q_markdown(report)
        self.assertIn("direct_raw_text", markdown)


class Render24QMarkdownDirectTests(unittest.TestCase):
    def test_renders_direct_failure_table_and_agreement_lines(self) -> None:
        report = {
            "n_records_in_partition": 1,
            "n_respondents_with_cached_observations": 1,
            "n_respondents_missing_cache": 0,
            "theory_prior_baseline": {"n_respondents": 1, "hit_at_1": 1.0, "hit_at_3": 1.0},
            "direct_raw_text": {
                "n_calls": 2, "n_failures": 1, "hit_at_1": 1.0, "hit_at_3": 1.0,
                "failure_counts": {"SchemaError": 1},
                "mean_stability": 0.5,
                "agreement_at_1_with_judge": 0.75,
                "agreement_at_1_with_prior": 0.25,
            },
        }
        markdown = render_24q_markdown(report)
        self.assertIn("direct raw-text typer failures", markdown)
        self.assertIn("SchemaError", markdown)
        self.assertIn("direct typer top-1 stability", markdown)
        self.assertIn("0.750", markdown)
        self.assertIn("0.250", markdown)


if __name__ == "__main__":
    unittest.main()
