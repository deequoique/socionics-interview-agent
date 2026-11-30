"""Runtime side of the turn trace: capture, background attribution, snapshot diff.

See ``.trellis/tasks/09-26-turn-trace/prd.md`` R1-R4 and acceptance criteria
AC2/AC6. The web-layer persistence/API side (AC1, AC3-AC5, AC7) lives in
``tests/test_web_trace.py``.
"""

from __future__ import annotations

from dataclasses import replace
import logging
from tempfile import TemporaryDirectory
import time
import types
import unittest

from socionics_agent.interview import trace as trace_module
from socionics_agent.interview.diagnostics import measured, observe
from socionics_agent.interview.extractor import DeterministicFactExtractor, DeterministicFactProvider
from socionics_agent.interview.models import InterviewResult, InterviewState, NaturalResponse
from socionics_agent.interview.observation_extractor import (
    DeterministicObservationExtractor,
    ObservationRunner,
)
from socionics_agent.interview.observations import SubstitutionHint
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.judge import DeterministicJudge, JudgeRunner
from socionics_agent.interview.sufficiency import GateResult
from socionics_agent.interview.trace import (
    DIAGNOSTICS_LOGGER_NAME,
    PROVIDER_CALL_STAGES,
    TRACE_RECORD_KEYS,
    TraceRecord,
    TurnTrace,
    ensure_trace_handler_installed,
    summarize_turn,
)

from tests.test_element_observations import _payload_with_observations
from tests.test_fact_interview import NARRATIVE, _RecordingTheory
from tests.test_judge_runner import _judgement


