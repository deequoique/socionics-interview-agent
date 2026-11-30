"""Coordinator-level integration: deferred judge, convergence, probe planner.

See ``.trellis/tasks/09-19-deferred-judge-planner/prd.md`` acceptance criteria
and ``implement.md``'s test-list mapping.
"""

from __future__ import annotations

from dataclasses import replace
from io import StringIO
import os
from tempfile import TemporaryDirectory
import threading
import time
from typing import Any
import unittest
from unittest.mock import patch

from socionics_agent import model_a
from socionics_agent.cli import main as cli_main
from socionics_agent.facts import RawElementObservation
from socionics_agent.interview.extractor import (
    DeterministicFactExtractor,
    DeterministicFactProvider,
    FACT_EXTRACTION_OUTPUT_SCHEMA_VERSION,
)
from socionics_agent.interview.judge import DeterministicJudge
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.progress import OutstandingProbe

from tests.probe_bank_fixtures import contrast_probe_for_pair, full_coverage_bank
from tests.test_observation_extractor import _wait_until

TOP1, TOP2, TOP3 = "ILI", "LII", "EIE"
CONTRAST_ELEMENT, CONTRAST_POS_A, CONTRAST_POS_B = model_a.contrast(TOP1, TOP2)[0]


def _pairwise_note(a: str, b: str, obs_id: str) -> dict:
    element, pos_a, pos_b = model_a.contrast(a, b)[0]
    return {
        "a": a, "b": b, "distinguishing_element": element,
        "contrast": {"pos_a": pos_a, "pos_b": pos_b},
        "evidence_observation_ids": [obs_id],
    }


def _judge_response(request, *, top1_score=0.8, top2_score=0.5):
    observation_ids = [
        obs["observation_id"]
        for info in request["element_profile"].values()
        for obs in info["observations"]
    ]
    obs_id = observation_ids[0] if observation_ids else "no-observation"
    return {
        "top3": [{"type": TOP1, "score": top1_score}, {"type": TOP2, "score": top2_score},
                 {"type": TOP3, "score": 0.2}],
        "pairwise": [_pairwise_note(TOP1, TOP2, obs_id), _pairwise_note(TOP2, TOP3, obs_id)],
        "confidence": 0.6,
        "undecided_between": None,
        "cited_observation_ids": [obs_id],
        "notes_zh": "示例判断",
    }


# element -> life_domain groups that together cover all 8 elements across >=3
# domains by the 5th event (min_events=5, min_domains=3).
_EVENT_PLAN = (
    ("work", ("Ti", "Te")),
    ("relationships", ("Fi", "Fe")),
    ("health_body", ("Ni", "Ne")),
    ("money_things", ("Si", "Se")),
    ("plans_time", ()),
)


def _event_payload(conversation_id: str, turn_id: str, index: int, *, life_domain: str, elements: tuple[str, ...]):
    observations = [
        {
            "element": element, "attitude": "acted_with", "dimension_marker": "situational_adaptation",
            "evidence_span": f"证据{index}{element}", "confidence": 0.8,
        }
        for element in elements
    ]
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
            "element_observations": observations,
        }],
        "auxiliary_signals": None,
    }


def _event_text(index: int, elements: tuple[str, ...]) -> str:
    spans = "，".join(f"证据{index}{element}" for element in elements) or f"没有新的元素证据{index}"
    return f"{spans}。"


class _EventDriver:
    """Feeds one deterministic complete-event payload per ``submit`` call."""

    def __init__(self, coordinator: InterviewCoordinator) -> None:
        self.coordinator = coordinator
        self.index = 0

    def submit(self, *, life_domain: str, elements: tuple[str, ...] = ()):
        self.index += 1
        turn_id = f"turn-{self.index}"
        payload = _event_payload(self.coordinator.state.conversation_id, turn_id, self.index,
                                  life_domain=life_domain, elements=elements)
        self.coordinator.extractor.provider.responses.append(payload)
        return self.coordinator.submit_narrative(_event_text(self.index, elements), turn_id=turn_id)

    def submit_plan(self, plan=_EVENT_PLAN):
        result = None
        for life_domain, elements in plan:
            result = self.submit(life_domain=life_domain, elements=elements)
        return result


