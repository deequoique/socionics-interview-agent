"""``socionics_agent.calibration.signal_reliability_report`` (``10-06-element-
signal-labeler`` PRD R8, AC9): synthetic run-payload dicts only, no network.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.calibration import signal_cache
from socionics_agent.calibration.signal_reliability_report import (
    RubricDigestMismatch,
    build_report,
    render_markdown,
)
from socionics_agent.calibration.signal_rubric import DEFAULT_RUBRIC_PATH, load_rubric

import scripts.element_signal_reliability as esr

_CONTRACT = "24q-element-signal-labeling.v1"
_DIGEST = "digest-a"


def _label(*, strength: str = "strong", value: str = "valued", parameters: Mapping[str, str] | None = None) -> dict:
    params = {"EX": "absent", "NR": "absent", "ST": "absent", "TM": "absent"}
    if parameters:
        params.update(parameters)
    return {"strength": strength, "value": value, "parameters": dict(params), "evidence": {}, "non_verbatim": 0}


def _run(
    *,
    respondent_id: str,
    question_id: str,
    repeat: int,
    variant: str = "base",
    strength: str = "strong",
    value: str = "valued",
    parameters: Mapping[str, str] | None = None,
    explicit_demands: tuple = (),
    rubric_digest: str = _DIGEST,
    rubric_version: str = "0.1",
    model: str = "test-model",
    reasoning_effort: str = "low",
    elapsed_seconds: float = 1.0,
    usage: dict | None = None,
    raw_response: dict | None = None,
    fake: bool = False,
) -> dict:
    return {
        "contract": _CONTRACT,
        "rubric_version": rubric_version,
        "rubric_digest": rubric_digest,
        "variant": variant,
        "model": model,
        "fake": fake,
        "reasoning_effort": reasoning_effort,
        "repeat": repeat,
        "respondent_id": respondent_id,
        "question_id": question_id,
        "element": "Ti",
        "explicit_demands": list(explicit_demands),
        "elapsed_seconds": elapsed_seconds,
        "usage": usage,
        "raw_response": raw_response if raw_response is not None else {"strength": {"judgement": strength}},
        "label": _label(strength=strength, value=value, parameters=parameters),
        "dimension_raw": None,
        "dimension_strict": None,
    }


def _repeat_runs(respondent_id: str, question_id: str, values: list[str], **kwargs) -> list[dict]:
    return [
        _run(respondent_id=respondent_id, question_id=question_id, repeat=i, strength=value, **kwargs)
        for i, value in enumerate(values)
    ]


class PerfectAndDisagreementTests(unittest.TestCase):
    def test_perfect_agreement_is_reliable(self) -> None:
        runs = (
            _repeat_runs("r1", "q01", ["strong"] * 5)
            + _repeat_runs("r2", "q01", ["weak"] * 5)
            + _repeat_runs("r3", "q01", ["strong"] * 5)
        )
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        stats = report["overview"]["strength"]
        self.assertAlmostEqual(stats["alpha"], 1.0, places=9)
        self.assertEqual(stats["status"], "reliable")

    def test_random_disagreement_is_unreliable(self) -> None:
        # 20 units x 5 runs, each run an independent coin flip (seeded for
        # determinism) -- near-chance agreement, hand-verified to give both
        # alpha and the vote-share ICC(2,k) clearly below every threshold.
        import random

        rnd = random.Random(0)
        runs = []
        for index in range(20):
            values = [rnd.choice(["strong", "weak"]) for _ in range(5)]
            runs.extend(_repeat_runs(f"r{index}", "q01", values))
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        stats = report["overview"]["strength"]
        self.assertAlmostEqual(stats["alpha"], -0.089, places=3)
        self.assertLess(stats["icc_k"], 0.0)
        self.assertEqual(stats["status"], "unreliable")


class UnclearAndMissingTests(unittest.TestCase):
    def test_unclear_as_category_vs_judged_only(self) -> None:
        runs = (
            _repeat_runs("r1", "q01", ["strong"] * 5)
            + _repeat_runs("r2", "q01", ["strong", "strong", "strong", "unclear", "unclear"])
            + _repeat_runs("r3", "q01", ["weak"] * 5)
        )
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        stats = report["overview"]["strength"]
        self.assertIsNotNone(stats["alpha"])
        self.assertIsNotNone(stats["alpha_judged_only"])
        # Treating "unclear" as its own category penalizes r2's internal
        # disagreement; dropping it (judged-only) leaves r2 uniformly
        # "strong", so judged-only agreement must be at least as good.
        self.assertGreater(stats["alpha_judged_only"], stats["alpha"])
        self.assertAlmostEqual(stats["alpha_judged_only"], 1.0, places=9)

    def test_missing_rate_and_none_handling(self) -> None:
        runs = (
            _repeat_runs("r1", "q01", ["strong", "strong", "strong", "missing", "missing"])
            + _repeat_runs("r2", "q01", ["weak"] * 5)
        )
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        stats = report["overview"]["strength"]
        self.assertAlmostEqual(stats["missing_rate"], 2 / 10, places=9)
        self.assertAlmostEqual(stats["alpha"], 1.0, places=9)
        self.assertAlmostEqual(stats["distribution"]["missing"], 2 / 10, places=9)


class DimensionCodingTests(unittest.TestCase):
    def test_dimension_raw_and_strict_coding(self) -> None:
        runs = [
            _run(respondent_id="rA", question_id="q01", repeat=0, parameters={}),  # none present -> 0
            _run(
                respondent_id="rB", question_id="q02", repeat=0,
                parameters={"TM": "present", "ST": "present"}, explicit_demands=("TM",),
            ),  # raw: TM highest -> 4; strict ignores TM -> ST -> 3
            _run(respondent_id="rC", question_id="q03", repeat=0, parameters={"NR": "present"}),  # raw/strict -> 2
            _run(
                respondent_id="rD", question_id="q04", repeat=0,
                parameters={"EX": "missing"}, explicit_demands=("EX",),
            ),  # missing checked before ignore -> None either way
        ]
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        raw_dist = report["overview"]["dimension_raw"]["distribution"]
        strict_dist = report["overview"]["dimension_strict"]["distribution"]
        self.assertAlmostEqual(raw_dist["0"], 0.25, places=9)
        self.assertAlmostEqual(raw_dist["4"], 0.25, places=9)
        self.assertAlmostEqual(raw_dist["2"], 0.25, places=9)
        self.assertAlmostEqual(raw_dist["missing"], 0.25, places=9)
        self.assertAlmostEqual(strict_dist["0"], 0.25, places=9)
        self.assertAlmostEqual(strict_dist["3"], 0.25, places=9)
        self.assertAlmostEqual(strict_dist["2"], 0.25, places=9)
        self.assertAlmostEqual(strict_dist["missing"], 0.25, places=9)


class VoteShareIccTests(unittest.TestCase):
    def test_full_judged_units_only_enter_the_matrix(self) -> None:
        runs = []
        # Three full-length (k=3), fully judged units -- enter the ICC matrix.
        for respondent, values in (("r1", ["strong", "strong", "weak"]), ("r2", ["strong", "weak", "weak"]), ("r3", ["weak", "weak", "weak"])):
            runs.extend(_repeat_runs(respondent, "q01", values))
        # Full-length but not fully judged (contains "unclear") -- excluded
        # from the matrix, still counted in the total.
        runs.extend(_repeat_runs("r4", "q01", ["strong", "unclear", "weak"]))
        # Short unit (2 < modal k=3) -- dropped from the matrix, counted.
        runs.extend(_repeat_runs("r5", "q01", ["strong", "weak"]))

        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        stats = report["overview"]["strength"]
        self.assertEqual(report["header"]["k"], 3)
        self.assertEqual(stats["n_units_total"], 5)
        self.assertEqual(stats["n_units_used"], 3)
        self.assertAlmostEqual(stats["share_units_used"], 0.6, places=9)
        self.assertIsNotNone(stats["icc_single"])
        self.assertIsNotNone(stats["icc_k"])

    def test_markdown_overview_shows_icc_units_share_coverage(self) -> None:
        # Same 5-unit fixture as above: a high ICC on just 3/5 units must be
        # visible next to the coverage share, not reported in isolation.
        runs = []
        for respondent, values in (
            ("r1", ["strong", "strong", "weak"]),
            ("r2", ["strong", "weak", "weak"]),
            ("r3", ["weak", "weak", "weak"]),
        ):
            runs.extend(_repeat_runs(respondent, "q01", values))
        runs.extend(_repeat_runs("r4", "q01", ["strong", "unclear", "weak"]))
        runs.extend(_repeat_runs("r5", "q01", ["strong", "weak"]))

        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        markdown = render_markdown(report)
        header_line = next(line for line in markdown.splitlines() if line.startswith("| field |"))
        self.assertIn("icc_k", header_line)
        self.assertIn("icc_units_share", header_line)
        self.assertLess(header_line.index("icc_k"), header_line.index("icc_units_share"))
        strength_row = next(
            line for line in markdown.splitlines() if line.startswith("| strength |")
        )
        columns = [cell.strip() for cell in strength_row.strip("|").split("|")]
        icc_units_share_index = [cell.strip() for cell in header_line.strip("|").split("|")].index(
            "icc_units_share"
        )
        self.assertEqual(columns[icc_units_share_index], "0.600")


class PerQuestionTests(unittest.TestCase):
    def test_per_question_breakdown_is_separated(self) -> None:
        runs = (
            _repeat_runs("r1", "q01", ["strong"] * 3)
            + _repeat_runs("r2", "q01", ["weak"] * 3)
            + _repeat_runs("r3", "q02", ["strong", "strong", "weak"])
        )
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        per_question = report["per_question"]
        self.assertEqual(set(per_question), {"q01", "q02"})
        self.assertEqual(per_question["q01"]["strength"]["n_units"], 2)
        self.assertEqual(per_question["q02"]["strength"]["n_units"], 1)
        self.assertAlmostEqual(per_question["q01"]["strength"]["alpha"], 1.0, places=9)


class PerturbationTests(unittest.TestCase):
    def test_hand_built_perturbation_case_with_tie(self) -> None:
        base_runs = (
            _repeat_runs("r1", "q01", ["strong", "strong", "weak", "weak"])  # tie -> majority None
            + _repeat_runs("r2", "q01", ["strong", "strong", "weak"])  # majority strong
            + _repeat_runs("r3", "q01", ["weak", "weak", "weak"])  # majority weak
        )
        variant_runs = (
            _repeat_runs("r1", "q01", ["weak", "weak", "weak"], variant="alt_wording")  # majority weak
            + _repeat_runs("r2", "q01", ["strong", "strong", "strong"], variant="alt_wording")  # majority strong
            + _repeat_runs("r3", "q01", ["strong", "strong", "strong"], variant="alt_wording")  # majority strong
        )
        manifest_keys = [("r1", "q01"), ("r2", "q01"), ("r3", "q01")]
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full",
            base_runs=base_runs, perturb_runs={"alt_wording": variant_runs}, perturb_manifest_keys=manifest_keys,
        )
        self.assertTrue(report["perturbation"]["included"])
        field = report["perturbation"]["variants"]["alt_wording"]["fields"]["strength"]
        self.assertEqual(field["n_units"], 3)
        self.assertAlmostEqual(field["majority_agreement"], 0.5, places=9)
        self.assertAlmostEqual(field["alpha_two_raters"], 0.0, places=6)
        self.assertAlmostEqual(field["mean_abs_vote_share_diff"], (0.5 + 1 / 3 + 1.0) / 3, places=6)

    def test_variant_with_no_runs_is_skipped(self) -> None:
        base_runs = _repeat_runs("r1", "q01", ["strong", "strong", "strong"])
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full",
            base_runs=base_runs, perturb_runs={"alt_wording": [], "reordered": _repeat_runs("r1", "q01", ["strong"], variant="reordered")},
            perturb_manifest_keys=[("r1", "q01")],
        )
        self.assertTrue(report["perturbation"]["included"])
        self.assertEqual(report["perturbation"]["variants"]["alt_wording"], {"status": "skipped_no_runs"})

    def test_no_perturb_data_not_included(self) -> None:
        base_runs = _repeat_runs("r1", "q01", ["strong"] * 3)
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=base_runs,
        )
        self.assertEqual(report["perturbation"], {"included": False})


class PrivacyTests(unittest.TestCase):
    def test_no_respondent_text_leaks_into_json_or_markdown(self) -> None:
        secret_evidence = "ZZZ_SECRET_EVIDENCE_TOKEN_DO_NOT_LEAK"
        secret_respondent = "r_super_secret_respondent_id_12345"
        run = _run(respondent_id=secret_respondent, question_id="q01", repeat=0)
        run["label"]["evidence"] = {"strength": secret_evidence}
        run["raw_response"] = {"strength": {"judgement": "strong", "evidence": secret_evidence}}
        runs = [run] + _repeat_runs("r_other", "q01", ["weak"] * 2)

        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        json_text = json.dumps(report, ensure_ascii=False)
        markdown_text = render_markdown(report)
        self.assertNotIn(secret_evidence, json_text)
        self.assertNotIn(secret_respondent, json_text)
        self.assertNotIn(secret_evidence, markdown_text)
        self.assertNotIn(secret_respondent, markdown_text)


class FakeRunsHeaderTests(unittest.TestCase):
    """Known defect: a ``--fake`` smoke run's report was indistinguishable
    from one built on real provider data. ``header.fake_runs`` now counts
    every run stamped ``"fake": true`` (scoped base runs plus every
    perturbation variant), and the markdown surfaces a clear warning."""

    def test_no_fake_runs_counts_zero_and_no_warning(self) -> None:
        runs = _repeat_runs("r1", "q01", ["strong", "strong"])
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        self.assertEqual(report["header"]["fake_runs"], 0)
        markdown = render_markdown(report)
        self.assertIn("fake runs: 0", markdown)
        self.assertNotIn("WARNING", markdown)

    def test_fake_base_runs_are_counted_and_warned_about(self) -> None:
        runs = _repeat_runs("r1", "q01", ["strong", "strong"], fake=True) + _repeat_runs(
            "r2", "q01", ["weak", "weak"], fake=False
        )
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        self.assertEqual(report["header"]["fake_runs"], 2)
        markdown = render_markdown(report)
        self.assertIn("fake runs: 2", markdown)
        self.assertIn("WARNING", markdown)

    def test_fake_perturb_runs_are_also_counted(self) -> None:
        base_runs = _repeat_runs("r1", "q01", ["strong", "strong"])
        variant_runs = _repeat_runs("r1", "q01", ["strong", "strong"], variant="alt_wording", fake=True)
        report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full",
            base_runs=base_runs, perturb_runs={"alt_wording": variant_runs}, perturb_manifest_keys=[("r1", "q01")],
        )
        self.assertEqual(report["header"]["fake_runs"], 2)
        self.assertIn("WARNING", render_markdown(report))


class ScopeAndDigestTests(unittest.TestCase):
    def test_pilot_scope_filters_to_manifest_respondents(self) -> None:
        runs = (
            _repeat_runs("rA", "q01", ["strong"])
            + _repeat_runs("rB", "q01", ["strong"])
            + _repeat_runs("rC", "q01", ["strong"])
        )
        pilot_report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="pilot",
            base_runs=runs, scope_respondent_ids=["rA", "rB"],
        )
        full_report = build_report(
            contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
        )
        self.assertEqual(pilot_report["header"]["n_units"], 2)
        self.assertEqual(full_report["header"]["n_units"], 3)

    def test_pilot_scope_requires_respondent_ids(self) -> None:
        with self.assertRaises(ValueError):
            build_report(
                contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="pilot", base_runs=[],
            )

    def test_unknown_scope_raises(self) -> None:
        with self.assertRaises(ValueError):
            build_report(
                contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="bogus", base_runs=[],
            )

    def test_digest_mismatch_raises(self) -> None:
        runs = _repeat_runs("r1", "q01", ["strong", "strong"], rubric_digest="other-digest")
        with self.assertRaises(RubricDigestMismatch):
            build_report(
                contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full", base_runs=runs,
            )

    def test_perturb_digest_mismatch_raises(self) -> None:
        base_runs = _repeat_runs("r1", "q01", ["strong", "strong"])
        variant_runs = _repeat_runs("r1", "q01", ["strong"], variant="alt_wording", rubric_digest="other-digest")
        with self.assertRaises(RubricDigestMismatch):
            build_report(
                contract_version=_CONTRACT, rubric_version="0.1", rubric_digest=_DIGEST, scope="full",
                base_runs=base_runs, perturb_runs={"alt_wording": variant_runs},
                perturb_manifest_keys=[("r1", "q01")],
            )


class ScriptLevelTests(unittest.TestCase):
    def test_pilot_scope_round_trip_through_cache_and_main(self) -> None:
        rubric = load_rubric(DEFAULT_RUBRIC_PATH)
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            for question_id in ("q01", "q02"):
                payload = _run(
                    respondent_id="rA", question_id=question_id, repeat=0,
                    rubric_digest=rubric.digest, rubric_version=rubric.version,
                )
                signal_cache.save_run(calibration_dir, rubric.version, "base", "rA", question_id, 0, payload)
            signal_cache.save_manifest(
                calibration_dir, "pilot", {"seed": "x", "size": 1, "respondent_ids": ["rA"]},
            )

            report, markdown = esr.run_report("pilot", calibration_dir=calibration_dir)
            self.assertEqual(report["header"]["scope"], "pilot")
            self.assertEqual(report["header"]["n_units"], 2)
            self.assertIn("Verdict", markdown)

            with patch.dict(os.environ, {"SOCIONICS_CALIBRATION_DIR": str(calibration_dir)}):
                exit_code = esr.main(["pilot"])
            self.assertEqual(exit_code, 0)
            reports = list((calibration_dir / "reports").glob("*-element-signal-reliability.json"))
            self.assertEqual(len(reports), 1)
            markdown_reports = list((calibration_dir / "reports").glob("*-element-signal-reliability.md"))
            self.assertEqual(len(markdown_reports), 1)

    def test_missing_pilot_manifest_errors(self) -> None:
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            with self.assertRaises(ValueError):
                esr.run_report("pilot", calibration_dir=calibration_dir)


class MainLoadsLocalEnvFirstTests(unittest.TestCase):
    """Latent bug fix: this script makes no provider call at all, so before
    this fix ``main()``'s ``config.calibration_dir()`` read -- its only
    configuration read -- never picked up a value set only in ``.env``
    (never exported in the shell). ``main()`` must call
    ``config.load_local_env()`` as its first statement."""

    def test_main_loads_local_env_before_reading_calibration_dir(self) -> None:
        rubric = load_rubric(DEFAULT_RUBRIC_PATH)
        with TemporaryDirectory() as tmp:
            calibration_dir = Path(tmp)
            payload = _run(
                respondent_id="rA", question_id="q01", repeat=0,
                rubric_digest=rubric.digest, rubric_version=rubric.version,
            )
            signal_cache.save_run(calibration_dir, rubric.version, "base", "rA", "q01", 0, payload)
            signal_cache.save_manifest(
                calibration_dir, "pilot", {"seed": "x", "size": 1, "respondent_ids": ["rA"]},
            )

            def _fake_load_local_env() -> None:
                # Stands in for a real ``.env`` file: a value never exported
                # in the shell, made visible only once ``load_local_env`` runs.
                os.environ["SOCIONICS_CALIBRATION_DIR"] = str(calibration_dir)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SOCIONICS_CALIBRATION_DIR", None)
                with patch.object(esr.config, "load_local_env", _fake_load_local_env):
                    exit_code = esr.main(["pilot"])

            self.assertEqual(exit_code, 0)
            reports = list((calibration_dir / "reports").glob("*-element-signal-reliability.json"))
            self.assertEqual(len(reports), 1)

    def test_main_calls_load_local_env_before_any_config_read(self) -> None:
        call_order: list[str] = []
        real_calibration_dir = esr.config.calibration_dir

        def _recording_load_local_env() -> None:
            call_order.append("load_local_env")

        def _recording_calibration_dir():
            call_order.append("calibration_dir")
            return real_calibration_dir()

        with TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"SOCIONICS_CALIBRATION_DIR": tmp}), \
                 patch.object(esr.config, "load_local_env", _recording_load_local_env), \
                 patch.object(esr.config, "calibration_dir", _recording_calibration_dir), \
                 patch.object(
                     esr, "run_report",
                     lambda scope, *, calibration_dir: ({"reliability_verdict": "x"}, "md"),
                 ):
                esr.main(["pilot"])

        self.assertEqual(call_order, ["load_local_env", "calibration_dir"])


if __name__ == "__main__":
    unittest.main()
