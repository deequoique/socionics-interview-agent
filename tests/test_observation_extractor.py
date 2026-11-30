"""Background element-observation extraction: request shape, runner, coordinator wiring.

See ``.trellis/tasks/09-19-deferred-judge-planner/design.md``'s "Amendment 2:
background observation extraction" and this task's dispatch instructions
(item A) for the contract this module implements.
"""

from __future__ import annotations

from tempfile import TemporaryDirectory
import time
import unittest

from socionics_agent.facts import RawElementObservation
from socionics_agent.interview.extractor import (
    DeterministicFactExtractor,
    DeterministicFactProvider,
    FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION,
)
from socionics_agent.interview.judge import DeterministicJudge
from socionics_agent.interview.observation_extractor import (
    DeterministicObservationExtractor,
    ObservationRunner,
    build_observation_request,
)
from socionics_agent.interview.orchestrator import InterviewCoordinator

from tests.test_fact_interview import NARRATIVE


def _wait_until(predicate, *, timeout: float = 2.0, delay: float = 0.01) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(delay)
    return predicate()


class SleepingObservationExtractor:
    """4-line local fixture proving ``ObservationRunner.submit`` never blocks."""

    model_version = "sleeping-observation-extractor.v1"

    def __init__(self, delay: float) -> None:
        self.delay = delay

    def extract_observations(self, request):
        time.sleep(self.delay)
        return ()


class BuildObservationRequestTests(unittest.TestCase):
    def test_request_carries_fact_fields_and_source_texts(self) -> None:
        request = build_observation_request(
            situation="情境", actual_action="行动", decision_factors=["因素1", "因素2"],
            outcome="结果", source_texts=["原始用户文本"],
        )
        self.assertEqual(request["fact"], {
            "situation": "情境", "actual_action": "行动",
            "decision_factors": ["因素1", "因素2"], "outcome": "结果",
        })
        self.assertEqual(request["source_texts"], ["原始用户文本"])
        self.assertIn("output_schema", request)
        self.assertIn("contract", request)

    def test_missing_decision_factors_default_to_empty_list(self) -> None:
        request = build_observation_request(
            situation=None, actual_action=None, decision_factors=None, outcome=None, source_texts=(),
        )
        self.assertEqual(request["fact"]["decision_factors"], [])


class DeterministicObservationExtractorTests(unittest.TestCase):
    def test_returns_empty_tuple_without_fixtures(self) -> None:
        extractor = DeterministicObservationExtractor()
        self.assertEqual(extractor.extract_observations({}), ())

    def test_fixtures_are_consumed_in_order(self) -> None:
        first = (RawElementObservation("Ti", "acted_with", "unknown", "span1", 0.5),)
        second = (RawElementObservation("Te", "avoided", "unknown", "span2", 0.4),)
        extractor = DeterministicObservationExtractor([first, second])
        self.assertEqual(extractor.extract_observations({}), first)
        self.assertEqual(extractor.extract_observations({}), second)
        self.assertEqual(extractor.extract_observations({}), ())

    def test_function_takes_priority_over_fixtures(self) -> None:
        called = []

        def _function(request):
            called.append(request)
            return ()

        extractor = DeterministicObservationExtractor([("unused",)], function=_function)
        extractor.extract_observations({"n": 1})
        self.assertEqual(called, [{"n": 1}])


class ObservationRunnerTests(unittest.TestCase):
    def test_submit_never_blocks_even_with_a_slow_extractor(self) -> None:
        runner = ObservationRunner(SleepingObservationExtractor(5.0))
        self.addCleanup(runner.close)
        started = time.monotonic()
        runner.submit("confirmation-1", {})
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0)
        self.assertEqual(runner.poll(), ())

    def test_poll_drains_multiple_completed_confirmations_at_once(self) -> None:
        runner = ObservationRunner(DeterministicObservationExtractor(function=lambda request: ()))
        self.addCleanup(runner.close)
        runner.submit("confirmation-1", {})
        runner.submit("confirmation-2", {})
        results: dict = {}

        def _drain() -> bool:
            results.update(dict(runner.poll()))
            return len(results) >= 2

        self.assertTrue(_wait_until(_drain))
        self.assertEqual(set(results), {"confirmation-1", "confirmation-2"})
        self.assertEqual(runner.poll(), ())

    def test_poll_surfaces_an_exception_without_raising(self) -> None:
        def _raise(request):
            raise RuntimeError("boom")

        runner = ObservationRunner(DeterministicObservationExtractor(function=_raise))
        self.addCleanup(runner.close)
        runner.submit("confirmation-1", {})
        results: dict = {}
        self.assertTrue(_wait_until(lambda: bool(results.update(dict(runner.poll())) or results)))
        self.assertIsInstance(results["confirmation-1"], RuntimeError)

    def test_close_is_idempotent_and_prevents_further_submissions(self) -> None:
        runner = ObservationRunner(DeterministicObservationExtractor(function=lambda request: ()))
        runner.close()
        runner.close()
        runner.submit("confirmation-1", {})
        self.assertEqual(runner.poll(), ())