def _coordinator(root: str, *, judge=None, extra_contrasts=None, **kwargs) -> InterviewCoordinator:
    bank = full_coverage_bank(extra_contrasts=extra_contrasts or [contrast_probe_for_pair(TOP1, TOP2)])
    return InterviewCoordinator(
        extractor=DeterministicFactExtractor(DeterministicFactProvider()),
        judge=judge if judge is not None else DeterministicJudge(function=_judge_response),
        probe_bank=bank,
        checkpoint_dir=root,
        **kwargs,
    )


def _audit_types(state) -> list[str]:
    return [event.event_type for event in state.audit_events]


class GateAndPlannerTests(unittest.TestCase):
    def test_no_judge_before_gate_open_one_call_when_open_then_contrast_probe(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="gate-planner")
            driver = _EventDriver(coordinator)

            for life_domain, elements in _EVENT_PLAN[:4]:
                result = driver.submit(life_domain=life_domain, elements=elements)
                self.assertIsNone(result.error_code)
                self.assertNotIn("judgement_recorded", _audit_types(result.state))
                self.assertNotIn("judgement_failed", _audit_types(result.state))

            fifth = driver.submit(life_domain=_EVENT_PLAN[4][0], elements=_EVENT_PLAN[4][1])
            self.assertIsNone(fifth.error_code)
            # The gate opens on the 5th event's own turn; the judge runs off
            # the turn path, so its result is not visible on this same turn.
            self.assertNotIn("judgement_recorded", _audit_types(fifth.state))
            self.assertTrue(fifth.state.to_safe_dict()["sufficiency_gate"]["open"])

            sixth = driver.submit(life_domain="other", elements=())
            self.assertIsNone(sixth.error_code)
            self.assertEqual(_audit_types(sixth.state).count("judgement_recorded"), 1)
            self.assertEqual(len(sixth.state.judgements), 1)
            self.assertEqual(sixth.response.kind, "question")
            probe_item = next(item for item in coordinator._get_probe_bank().items if item.item_id == "contrast_top2")
            self.assertEqual(sixth.response.text, probe_item.prompt_zh)
            self.assertIsNotNone(sixth.state.progress.outstanding_probe)
            self.assertEqual(sixth.state.progress.outstanding_probe.item_id, "contrast_top2")

    def test_element_probe_is_not_offered_before_min_events_even_if_an_element_is_uncovered(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="probe-too-early")
            driver = _EventDriver(coordinator)
            # Only 2 events, one element each: min_events(5)/min_domains(3)
            # are both unmet, and 6 of 8 elements remain uncovered. The
            # planner must not jump into a probe bank question this early
            # (defect 3) -- it asks the generic forward question instead.
            first = driver.submit(life_domain="work", elements=("Ti",))
            second = driver.submit(life_domain="relationships", elements=("Fe",))
            for result in (first, second):
                self.assertIsNone(result.error_code)
                self.assertIsNone(result.state.progress.outstanding_probe)
                self.assertEqual(result.response.kind, "question")

    def test_element_probe_is_offered_once_min_events_and_domains_are_met(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="probe-on-time")
            driver = _EventDriver(coordinator)
            # 5 events across 3 domains (min_events/min_domains satisfied),
            # but only 6 of 8 elements ever mentioned: Si/Se stay uncovered,
            # so the gate's only remaining reason is "element:*" and an
            # element probe becomes due.
            plan = (
                ("work", ("Ti", "Te")),
                ("relationships", ("Fi", "Fe")),
                ("health_body", ("Ni", "Ne")),
                ("work", ()),
                ("relationships", ()),
            )
            result = None
            for life_domain, elements in plan:
                result = driver.submit(life_domain=life_domain, elements=elements)
            self.assertIsNone(result.error_code)
            gate = result.state.to_safe_dict()["sufficiency_gate"]
            self.assertFalse(gate["open"])
            self.assertTrue(all(reason.startswith("element:") for reason in gate["missing"]))
            self.assertIsNotNone(result.state.progress.outstanding_probe)
            self.assertIn(result.state.progress.outstanding_probe.element, {"Si", "Se"})

    def test_judge_submit_and_poll_stages_are_measured(self) -> None:
        # Defect 8: latency attribution needs measured("judge_submit")/
        # measured("judge_poll") spans around the background judge's
        # submission and its non-blocking poll.
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="judge-measured")
            driver = _EventDriver(coordinator)
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
                for life_domain, elements in _EVENT_PLAN:
                    driver.submit(life_domain=life_domain, elements=elements)
                driver.submit(life_domain="other", elements=())
            self.assertTrue(any("stage=judge_submit" in line for line in logs.output))
            self.assertTrue(any("stage=judge_poll" in line for line in logs.output))

    def test_turn_path_never_waits_on_a_sleeping_judge(self) -> None:
        class _SleepingJudge:
            model_version = "sleeping.v1"

            def infer(self, request):
                time.sleep(5.0)
                return _judge_response(request)

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, judge=_SleepingJudge(), run_id="sleeping-judge")
            self.addCleanup(coordinator.close)
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            started = time.monotonic()
            result = driver.submit(life_domain="other", elements=())
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 1.0)
            self.assertIsNone(result.error_code)

    def test_two_asked_ti_probes_close_the_element_ti_gap_without_a_clear_observation(self) -> None:
        """Defect fix: the safe summary's gate must count probes actually asked.

        ``InterviewState`` has no probe-bank access, so the coordinator now
        persists ``asked_probe_elements`` on every probe it asks and
        ``to_safe_dict()`` feeds it straight to the gate -- no more relying
        on ``ElementStats.probe_count`` (reflective observations), which is
        what let ``element:Ti`` linger in the safe summary even after two
        real Ti probes were asked and the planner already moved on.
        """

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="probe-two-ti")
            driver = _EventDriver(coordinator)
            # 5 events across 3 domains (min_events/min_domains satisfied);
            # every element except Ti is clearly observed, so the gate's
            # only remaining reason is "element:Ti" and an element probe for
            # Ti becomes due.
            plan = (
                ("work", ("Te",)),
                ("relationships", ("Fi", "Fe")),
                ("health_body", ("Ni", "Ne")),
                ("money_things", ("Si", "Se")),
                ("plans_time", ()),
            )
            result = None
            for life_domain, elements in plan:
                result = driver.submit(life_domain=life_domain, elements=elements)
            self.assertIsNone(result.error_code)
            gate = result.state.to_safe_dict()["sufficiency_gate"]
            self.assertIn("element:Ti", gate["missing"])
            self.assertEqual(result.state.progress.outstanding_probe.element, "Ti")
            first_probe_id = result.state.progress.outstanding_probe.item_id
            self.assertEqual(result.state.asked_probe_elements.get("Ti"), 1)

            # Leave the first Ti probe unanswered (no Ti markers in this
            # turn's event); the one-shot rule means the planner offers the
            # bank's other Ti probe next, not the same item again.
            result = driver.submit(life_domain="plans_time", elements=())
            second_probe = result.state.progress.outstanding_probe
            self.assertIsNotNone(second_probe)
            self.assertEqual(second_probe.element, "Ti")
            self.assertNotEqual(second_probe.item_id, first_probe_id)
            self.assertEqual(result.state.asked_probe_elements.get("Ti"), 2)

            # A further turn's safe summary no longer lists Ti as missing,
            # even though no clear Ti observation was ever recorded.
            third = driver.submit(life_domain="plans_time", elements=())
            gate_after = third.state.to_safe_dict()["sufficiency_gate"]
            self.assertNotIn("element:Ti", gate_after["missing"])

    def test_old_checkpoint_without_asked_probe_elements_falls_back_to_the_probe_bank(self) -> None:
        """A checkpoint written before ``asked_probe_elements`` existed.

        ``asked_probe_elements`` defaults to ``{}`` on load while
        ``progress.asked_probe_ids`` is still populated; the coordinator's
        ``_asked_probe_counts`` must fall back to resolving those ids
        through the probe bank rather than reporting no coverage at all.
        """

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="probe-legacy-fallback")
            legacy_state = replace(
                coordinator.state,
                progress=replace(coordinator.state.progress, asked_probe_ids=("elem_Ti_1", "elem_Ti_2")),
            )
            self.assertEqual(dict(legacy_state.asked_probe_elements), {})
            self.assertEqual(coordinator._asked_probe_counts(legacy_state), {"Ti": 2})