def _poll_until(runner, *, timeout: float = 2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = runner.poll()
        if result is not None:
            return result
        time.sleep(0.01)
    return None


class TraceHandlerCaptureTests(unittest.TestCase):
    """R1: every ``observe``/``measured`` emission is captured while active."""

    def test_measured_call_is_captured_with_real_elapsed_time(self):
        trace = TurnTrace("trace-capture")
        with trace.activate(5, thread_role="turn"):
            with measured("unit_test_stage"):
                time.sleep(0.001)
        self.assertEqual(len(trace.records), 1)
        record = trace.records[0]
        self.assertEqual(record.stage, "unit_test_stage")
        self.assertEqual(record.reason, "ok")
        self.assertEqual(record.attempts, 1)
        self.assertGreater(record.elapsed_ms, 0)
        self.assertFalse(record.background)
        self.assertEqual(record.thread_role, "turn")
        self.assertEqual(record.turn_seq, 5)
        self.assertTrue(record.at)
        self.assertEqual(set(record.to_dict()), TRACE_RECORD_KEYS)

    def test_plain_observe_call_is_kept_with_zero_elapsed(self):
        trace = TurnTrace("trace-capture-2")
        with trace.activate(2, thread_role="turn"):
            observe("bare_stage", "bare_reason")
        self.assertEqual(len(trace.records), 1)
        record = trace.records[0]
        self.assertEqual(record.stage, "bare_stage")
        self.assertEqual(record.reason, "bare_reason")
        self.assertEqual(record.elapsed_ms, 0)

    def test_capture_is_a_no_op_outside_any_activation(self):
        trace = TurnTrace("trace-capture-3")
        observe("stage_before_activation", "reason")
        with trace.activate(1, thread_role="turn"):
            pass
        observe("stage_after_activation", "reason")
        self.assertEqual(trace.records, [])

    def test_exception_inside_measured_still_logs_a_failed_record(self):
        trace = TurnTrace("trace-capture-4")
        with trace.activate(1, thread_role="turn"):
            with self.assertRaises(RuntimeError):
                with measured("boom"):
                    raise RuntimeError("synthetic failure")
        self.assertEqual(len(trace.records), 1)
        self.assertEqual(trace.records[0].stage, "boom")
        self.assertEqual(trace.records[0].reason, "failed")

    def test_drain_pops_and_clears_the_buffer(self):
        trace = TurnTrace("trace-capture-5")
        with trace.activate(1, thread_role="turn"):
            observe("a", "ok")
            observe("b", "ok")
        drained = trace.drain()
        self.assertEqual([r.stage for r in drained], ["a", "b"])
        self.assertEqual(trace.records, [])


class EnsureTraceHandlerInstalledTests(unittest.TestCase):
    """Item 5: raising the diagnostics logger's level to ``INFO`` must not
    let its records newly leak to the root logger (or any other ancestor)
    -- ``propagate`` must end up ``False``, exactly like the CLI's own
    ``_enable_diagnostics_logging``."""

    def setUp(self):
        logger = logging.getLogger(DIAGNOSTICS_LOGGER_NAME)
        self._saved_handlers = list(logger.handlers)
        self._saved_level = logger.level
        self._saved_propagate = logger.propagate
        self._saved_installed_flag = trace_module._handler_installed
        logger.handlers = []
        logger.setLevel(logging.WARNING)
        logger.propagate = True
        trace_module._handler_installed = False

    def tearDown(self):
        logger = logging.getLogger(DIAGNOSTICS_LOGGER_NAME)
        logger.handlers = self._saved_handlers
        logger.setLevel(self._saved_level)
        logger.propagate = self._saved_propagate
        trace_module._handler_installed = self._saved_installed_flag

    def test_installing_raises_level_to_info_and_disables_propagation(self):
        logger = logging.getLogger(DIAGNOSTICS_LOGGER_NAME)
        ensure_trace_handler_installed()
        self.assertLessEqual(logger.level, logging.INFO)
        self.assertFalse(logger.propagate)
        self.assertTrue(any(isinstance(h, trace_module.TraceHandler) for h in logger.handlers))

    def test_second_call_is_an_idempotent_no_op(self):
        ensure_trace_handler_installed()
        logger = logging.getLogger(DIAGNOSTICS_LOGGER_NAME)
        handler_count = len(logger.handlers)
        ensure_trace_handler_installed()
        self.assertEqual(len(logger.handlers), handler_count)

    def test_assert_logs_on_the_diagnostics_logger_still_works_once_installed(self):
        """``unittest.assertLogs`` forces its own ``propagate=False`` for the
        duration of the capture regardless, so disabling it here changes
        nothing for every other test that captures this logger directly."""

        ensure_trace_handler_installed()
        with self.assertLogs(DIAGNOSTICS_LOGGER_NAME, level="INFO") as captured:
            observe("unit_test_stage", "ok")
        self.assertTrue(any("unit_test_stage" in line for line in captured.output))


class TurnTotalTests(unittest.TestCase):
    """AC6: ``turn_total`` exists per processed turn and dominates its children."""

    def test_turn_total_covers_every_child_stage_of_a_plain_conversational_turn(self):
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="turn-total-run")
            trace = TurnTrace("turn-total-run")
            with trace.activate(1, thread_role="turn"):
                result = coordinator.handle_user_input("今天天气不错")
            self.assertIsNone(result.error_code)
            turn_total_records = [record for record in trace.records if record.stage == "turn_total"]
            self.assertEqual(len(turn_total_records), 1)
            total_ms = turn_total_records[0].elapsed_ms
            for record in trace.records:
                if record.stage == "turn_total":
                    continue
                self.assertLessEqual(record.elapsed_ms, total_ms, f"{record.stage} exceeded turn_total")

    def test_handle_user_input_reaching_submit_narrative_yields_exactly_one_turn_total(self):
        """``_timed_turn`` must be re-entrant: ``handle_user_input`` (``natural_flow.py``)
        calls ``coordinator.submit_narrative(...)`` for an ``event_contribution`` route --
        both are ``_timed_turn``-decorated, so one processed turn must still emit a single
        ``turn_total`` record, not two nested ones."""

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="turn-total-nested-run")
            trace = TurnTrace("turn-total-nested-run")
            with trace.activate(1, thread_role="turn"):
                result = coordinator.handle_user_input(NARRATIVE)
            self.assertIsNone(result.error_code)
            turn_total_records = [record for record in trace.records if record.stage == "turn_total"]
            self.assertEqual(len(turn_total_records), 1)