class _CountingObservationExtractor:
    model_version = "counting-observation-extractor.v1"

    def __init__(self) -> None:
        self.calls = 0

    def extract_observations(self, request):
        self.calls += 1
        return ()


def _drain_until_settled(coordinator: InterviewCoordinator, *, timeout: float = 2.0) -> None:
    _wait_until(
        lambda: (coordinator._drain_observation_runner(), not coordinator.state.pending_observation_ids)[1],
        timeout=timeout,
    )


class CoordinatorObservationIntegrationTests(unittest.TestCase):
    def test_background_observations_merge_into_the_ledger_by_confirmation_id(self) -> None:
        fixture_observations = (
            RawElementObservation("Ti", "acted_with", "situational_adaptation", "重新安排了工作", 0.9),
            RawElementObservation("Te", "acted_with", "cites_norms", "按时完成", 0.7),
            RawElementObservation("Fi", "avoided", "unknown", "项目截止日期提前", 0.6),
        )
        with TemporaryDirectory() as root:
            extractor = DeterministicObservationExtractor([fixture_observations])
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-merge", observation_extractor=extractor,
            )
            self.addCleanup(coordinator.close)
            coordinator.submit_narrative(NARRATIVE)
            confirmation_id = coordinator.state.confirmed_facts.active_facts()[0].confirmation_id
            self.assertIn(confirmation_id, coordinator.state.pending_observation_ids)
            _drain_until_settled(coordinator)
            self.assertEqual(coordinator.state.pending_observation_ids, ())
            observations = [
                item for item in coordinator.state.element_observations
                if item.confirmation_id == confirmation_id
            ]
            self.assertEqual({item.element for item in observations}, {"Ti", "Te", "Fi"})
            self.assertTrue(all(item.source_kind == "event_fact" for item in observations))
            audit_types = [event.event_type for event in coordinator.state.audit_events]
            self.assertIn("observations_recorded", audit_types)

    def test_non_verbatim_span_is_dropped_and_logged(self) -> None:
        fixture_observations = (
            RawElementObservation("Ti", "acted_with", "unknown", "完全不存在的文本片段", 0.5),
        )
        with TemporaryDirectory() as root:
            extractor = DeterministicObservationExtractor([fixture_observations])
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-nonverbatim", observation_extractor=extractor,
            )
            self.addCleanup(coordinator.close)
            coordinator.submit_narrative(NARRATIVE)
            confirmation_id = coordinator.state.confirmed_facts.active_facts()[0].confirmation_id
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                _drain_until_settled(coordinator)
            self.assertTrue(any("span_not_verbatim" in line for line in captured.output))
            observations = [
                item for item in coordinator.state.element_observations
                if item.confirmation_id == confirmation_id
            ]
            self.assertEqual(observations, [])

    def test_provider_failure_is_audited_and_silent(self) -> None:
        def _raise(request):
            raise RuntimeError("boom")

        with TemporaryDirectory() as root:
            extractor = DeterministicObservationExtractor(function=_raise)
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-failure", observation_extractor=extractor,
            )
            self.addCleanup(coordinator.close)
            result = coordinator.submit_narrative(NARRATIVE)
            self.assertNotEqual(result.response.kind, "error")
            _drain_until_settled(coordinator)
            self.assertEqual(coordinator.state.pending_observation_ids, ())
            audit_types = [event.event_type for event in coordinator.state.audit_events]
            self.assertIn("observations_failed", audit_types)
            # The fact itself is untouched by a failed background call.
            self.assertEqual(len(coordinator.state.confirmed_facts.active_facts()), 1)

    def test_observation_for_a_denied_fact_is_dropped_on_drain(self) -> None:
        """A fact withdrawn (denied via ``target_index``) between submit and drain.

        ``deny()``/``verify()`` never auto-drain (unlike ``submit_narrative``/
        ``handle_user_input``), so this reproduces the submit-then-withdraw-
        then-drain ordering deterministically without racing a background
        thread.
        """

        fixture_observations = (
            RawElementObservation("Ti", "acted_with", "situational_adaptation", "重新安排了工作", 0.9),
        )
        with TemporaryDirectory() as root:
            extractor = DeterministicObservationExtractor([fixture_observations])
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-denied-fact", observation_extractor=extractor,
            )
            self.addCleanup(coordinator.close)
            coordinator.submit_narrative(NARRATIVE)
            active = coordinator.state.confirmed_facts.active_facts()[0]
            confirmation_id = active.confirmation_id
            self.assertIn(confirmation_id, coordinator.state.pending_observation_ids)

            denial = coordinator.deny(active.candidate_id, response_turn_id=coordinator._new_turn_id("deny"))
            self.assertIsNone(denial.error_code)
            self.assertNotIn(
                confirmation_id,
                {fact.confirmation_id for fact in coordinator.state.confirmed_facts.active_facts()},
            )

            _drain_until_settled(coordinator)

            self.assertEqual(coordinator.state.pending_observation_ids, ())
            observations = [
                item for item in coordinator.state.element_observations
                if item.confirmation_id == confirmation_id
            ]
            self.assertEqual(observations, [])
            audit_types = [event.event_type for event in coordinator.state.audit_events]
            self.assertNotIn("observations_recorded", audit_types)
            self.assertNotIn("observations_failed", audit_types)

    def test_observation_for_a_superseded_fact_is_dropped_on_drain(self) -> None:
        """A fact superseded (corrected via ``target_index``) between submit and drain."""

        fixture_observations = (
            RawElementObservation("Ti", "acted_with", "situational_adaptation", "重新安排了工作", 0.9),
        )
        with TemporaryDirectory() as root:
            extractor = DeterministicObservationExtractor([fixture_observations])
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-superseded-fact", observation_extractor=extractor,
            )
            self.addCleanup(coordinator.close)
            coordinator.submit_narrative(NARRATIVE)
            active = coordinator.state.confirmed_facts.active_facts()[0]
            confirmation_id = active.confirmation_id
            self.assertIn(confirmation_id, coordinator.state.pending_observation_ids)

            correction = coordinator.correct(
                active.candidate_id, {"outcome": "改为推迟了"},
                response_turn_id=coordinator._new_turn_id("correct"),
            )
            self.assertIsNone(correction.error_code)
            self.assertIn(confirmation_id, coordinator.state.confirmed_facts.superseded_confirmation_ids)
            self.assertNotIn(
                confirmation_id,
                {fact.confirmation_id for fact in coordinator.state.confirmed_facts.active_facts()},
            )

            _drain_until_settled(coordinator)

            self.assertEqual(coordinator.state.pending_observation_ids, ())
            observations = [
                item for item in coordinator.state.element_observations
                if item.confirmation_id == confirmation_id
            ]
            self.assertEqual(observations, [])
            audit_types = [event.event_type for event in coordinator.state.audit_events]
            self.assertNotIn("observations_recorded", audit_types)
            self.assertNotIn("observations_failed", audit_types)

    def test_resume_resubmits_pending_observation_requests(self) -> None:
        with TemporaryDirectory() as root:
            first_extractor = _CountingObservationExtractor()
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-resume", observation_extractor=first_extractor,
            )
            coordinator.submit_narrative(NARRATIVE)
            self.assertTrue(_wait_until(lambda: first_extractor.calls >= 1))
            # Never drain: this simulates a crash between submit and poll,
            # leaving the confirmation id in ``pending_observation_ids``.
            self.assertEqual(len(coordinator.state.pending_observation_ids), 1)
            coordinator.close()

            second_extractor = _CountingObservationExtractor()
            resumed = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-resume", observation_extractor=second_extractor, resume=True,
            )
            self.addCleanup(resumed.close)
            self.assertTrue(_wait_until(lambda: second_extractor.calls >= 1))

    def test_turn_path_never_waits_on_a_slow_observation_extractor(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-latency",
                observation_extractor=SleepingObservationExtractor(5.0),
            )
            self.addCleanup(coordinator.close)
            started = time.monotonic()
            result = coordinator.submit_narrative(NARRATIVE)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 1.0)
            self.assertIsNone(result.error_code)

    def test_safe_summary_reports_pending_observation_count(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-pending-count",
                observation_extractor=SleepingObservationExtractor(5.0),
            )
            self.addCleanup(coordinator.close)
            coordinator.submit_narrative(NARRATIVE)
            self.assertEqual(coordinator.state.to_safe_dict()["pending_observations"], 1)

    def test_gate_opens_and_judge_submits_once_background_observations_complete_coverage(self) -> None:
        # Five events across three life domains satisfy min_events/min_domains;
        # each event's observations arrive only via the background extractor
        # (the fact payload itself carries none), covering all 8 elements.
        plan = (
            ("work", ("Ti", "Te")),
            ("relationships", ("Fi", "Fe")),
            ("health_body", ("Ni", "Ne")),
            ("money_things", ("Si", "Se")),
            ("plans_time", ()),
        )

        def _judge_response(request):
            observation_ids = [
                obs["observation_id"]
                for info in request["element_profile"].values()
                for obs in info["observations"]
            ]
            obs_id = observation_ids[0]
            return {
                "top3": [{"type": "ILI", "score": 0.8}, {"type": "LII", "score": 0.5}, {"type": "EIE", "score": 0.2}],
                "pairwise": [
                    {"a": "ILI", "b": "LII", "distinguishing_element": "Ni",
                     "contrast": _contrast("ILI", "LII", "Ni"), "evidence_observation_ids": [obs_id]},
                    {"a": "LII", "b": "EIE", "distinguishing_element": "Ni",
                     "contrast": _contrast("LII", "EIE", "Ni"), "evidence_observation_ids": [obs_id]},
                ],
                "confidence": 0.6, "undecided_between": None,
                "cited_observation_ids": [obs_id], "notes_zh": "示例判断",
            }

        fact_provider = DeterministicFactProvider()
        with TemporaryDirectory() as root:
            observation_fixtures = [
                tuple(
                    RawElementObservation(element, "acted_with", "situational_adaptation", f"证据{index}{element}", 0.8)
                    for element in elements
                )
                for index, (_life_domain, elements) in enumerate(plan, start=1)
            ]
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-gate-judge",
                extractor=DeterministicFactExtractor(fact_provider),
                observation_extractor=DeterministicObservationExtractor(observation_fixtures),
                judge=DeterministicJudge(function=_judge_response),
            )
            self.addCleanup(coordinator.close)
            for index, (life_domain, elements) in enumerate(plan, start=1):
                turn_id = f"turn-{index}"
                spans = "，".join(f"证据{index}{element}" for element in elements) or f"没有新的元素证据{index}"
                payload = _event_payload(coordinator.state.conversation_id, turn_id, index, life_domain=life_domain)
                fact_provider.responses.append(payload)
                result = coordinator.submit_narrative(f"{spans}。", turn_id=turn_id)
                self.assertIsNone(result.error_code)
                _drain_until_settled(coordinator)
            self.assertTrue(result.state.to_safe_dict()["sufficiency_gate"]["open"])
            # The judge only runs off the turn path; poll its runner directly
            # (mirrors ``_drain_until_settled``) until a result lands.
            self.assertTrue(_wait_until(
                lambda: (coordinator._drain_judge_runner(), len(coordinator.state.judgements) >= 1)[1]
            ))
            final = coordinator.submit_narrative("没有新的补充。", turn_id="turn-followup")
            self.assertIn(
                "judgement_recorded",
                [event.event_type for event in final.state.audit_events],
            )