class JudgeFailureTests(unittest.TestCase):
    def test_judgement_failed_audit_reply_stays_a_question_and_retries_next_trigger(self) -> None:
        calls = {"n": 0}

        def _flaky(request):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("judge unavailable")
            return _judge_response(request)

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, judge=DeterministicJudge(function=_flaky), run_id="judge-failure")
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)

            after_failure = driver.submit(life_domain="other", elements=())
            self.assertIsNone(after_failure.error_code)
            self.assertNotEqual(after_failure.response.kind, "error")
            self.assertEqual(after_failure.response.kind, "question")
            self.assertIn("judgement_failed", _audit_types(after_failure.state))
            self.assertEqual(after_failure.state.judgements, ())
            # Live finding fix: a provider-error judgement_failed audit event
            # must carry a safe detail (the failing exception's class name)
            # so the failure mode can be told apart after the fact.
            failed_event = next(
                event for event in after_failure.state.audit_events if event.event_type == "judgement_failed"
            )
            self.assertEqual(failed_event.detail, "RuntimeError")

            after_retry_submitted = driver.submit(life_domain="other", elements=())
            self.assertIsNone(after_retry_submitted.error_code)

            drained = driver.submit(life_domain="other", elements=())
            self.assertIsNone(drained.error_code)
            self.assertIn("judgement_recorded", _audit_types(drained.state))
            # The retry's successful judgement makes ``last_judgement`` non-null for
            # the very next event; TOP1/TOP2 (ILI/LII) is a mirror pair whose Fe
            # observation (from ``_EVENT_PLAN``) already satisfies the sufficiency
            # gate's top2_contrast clause (defect fix: this used to be
            # unsatisfiable for mirror/extinguishment top-2s), so the gate reopens
            # and a second judgement is submitted and drained by this same turn.
            self.assertEqual(len(drained.state.judgements), 2)

    def test_a_schema_validation_failure_records_a_named_safe_detail(self) -> None:
        """Live finding fix: a ``_validate_judgement`` rejection must carry a
        ``detail`` naming the failing rule so a live rejection can be
        diagnosed, not just a bare ``error_code=judgement_invalid``."""

        def _wrong_first_pair(request):
            return {
                "top3": [{"type": TOP1, "score": 0.8}, {"type": TOP2, "score": 0.5},
                         {"type": TOP3, "score": 0.2}],
                # First entry compares top1/top3 instead of the required top1/top2.
                "pairwise": [_pairwise_note(TOP1, TOP3, "obs-x"), _pairwise_note(TOP2, TOP3, "obs-x")],
                "confidence": 0.6,
                "undecided_between": None,
                "cited_observation_ids": ["obs-x"],
                "notes_zh": "示例判断",
            }

        with TemporaryDirectory() as root:
            coordinator = _coordinator(
                root, judge=DeterministicJudge(function=_wrong_first_pair), run_id="judge-validation-detail",
            )
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            result = driver.submit(life_domain="other", elements=())
            self.assertIn("judgement_failed", _audit_types(result.state))
            failed_event = next(
                event for event in result.state.audit_events if event.event_type == "judgement_failed"
            )
            self.assertIsNotNone(failed_event.detail)
            self.assertIn("ValidationError", failed_event.detail)
            self.assertIn("top1/top2", failed_event.detail)


