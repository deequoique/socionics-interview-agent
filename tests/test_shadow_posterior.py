"""Bayesian shadow posterior integration: state, hints, reporting, calibration export.

See ``.trellis/tasks/09-20-bayes-shadow-posterior/prd.md`` AC2-AC5 and
``design.md`` SS2-SS5 for the frozen contract this exercises.
"""

from __future__ import annotations

import ast
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.interview import convergence, sufficiency
from socionics_agent.interview.conversation import DeterministicConversationPolicy
from socionics_agent.interview.judge import DeterministicJudge
from socionics_agent.interview.observation_extractor import DeterministicObservationExtractor
from socionics_agent.interview.observations import ElementObservation
from socionics_agent.interview.orchestrator import InterviewCoordinator

from tests.test_deferred_judge_planner import (
    CONTRAST_ELEMENT,
    TOP1,
    TOP2,
    _EVENT_PLAN,
    _EventDriver,
    _coordinator,
)
from tests.test_element_observations import _payload_with_observations
from tests.test_fact_interview import NARRATIVE, _RecordingTheory
from socionics_agent.interview.extractor import DeterministicFactExtractor, DeterministicFactProvider


def _run_to_completion(coordinator: InterviewCoordinator) -> None:
    """Same minimal flow ``CalibrationExportTests`` already exercises."""

    coordinator.submit_narrative(NARRATIVE)
    coordinator.handle_user_input("差不多了")
    closed = coordinator.handle_user_input("对")
    assert closed.status == "completed"


_OTHER_ELEMENT = next(e for e in ("Ti", "Te", "Fi", "Fe", "Ni", "Ne", "Si", "Se") if e != CONTRAST_ELEMENT)


def _module_import_names(module) -> set[str]:
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return names


class ImportGraphTests(unittest.TestCase):
    def test_sufficiency_and_convergence_never_import_bayes(self) -> None:
        for module in (sufficiency, convergence):
            imports = _module_import_names(module)
            self.assertFalse(
                any("bayes" in name for name in imports),
                f"{module.__name__} must not import the shadow bayes module",
            )