def _contrast(type_a: str, type_b: str, element: str) -> dict[str, str]:
    from socionics_agent import model_a

    return {"pos_a": model_a.position_of(type_a, element), "pos_b": model_a.position_of(type_b, element)}


def _event_payload(conversation_id: str, turn_id: str, index: int, *, life_domain: str) -> dict:
    return {
        "schema_version": FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION,
        "conversation_id": conversation_id,
        "extraction_version": "fixture.v1",
        "candidates": [{
            "candidate_id": f"cand-{index}",
            "candidate_kind": "event_fact",
            "fact": {
                "event_id": f"event-{index}",
                "situation": f"情境{index}",
                "actual_action": f"行动{index}",
                "decision_factors": ["因素"],
                "outcome": f"结果{index}",
                "source_turns": [turn_id],
                "conversation_id": conversation_id,
                "verification_status": "candidate",
                "alternative_explanations": [],
                "counterevidence": [],
                "evidence_grade": "ungraded",
                "raw_narrative": None,
            },
            "missing_fields": [],
            "conflict_hints": [],
            "field_confidence": [],
            "confirmation_questions": [],
            "extraction_confidence": 0.9,
            "auxiliary_signals": None,
            "life_domain": life_domain,
            "element_observations": [],
        }],
        "auxiliary_signals": None,
    }


if __name__ == "__main__":
    unittest.main()