class JudgeCitationDriftTests(unittest.TestCase):
    """Live finding fix: citations must validate against the observation ids
    that were live *when the judge request was built*, not whatever is live
    once the background result actually drains one or more turns later."""

    def test_citation_withdrawn_between_submit_and_drain_is_pruned_not_rejected(self) -> None:
        release = threading.Event()
        captured: dict[str, Any] = {}

        class _GatedJudge:
            model_version = "gated.v1"

            def infer(self, request):
                release.wait(timeout=5.0)
                stale_id, keep_id = captured["obs_ids"]
                return {
                    "top3": [{"type": TOP1, "score": 0.8}, {"type": TOP2, "score": 0.5},
                             {"type": TOP3, "score": 0.2}],
                    "pairwise": [
                        _pairwise_note(TOP1, TOP2, keep_id),
                        _pairwise_note(TOP2, TOP3, keep_id),
                    ],
                    "confidence": 0.6,
                    "undecided_between": None,
                    "cited_observation_ids": [stale_id, keep_id],
                    "notes_zh": "示例判断",
                }

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, judge=_GatedJudge(), run_id="citation-drift")
            self.addCleanup(coordinator.close)
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            self.assertIsNotNone(coordinator.state.pending_judge_trigger)

            def _future_in_flight() -> bool:
                future = coordinator._judge_runner._future
                return future is not None and not future.done()

            self.assertTrue(_wait_until(_future_in_flight))

            by_confirmation: dict[str, list] = {}
            for obs in coordinator.state.element_observations:
                by_confirmation.setdefault(obs.confirmation_id, []).append(obs)
            confirmation_ids = list(by_confirmation)
            self.assertGreaterEqual(len(confirmation_ids), 2)
            stale_confirmation_id, keep_confirmation_id = confirmation_ids[0], confirmation_ids[1]
            stale_obs_id = by_confirmation[stale_confirmation_id][0].observation_id
            keep_obs_id = by_confirmation[keep_confirmation_id][0].observation_id
            captured["obs_ids"] = (stale_obs_id, keep_obs_id)

            # Withdraw the fact backing ``stale_obs_id`` while the judge is
            # still computing (through the explicit programmatic ``deny``
            # API, so the ledger's verification history stays derivable):
            # it was live at request-build time (the judge validly cited
            # it), but must no longer be live by drain time.
            candidate_id = next(
                fact.candidate_id for fact in coordinator.state.confirmed_facts.all_facts()
                if fact.confirmation_id == stale_confirmation_id
            )
            deny_result = coordinator.deny(candidate_id, response_turn_id="deny-stale-candidate")
            self.assertIsNone(deny_result.error_code)

            release.set()
            self.assertTrue(_wait_until(lambda: coordinator._judge_runner._future.done()))
            coordinator._drain_judge_runner()

            self.assertIn("judgement_recorded", _audit_types(coordinator.state))
            self.assertNotIn("judgement_failed", _audit_types(coordinator.state))
            judgement = coordinator.state.judgements[-1]
            self.assertNotIn(stale_obs_id, judgement.cited_observation_ids)
            self.assertIn(keep_obs_id, judgement.cited_observation_ids)
            for note in judgement.pairwise:
                self.assertNotIn(stale_obs_id, note.evidence_observation_ids)