class BackgroundAttributionTests(unittest.TestCase):
    """R2/AC2: worker-thread measurements carry the submitting turn's trace."""

    def test_judge_infer_record_carries_submitting_turn_and_background_flag(self):
        judge = DeterministicJudge(function=lambda request: {"ok": True})
        runner = JudgeRunner(judge)
        self.addCleanup(runner.close)
        trace = TurnTrace("trace-judge-bg")
        with trace.activate(7, thread_role="turn"):
            runner.submit("trigger-1", {}, ())
        self.assertIsNotNone(_poll_until(runner))
        judge_records = [record for record in trace.records if record.stage == "judge_infer"]
        self.assertEqual(len(judge_records), 1)
        record = judge_records[0]
        self.assertTrue(record.background)
        self.assertEqual(record.thread_role, "judge")
        self.assertEqual(record.turn_seq, 7)
        self.assertGreaterEqual(record.elapsed_ms, 0)

    def test_observation_infer_record_carries_submitting_turn_and_background_flag(self):
        extractor = DeterministicObservationExtractor()
        runner = ObservationRunner(extractor)
        self.addCleanup(runner.close)
        trace = TurnTrace("trace-observation-bg")
        with trace.activate(3, thread_role="turn"):
            runner.submit("confirmation-1", {})

        def _drained():
            return runner.poll()

        results = ()
        deadline = time.monotonic() + 2.0
        while not results and time.monotonic() < deadline:
            results = _drained()
            if not results:
                time.sleep(0.01)
        self.assertTrue(results)
        observation_records = [record for record in trace.records if record.stage == "observation_infer"]
        self.assertEqual(len(observation_records), 1)
        record = observation_records[0]
        self.assertTrue(record.background)
        self.assertEqual(record.thread_role, "observation")
        self.assertEqual(record.turn_seq, 3)

    def test_no_active_trace_at_submit_time_behaves_exactly_as_without_tracing(self):
        """R8/zero behaviour change: a resume-time resubmission predates any activation."""

        judge = DeterministicJudge(function=lambda request: {"ok": True})
        runner = JudgeRunner(judge)
        self.addCleanup(runner.close)
        runner.submit("trigger-1", {}, ())  # no TurnTrace ever constructed or activated
        result = _poll_until(runner)
        self.assertIsNotNone(result)