class ShadowRecomputeTests(unittest.TestCase):
    def _coordinator_with_observations(self, root: str):
        theory = _RecordingTheory()
        coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="shadow-obs", theory_adapter=theory)
        payload = _payload_with_observations(coordinator.state.conversation_id)
        coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
        return coordinator

    def test_shadow_posterior_absent_until_the_background_drain_after_acceptance(self) -> None:
        """Synchronous acceptance alone does not recompute the shadow snapshot (design §2):

        only ``_drain_observation_runner`` (background merge) and hint
        recording do. The very next coordinator call drains the background
        observation extraction and recomputes.
        """

        with TemporaryDirectory() as root:
            coordinator = self._coordinator_with_observations(root)
            first = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")
            self.assertIsNone(first.error_code)
            self.assertIsNone(first.state.shadow_posterior)

            second = coordinator.start()
            self.assertIsNotNone(second.state.shadow_posterior)
            self.assertGreaterEqual(second.state.shadow_posterior["n_observations"], 1)
            self.assertEqual(len(second.state.shadow_posterior_history), 1)

    def test_history_capped_at_twenty(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._coordinator_with_observations(root)
            state = coordinator.state
            for index in range(25):
                observation = ElementObservation(
                    observation_id=f"obs_{index}",
                    confirmation_id=f"conf_{index}",
                    element="Se",
                    attitude="acted_with",
                    dimension_marker="situational_adaptation",
                    evidence_span="示例",
                    confidence=0.8,
                    source_kind="event_fact",
                    probe_item_id=None,
                    extraction_version="test.v1",
                )
                state = replace(state, element_observations=state.element_observations + (observation,))
                state = coordinator._recompute_shadow(state)
            self.assertEqual(len(state.shadow_posterior_history), 20)
            self.assertEqual(state.shadow_posterior_history[-1], state.shadow_posterior)


class SubstitutionHintTests(unittest.TestCase):
    def _reach_outstanding_contrast_probe(self, root: str, run_id: str):
        coordinator = _coordinator(root, run_id=run_id)
        driver = _EventDriver(coordinator)
        for life_domain, elements in _EVENT_PLAN:
            driver.submit(life_domain=life_domain, elements=elements)
        result = driver.submit(life_domain="other", elements=())
        self.assertIsNotNone(result.state.progress.outstanding_probe)
        self.assertEqual(result.state.progress.outstanding_probe.item_id, "contrast_top2")
        self.assertEqual(result.state.progress.outstanding_probe.element, CONTRAST_ELEMENT)
        return coordinator, driver

    def test_hint_recorded_when_probe_answered_by_substitution(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, driver = self._reach_outstanding_contrast_probe(root, "hint-substitution")
            result = driver.submit(life_domain="work", elements=(_OTHER_ELEMENT,))
            self.assertIsNone(result.state.progress.outstanding_probe)
            self.assertNotIn("contrast_top2", result.state.progress.answered_probe_ids)
            self.assertEqual(len(result.state.substitution_hints), 1)
            hint = result.state.substitution_hints[0]
            self.assertEqual(hint.probe_item_id, "contrast_top2")
            self.assertEqual(hint.element, CONTRAST_ELEMENT)
            self.assertEqual(hint.observed_elements, (_OTHER_ELEMENT,))
            self.assertEqual(result.state.to_safe_dict()["substitution_hints"]["count"], 1)

    def test_hint_not_recorded_when_target_element_observed(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, driver = self._reach_outstanding_contrast_probe(root, "hint-answered")
            result = driver.submit(life_domain="work", elements=(CONTRAST_ELEMENT,))
            self.assertIsNone(result.state.progress.outstanding_probe)
            self.assertIn("contrast_top2", result.state.progress.answered_probe_ids)
            self.assertEqual(len(result.state.substitution_hints), 0)
            self.assertEqual(result.state.to_safe_dict()["substitution_hints"]["count"], 0)

    def test_hint_not_recorded_when_nothing_observed(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, driver = self._reach_outstanding_contrast_probe(root, "hint-nothing")
            result = driver.submit(life_domain="work", elements=())
            self.assertIsNone(result.state.progress.outstanding_probe)
            self.assertEqual(len(result.state.substitution_hints), 0)


class PlannerParityTests(unittest.TestCase):
    """AC2: planner/gate/convergence outputs are identical with the shadow layer on or off."""

    def _run_plan(self, root: str, run_id: str, *, disable_shadow: bool) -> tuple[list, object]:
        coordinator = _coordinator(root, run_id=run_id)
        if disable_shadow:
            coordinator._recompute_shadow = lambda state: state  # type: ignore[method-assign]
        driver = _EventDriver(coordinator)
        texts = []
        for life_domain, elements in _EVENT_PLAN:
            result = driver.submit(life_domain=life_domain, elements=elements)
            texts.append((result.status, result.response.kind, result.response.text))
        final = driver.submit(life_domain="other", elements=())
        texts.append((final.status, final.response.kind, final.response.text))
        return texts, final.state

    def test_identical_responses_and_gate_with_shadow_disabled(self) -> None:
        with TemporaryDirectory() as root_a, TemporaryDirectory() as root_b:
            texts_a, state_a = self._run_plan(root_a, "parity-shadow-on", disable_shadow=False)
            texts_b, state_b = self._run_plan(root_b, "parity-shadow-off", disable_shadow=True)

            self.assertEqual(texts_a, texts_b)
            self.assertEqual(
                state_a.to_safe_dict()["sufficiency_gate"], state_b.to_safe_dict()["sufficiency_gate"],
            )
            # ``asked_turn_id`` embeds ``run_id`` (distinct per coordinator here),
            # so compare only the planner-meaningful fields.
            probe_a, probe_b = state_a.progress.outstanding_probe, state_b.progress.outstanding_probe
            self.assertEqual(
                (probe_a.item_id, probe_a.element, probe_a.prompt_style),
                (probe_b.item_id, probe_b.element, probe_b.prompt_style),
            )
            self.assertEqual(
                [j.top3 for j in state_a.judgements], [j.top3 for j in state_b.judgements],
            )
            self.assertIsNotNone(state_a.shadow_posterior)
            self.assertIsNone(state_b.shadow_posterior)


class CalibrationExportTests(unittest.TestCase):
    def test_export_on_completion_has_no_evidence_spans_or_raw_text(self) -> None:
        with TemporaryDirectory() as root:
            calibration_dir = Path(root) / "calibration"
            with patch("socionics_agent.interview.orchestrator._CALIBRATION_DIR", calibration_dir):
                coordinator = InterviewCoordinator(
                    checkpoint_dir=root, run_id="calib-export", calibration_export=True,
                )
                coordinator.submit_narrative(NARRATIVE)
                coordinator.set_reference_type("LIE")
                coordinator.handle_user_input("差不多了")
                closed = coordinator.handle_user_input("对")
                self.assertEqual(closed.status, "completed")

                export_path = calibration_dir / f"{coordinator.run_id}.json"
                self.assertTrue(export_path.exists())
                raw_text = export_path.read_text(encoding="utf-8")
                self.assertNotIn("evidence_span", raw_text)
                for fragment in ("项目截止日期提前", "我重新安排了工作", "按时完成"):
                    self.assertNotIn(fragment, raw_text)
                payload = json.loads(raw_text)
                self.assertEqual(payload["reference_type"], "LIE")
                self.assertEqual(payload["run_id"], coordinator.run_id)

    def test_set_reference_type_rejects_unknown_code(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="calib-invalid")
            with self.assertRaises(Exception):
                coordinator.set_reference_type("NOT_A_TYPE")

    def test_deterministic_extractor_does_not_export_by_default(self) -> None:
        """A synthetic/offline run must never pollute the calibration dataset."""

        with TemporaryDirectory() as root:
            calibration_dir = Path(root) / "calibration"
            with patch("socionics_agent.interview.orchestrator._CALIBRATION_DIR", calibration_dir):
                coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="calib-default-off")
                _run_to_completion(coordinator)
                self.assertFalse((calibration_dir / f"{coordinator.run_id}.json").exists())
                self.assertFalse(calibration_dir.exists())

    def test_provider_like_extractor_exports_by_default(self) -> None:
        """A provider-backed extractor (a live ``client``) implies a real
        interview worth collecting calibration data from -- export defaults
        on without an explicit flag."""

        with TemporaryDirectory() as root:
            calibration_dir = Path(root) / "calibration"
            extractor = DeterministicFactExtractor(DeterministicFactProvider())
            extractor.client = object()
            extractor.model = "fake-provider-model"
            with patch("socionics_agent.interview.orchestrator._CALIBRATION_DIR", calibration_dir):
                coordinator = InterviewCoordinator(
                    extractor=extractor,
                    judge=DeterministicJudge(),
                    observation_extractor=DeterministicObservationExtractor(),
                    conversation_policy=DeterministicConversationPolicy(),
                    checkpoint_dir=root,
                    run_id="calib-provider-default-on",
                )
                _run_to_completion(coordinator)
                self.assertTrue((calibration_dir / f"{coordinator.run_id}.json").exists())

    def test_explicit_flag_wins_over_the_extractor_default(self) -> None:
        with TemporaryDirectory() as root:
            calibration_dir = Path(root) / "calibration"
            with patch("socionics_agent.interview.orchestrator._CALIBRATION_DIR", calibration_dir):
                # Deterministic extractor, explicit True: exports anyway.
                on_coordinator = InterviewCoordinator(
                    checkpoint_dir=root, run_id="calib-explicit-on", calibration_export=True,
                )
                _run_to_completion(on_coordinator)
                self.assertTrue((calibration_dir / f"{on_coordinator.run_id}.json").exists())

                # Provider-like extractor, explicit False: never exports.
                extractor = DeterministicFactExtractor(DeterministicFactProvider())
                extractor.client = object()
                extractor.model = "fake-provider-model"
                off_coordinator = InterviewCoordinator(
                    extractor=extractor,
                    judge=DeterministicJudge(),
                    observation_extractor=DeterministicObservationExtractor(),
                    conversation_policy=DeterministicConversationPolicy(),
                    checkpoint_dir=root,
                    run_id="calib-explicit-off",
                    calibration_export=False,
                )
                _run_to_completion(off_coordinator)
                self.assertFalse((calibration_dir / f"{off_coordinator.run_id}.json").exists())


class LabelCommandTests(unittest.TestCase):
    """PRD deliverable 1: ``:label <TYPE>`` -- owner-only calibration tool."""

    def test_valid_type_sets_reference_type_without_echoing_it(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="label-valid")
            coordinator.submit_narrative(NARRATIVE)
            result = coordinator.handle_user_input(":label LIE")
            self.assertIsNone(result.error_code)
            self.assertEqual(result.response.kind, "conversation")
            self.assertNotIn("LIE", result.response.text)
            self.assertEqual(coordinator.state.reference_type, "LIE")

    def test_invalid_type_is_refused_without_changing_state(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="label-invalid")
            coordinator.submit_narrative(NARRATIVE)
            result = coordinator.handle_user_input(":label NOTATYPE")
            self.assertEqual(result.error_code, "reference_type_invalid")
            self.assertIsNone(coordinator.state.reference_type)

    def test_missing_argument_is_refused(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="label-missing")
            coordinator.submit_narrative(NARRATIVE)
            result = coordinator.handle_user_input(":label")
            self.assertEqual(result.error_code, "reference_type_invalid")

    def test_lowercase_type_code_is_accepted(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="label-lowercase")
            coordinator.submit_narrative(NARRATIVE)
            result = coordinator.handle_user_input(":label lie")
            self.assertIsNone(result.error_code)
            self.assertEqual(coordinator.state.reference_type, "LIE")


class FinalReportShadowTests(unittest.TestCase):
    def test_judge_vs_shadow_present_when_both_exist(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="final-report-shadow")
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            driver.submit(life_domain="other", elements=())
            # Drain the judge/observation runners and let the shadow recompute.
            coordinator.start()

            coordinator.handle_user_input("差不多了")
            closed = coordinator.handle_user_input("对")
            self.assertEqual(closed.status, "completed")
            report = closed.state.to_safe_dict()["final_report"]
            self.assertIsNotNone(report)
            self.assertIsNotNone(report["shadow_posterior"])
            self.assertIsNotNone(report["judge_vs_shadow"])
            self.assertIn("agreement_at_1", report["judge_vs_shadow"])
            self.assertIn("agreement_at_3", report["judge_vs_shadow"])


if __name__ == "__main__":
    unittest.main()