class MirrorTopTwoSecondJudgementTests(unittest.TestCase):
    """Defect fix acceptance: a mirror top-2 (TOP1/TOP2 = ILI/LII) has identical
    strong/weak position sets, so the old ``top2_contrast`` clause could never
    reopen the gate for a second judgement. Fe/Fi/Ne (``model_a.contrast``'s
    top-3 for this pair) are covered here only via asked-but-unanswered
    element probes -- never a live observation -- so a second judge submit,
    and eventual convergence, can only happen once the coordinator actually
    asks a contrast probe for the top contrast key.
    """

    def test_second_judgement_after_a_contrast_probe_reaches_concluded(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="mirror-second-judgement")
            driver = _EventDriver(coordinator)

            # Covers Ti/Te/Ni/Si/Se (5 of 8 elements) across 4 domains/5
            # events; Fi/Fe/Ne stay unobserved.
            base_plan = (
                ("work", ("Ti", "Te")),
                ("health_body", ("Ni",)),
                ("money_things", ("Si", "Se")),
                ("plans_time", ()),
                ("plans_time", ()),
            )
            for life_domain, elements in base_plan:
                driver.submit(life_domain=life_domain, elements=elements)

            # Six empty-element turns: each asks (and leaves unanswered) the
            # next due element probe. Fi/Fe/Ne each need two asks apiece to
            # satisfy elements_covered via asked-probe-count alone (never a
            # clear attitude/dimension observation), which is what makes the
            # first judgement's top2_contrast clause unable to rely on
            # clause (a). The final ask both closes elements_covered and
            # (once the first judgement drains) surfaces the bank's
            # ``contrast_top2`` item as the only thing left to offer.
            result = None
            for _ in range(6):
                result = driver.submit(life_domain="other", elements=())

            self.assertEqual(len(result.state.judgements), 1)
            self.assertIsNotNone(result.state.progress.outstanding_probe)
            self.assertEqual(result.state.progress.outstanding_probe.item_id, "contrast_top2")
            self.assertIn("Fe:vulnerable_vs_suggestive", result.state.asked_contrast_keys)
            # Asking (not yet answering) the contrast probe already reopens
            # the gate's top2_contrast clause for the *next* check.
            gate = result.state.to_safe_dict()["sufficiency_gate"]
            self.assertTrue(gate["open"])

            finished = coordinator.handle_user_input(":finish")
            self.assertIsNone(finished.error_code)
            closed = coordinator.handle_user_input("是的")
            self.assertIsNone(closed.error_code)
            self.assertEqual(closed.state.status, "completed")
            final_report = closed.state.to_safe_dict()["final_report"]
            self.assertEqual(final_report["judgement_count"], 2)
            self.assertEqual(final_report["outcome"], "concluded")
            self.assertEqual(final_report["type_code"], TOP1)