class OnPlanCaptureAndParityTests(unittest.TestCase):
    """Planner hook: ``on_plan`` capture, per-turn reset, and behaviour parity."""

    def test_gate_and_planner_decision_are_captured_and_reset_between_turns(self):
        trace = TurnTrace("trace-plan")
        probe = types.SimpleNamespace(
            item_id="probe-1", element="Ti", prompt_style="situational_open", contrast_key=None,
        )
        gate_result = GateResult(open=False, missing=("min_events",), next_probe_targets=("Ti",))
        state = InterviewState(run_id="trace-plan", conversation_id="conversation_trace-plan")

        with trace.activate(3, thread_role="turn"):
            trace.record_plan(gate_result, probe)
        internals = trace.snapshot(state, state, None)
        self.assertEqual(
            internals["gate"], {"open": False, "missing": ["min_events"], "next_probe_targets": ["Ti"]}
        )
        self.assertEqual(
            internals["planner_decision"],
            {"probe_item_id": "probe-1", "element": "Ti", "prompt_style": "situational_open", "contrast_key": None},
        )

        # A later turn that never plans must not see the previous turn's
        # gate/probe decision (design: reset happens on foreground activation).
        with trace.activate(4, thread_role="turn"):
            pass
        internals_next = trace.snapshot(state, state, None)
        self.assertIsNone(internals_next["gate"])
        self.assertIsNone(internals_next["planner_decision"])

    def test_generic_forward_question_is_reported_as_the_string_generic(self):
        trace = TurnTrace("trace-plan-generic")
        state = InterviewState(run_id="trace-plan-generic", conversation_id="conversation_trace-plan-generic")
        with trace.activate(1, thread_role="turn"):
            trace.record_plan(GateResult(open=True, missing=(), next_probe_targets=()), None)
        internals = trace.snapshot(state, state, None)
        self.assertEqual(internals["planner_decision"], "generic")

    def test_on_plan_unset_default_behaves_identically_to_a_recording_callback(self):
        """Parity: supplying ``on_plan`` never changes what is asked or the resulting state."""

        def _drive(*, on_plan):
            with TemporaryDirectory() as root:
                theory = _RecordingTheory()
                coordinator = InterviewCoordinator(
                    checkpoint_dir=root, run_id="plan-parity", theory_adapter=theory, on_plan=on_plan,
                )
                payload = _payload_with_observations(coordinator.state.conversation_id)
                coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
                result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")
                return result, coordinator.state.to_checkpoint_dict()

        result_without, checkpoint_without = _drive(on_plan=None)
        calls = []
        result_with, checkpoint_with = _drive(on_plan=lambda gate, probe: calls.append((gate, probe)))

        self.assertIsNone(result_without.error_code)
        self.assertIsNone(result_with.error_code)
        self.assertEqual(result_without.response.text, result_with.response.text)
        self.assertEqual(checkpoint_without, checkpoint_with)
        self.assertTrue(calls, "on_plan was never invoked")