class ConvergenceFinalReportTests(unittest.TestCase):
    def test_twelve_events_without_conclusion_report_undecided(self) -> None:
        def _narrow_margin(request):
            return _judge_response(request, top1_score=0.55, top2_score=0.5)

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, judge=DeterministicJudge(function=_narrow_margin), run_id="max-events")
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            for _ in range(7):
                driver.submit(life_domain="other", elements=())

            finished = coordinator.handle_user_input(":finish")
            self.assertIsNone(finished.error_code)
            closed = coordinator.handle_user_input("是的")
            self.assertEqual(closed.state.status, "completed")
            final_report = closed.state.to_safe_dict()["final_report"]
            self.assertIsNotNone(final_report)
            self.assertEqual(final_report["outcome"], "undecided")


class ProbeAnsweredTests(unittest.TestCase):
    def test_situational_probe_answered_by_a_real_event(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="probe-answered-event")
            coordinator.start()
            outstanding = OutstandingProbe(
                item_id="elem_Ti_1", element="Ti", prompt_style="situational_open",
                asked_turn_id="probe-turn-1",
            )
            state = replace(coordinator.state, progress=replace(
                coordinator.state.progress, outstanding_probe=outstanding, asked_probe_ids=("elem_Ti_1",),
            ))
            coordinator._commit(state, coordinator._verifier)

            payload = _event_payload(coordinator.state.conversation_id, "turn-answer", 1,
                                      life_domain="work", elements=("Ti",))
            coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
            result = coordinator.submit_narrative(_event_text(1, ("Ti",)), turn_id="turn-answer")

            self.assertIsNone(result.error_code)
            self.assertIn("elem_Ti_1", result.state.progress.answered_probe_ids)
            # The gate is still closed on min_events/min_domains (only 1 of 5
            # events): the planner does not jump into another probe bank
            # question this early (defect 3) -- it asks the generic forward
            # question instead, exactly like an ordinary accepted event.
            self.assertIsNone(result.state.progress.outstanding_probe)
            self.assertEqual(result.response.kind, "question")

    def test_reflective_probe_answered_yields_a_weighted_observation_never_an_event_fact(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="probe-answered-reflective")
            coordinator.start()
            outstanding = OutstandingProbe(
                item_id="elem_Fe_1", element="Fe", prompt_style="reflective_open",
                asked_turn_id="probe-turn-1",
            )
            state = replace(coordinator.state, progress=replace(coordinator.state.progress,
                                                                  outstanding_probe=outstanding))
            coordinator._commit(state, coordinator._verifier)

            reflective_text = "跟你解释一下，我平时都是自己拿主意，很少去问别人的看法。"
            raw = RawElementObservation(
                element="Fe", attitude="acted_with", dimension_marker="precedent_only",
                evidence_span="我平时都是自己拿主意", confidence=0.8,
            )
            coordinator.extractor = DeterministicFactExtractor(reflection_responses=[(raw,)])
            before_facts = coordinator.confirmed_facts.active_facts()

            result = coordinator.handle_user_input(reflective_text)

            self.assertIsNone(result.error_code)
            self.assertEqual(result.state.confirmed_facts.active_facts(), before_facts)
            self.assertIsNone(result.state.progress.outstanding_probe)
            self.assertIn("elem_Fe_1", result.state.progress.answered_probe_ids)
            reflective = [o for o in result.state.element_observations if o.source_kind == "reflective_probe"]
            self.assertEqual(len(reflective), 1)
            self.assertEqual(reflective[0].confidence, 0.4)
            self.assertIsNone(reflective[0].confirmation_id)
            self.assertEqual(reflective[0].probe_item_id, "elem_Fe_1")

            # Round-trips through the private store (restore validation).
            restored = coordinator.store.load()
            restored_reflective = [o for o in restored.element_observations if o.source_kind == "reflective_probe"]
            self.assertEqual(len(restored_reflective), 1)

    def test_unanswered_probe_is_cleared_without_credit(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="probe-unanswered")
            coordinator.start()
            outstanding = OutstandingProbe(
                item_id="elem_Ti_1", element="Ti", prompt_style="situational_open",
                asked_turn_id="probe-turn-1",
            )
            state = replace(coordinator.state, progress=replace(
                coordinator.state.progress, outstanding_probe=outstanding, asked_probe_ids=("elem_Ti_1",),
            ))
            coordinator._commit(state, coordinator._verifier)

            result = coordinator.handle_user_input("解释一下这是什么意思")

            self.assertIsNone(result.error_code)
            self.assertIsNone(result.state.progress.outstanding_probe)
            self.assertNotIn("elem_Ti_1", result.state.progress.answered_probe_ids)
            self.assertIn("elem_Ti_1", result.state.progress.asked_probe_ids)


class ResumeResubmitsPendingTriggerTests(unittest.TestCase):
    def test_resume_resubmits_a_pending_trigger(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, run_id="resume-resubmit")
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            self.assertIsNotNone(coordinator.state.pending_judge_trigger)

            calls = []

            def _counting(request):
                calls.append(request)
                return _judge_response(request)

            resumed_bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair(TOP1, TOP2)])
            resumed = InterviewCoordinator.resume(
                checkpoint_dir=root, run_id="resume-resubmit",
                extractor=DeterministicFactExtractor(DeterministicFactProvider()),
                judge=DeterministicJudge(function=_counting),
                probe_bank=resumed_bank,
            )
            self.addCleanup(resumed.close)
            deadline = time.monotonic() + 2.0
            while not calls and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(calls, "resume must re-submit the persisted pending judge trigger")


class RapidProfileChangeNeverStarvesTheJudgeTests(unittest.TestCase):
    """Live defect (fifth smoke): the gate opened, ``judge_submit`` fired
    repeatedly within ~1.5 minutes as background observations kept moving
    the profile digest, and NO judgement was ever recorded --
    ``JudgeRunner.submit`` abandoned each running future for the newest one,
    so the judge was starved forever. A slow-but-finite judge plus several
    profile-changing turns fired right on top of it must still eventually
    land a judgement.
    """

    def test_rapid_profile_changes_across_three_turns_produce_a_recorded_judgement(self) -> None:
        class _SlowJudge:
            model_version = "slow-judge.v1"

            def infer(self, request):
                time.sleep(0.15)
                return _judge_response(request)

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, judge=_SlowJudge(), run_id="rapid-profile-change")
            self.addCleanup(coordinator.close)
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            self.assertIsNotNone(coordinator.state.pending_judge_trigger)
            self.assertEqual(coordinator.state.judgements, ())

            # Three more turns in immediate succession, each changing the
            # profile digest well before the 0.15s slow judge call for the
            # first trigger could plausibly have completed.
            for _ in range(3):
                driver.submit(life_domain="other", elements=("Ti",))

            deadline = time.monotonic() + 5.0
            result = None
            while time.monotonic() < deadline:
                result = driver.submit(life_domain="other", elements=())
                if result.state.judgements:
                    break
                time.sleep(0.05)
            self.assertTrue(result.state.judgements, "the judge must eventually be given a chance to run")


class SafeSummaryJudgeInFlightTests(unittest.TestCase):
    def test_safe_summary_reports_judge_in_flight(self) -> None:
        class _SleepingJudge:
            model_version = "sleeping-safe-summary.v1"

            def infer(self, request):
                time.sleep(0.3)
                return _judge_response(request)

        with TemporaryDirectory() as root:
            coordinator = _coordinator(root, judge=_SleepingJudge(), run_id="judge-in-flight-summary")
            self.addCleanup(coordinator.close)
            self.assertFalse(coordinator.safe_summary()["judge_in_flight"])
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            self.assertTrue(coordinator.safe_summary()["judge_in_flight"])