class SnapshotDiffTests(unittest.TestCase):
    """R4: diffing two ``InterviewState`` values into the internals dict."""

    def test_accepted_fact_and_its_observations_are_reported(self):
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="trace-snap", theory_adapter=theory)
            payload = _payload_with_observations(coordinator.state.conversation_id)
            coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
            before = coordinator.state
            result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")
            self.assertIsNone(result.error_code)
            after = coordinator.state

            trace = TurnTrace("trace-snap")
            internals = trace.snapshot(before, after, result)

            self.assertEqual(len(internals["accepted_facts"]), 1)
            fact = internals["accepted_facts"][0]
            self.assertEqual(fact["life_domain"], "work")
            self.assertIn("我重新安排了工作", fact["actual_action"] + fact["situation"] + fact["outcome"])
            self.assertEqual(internals["withdrawn_facts"], [])
            spans = {item["evidence_span"] for item in internals["new_observations"]}
            self.assertEqual(spans, {"我重新安排了工作", "按时完成"})
            self.assertEqual(internals["response_kind"], result.response.kind)
            self.assertEqual(internals["runtime_status"], after.status)
            self.assertIsNone(internals["error_code"])

    def test_no_change_yields_empty_internals(self):
        state = InterviewState(run_id="trace-snap-empty", conversation_id="conversation_trace-snap-empty")
        trace = TurnTrace("trace-snap-empty")
        internals = trace.snapshot(state, state, None)
        self.assertEqual(internals["accepted_facts"], [])
        self.assertEqual(internals["withdrawn_facts"], [])
        self.assertEqual(internals["new_observations"], [])
        self.assertEqual(internals["judgements"], [])
        self.assertIsNone(internals["shadow_posterior"])
        self.assertEqual(internals["substitution_hints"], [])
        self.assertIsNone(internals["response_kind"])
        self.assertIsNone(internals["error_code"])

    def test_new_judgement_shadow_posterior_and_substitution_hint_are_reported(self):
        before = InterviewState(run_id="trace-snap-judge", conversation_id="conversation_trace-snap-judge")
        judgement = _judgement()
        hint = SubstitutionHint(
            hint_id="hint-1", probe_item_id="probe-1", element="Ti", observed_elements=("Te",), turn_id="turn-1",
        )
        shadow = {"top3": [["ILE", 0.5], ["LII", 0.3], ["ESE", 0.2]], "entropy": 1.1, "margin": 0.2, "n_observations": 4}
        after = replace(
            before,
            judgements=(judgement,),
            substitution_hints=(hint,),
            shadow_posterior=shadow,
            status="awaiting_next_narrative",
        )
        response = NaturalResponse(kind="question", text="接下来呢？", style="warm")
        result = InterviewResult("awaiting_next_narrative", after, response, error_code=None)

        trace = TurnTrace("trace-snap-judge")
        internals = trace.snapshot(before, after, result)

        self.assertEqual(len(internals["judgements"]), 1)
        recorded = internals["judgements"][0]
        self.assertEqual(recorded["top3"], [[t, s] for t, s in judgement.top3])
        self.assertEqual(recorded["cited_count"], len(judgement.cited_observation_ids))
        self.assertEqual(internals["substitution_hints"], [
            {"hint_id": "hint-1", "probe_item_id": "probe-1", "element": "Ti", "observed_elements": ["Te"]}
        ])
        self.assertEqual(
            internals["shadow_posterior"], {"top3": shadow["top3"], "entropy": 1.1, "margin": 0.2}
        )
        self.assertEqual(internals["response_kind"], "question")
        self.assertEqual(internals["runtime_status"], "awaiting_next_narrative")

    def test_expression_fallback_flag_reflects_this_turns_own_records(self):
        state = InterviewState(run_id="trace-snap-fallback", conversation_id="conversation_trace-snap-fallback")
        trace = TurnTrace("trace-snap-fallback")
        with trace.activate(1, thread_role="turn"):
            observe("expression", "fallback:continue_after_fact")
        internals = trace.snapshot(state, state, None)
        self.assertTrue(internals["expression_fallback"])

        trace_without_fallback = TurnTrace("trace-snap-no-fallback")
        with trace_without_fallback.activate(1, thread_role="turn"):
            observe("expression", "ok")
        internals_without = trace_without_fallback.snapshot(state, state, None)
        self.assertFalse(internals_without["expression_fallback"])


class SummarizeTurnTests(unittest.TestCase):
    """R7: server-side per-turn summary (total_ms/provider_calls/slowest_stage)."""

    def test_totals_provider_count_and_slowest_stage_exclude_turn_total(self):
        records = [
            TraceRecord("turn_total", "ok", 1, 50.0, "t", False, "turn", 1),
            TraceRecord("routing", "ok", 1, 10.0, "t", False, "turn", 1),
            TraceRecord("extraction", "ok", 1, 30.0, "t", False, "turn", 1),
            TraceRecord("store_commit", "ok", 1, 2.0, "t", False, "turn", 1),
        ]
        summary = summarize_turn(records)
        self.assertEqual(summary["total_ms"], 50.0)
        self.assertEqual(summary["provider_calls"], 2)  # routing + extraction
        self.assertEqual(summary["slowest_stage"], {"stage": "extraction", "elapsed_ms": 30.0})

    def test_empty_records_yield_zero_total_and_no_slowest_stage(self):
        summary = summarize_turn([])
        self.assertEqual(summary["total_ms"], 0.0)
        self.assertEqual(summary["provider_calls"], 0)
        self.assertIsNone(summary["slowest_stage"])

    def test_provider_call_stages_are_exactly_the_documented_set(self):
        self.assertEqual(
            PROVIDER_CALL_STAGES,
            {
                "routing", "response", "expression", "extraction",
                "reflection_extraction", "inference", "judge_infer", "observation_infer",
                "analyst_infer", "review_generation",
            },
        )


if __name__ == "__main__":
    unittest.main()