class FinishWaitForJudgeTests(unittest.TestCase):
    """PRD amendment: a bounded wait at finish/final-review-close so a
    judgement that was ready to run (in flight or wanted) is not lost to a
    single non-blocking poll right when the interview is ending.
    """

    def _driven_coordinator(self, root: str, judge: Any, run_id: str) -> InterviewCoordinator:
        coordinator = _coordinator(root, judge=judge, run_id=run_id)
        driver = _EventDriver(coordinator)
        for life_domain, elements in _EVENT_PLAN:
            driver.submit(life_domain=life_domain, elements=elements)
        self.assertIsNotNone(coordinator.state.pending_judge_trigger)
        self.assertEqual(coordinator.state.judgements, ())
        return coordinator

    def test_finish_waits_for_a_slow_judge_and_records_it_before_closing(self) -> None:
        class _SleepingJudge:
            model_version = "sleeping-finish-ok.v1"

            def infer(self, request):
                time.sleep(0.5)
                return _judge_response(request)

        with TemporaryDirectory() as root, patch.dict(os.environ, {"SOCIONICS_JUDGE_FINISH_WAIT_SECONDS": "2"}):
            coordinator = self._driven_coordinator(root, _SleepingJudge(), "finish-wait-ok")
            self.addCleanup(coordinator.close)

            started = time.monotonic()
            reviewed = coordinator.handle_user_input("差不多了")
            self.assertEqual(reviewed.status, "awaiting_final_review")
            closed = coordinator.handle_user_input("对")
            elapsed = time.monotonic() - started

            self.assertGreaterEqual(elapsed, 0.4)
            self.assertEqual(closed.status, "completed")
            self.assertEqual(len(closed.state.judgements), 1)
            self.assertIsNone(closed.state.pending_judge_trigger)
            self.assertIn("judgement_recorded", _audit_types(closed.state))

    def test_finish_wait_times_out_and_leaves_the_pending_trigger_set(self) -> None:
        class _VerySlowJudge:
            model_version = "sleeping-finish-timeout.v1"

            def infer(self, request):
                time.sleep(5.0)
                return _judge_response(request)

        with TemporaryDirectory() as root, patch.dict(os.environ, {"SOCIONICS_JUDGE_FINISH_WAIT_SECONDS": "0.3"}):
            coordinator = self._driven_coordinator(root, _VerySlowJudge(), "finish-wait-timeout")
            self.addCleanup(coordinator.close)

            coordinator.handle_user_input("差不多了")
            closed = coordinator.handle_user_input("对")

            self.assertEqual(closed.status, "completed")
            self.assertEqual(closed.state.judgements, ())
            self.assertIsNotNone(closed.state.pending_judge_trigger)
            summary = coordinator.safe_summary()
            self.assertEqual(summary["final_report"]["outcome"], "undecided")


class RevealTypeCliTests(unittest.TestCase):
    def _run(self, root: str, *, reveal_type: bool, stdin_text: str):
        args = ["interview", "--run-id", "reveal-cli"]
        env = {
            "SOCIONICS_INTERVIEW_ADAPTER": "fake",
            "SOCIONICS_CHECKPOINT_DIR": root,
            "SOCIONICS_REVEAL_TYPE": "1" if reveal_type else "0",
        }
        with patch.dict(os.environ, env), patch(
            "builtins.input", side_effect=stdin_text.splitlines() + [":quit"]
        ):
            stdout, stderr = StringIO(), StringIO()
            with patch("sys.stdout", stdout), patch("sys.stderr", stderr):
                cli_main(args)
        return stdout.getvalue(), stderr.getvalue()

    def test_reveal_type_only_prints_the_extra_line_when_requested(self) -> None:
        with TemporaryDirectory() as root_without:
            _out, stderr_without = self._run(root_without, reveal_type=False, stdin_text=":finish\n是的")
        with TemporaryDirectory() as root_with:
            _out, stderr_with = self._run(root_with, reveal_type=True, stdin_text=":finish\n是的")
        self.assertNotIn("[类型]", stderr_without)
        self.assertNotIn("[未定]", stderr_without)
        self.assertTrue("[类型]" in stderr_with or "[未定]" in stderr_with)


if __name__ == "__main__":
    unittest.main()
