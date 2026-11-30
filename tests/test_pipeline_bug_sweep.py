"""Regression tests for the ``09-20-pipeline-bug-sweep`` task (B1-B5).

Each ``TestCase`` here maps directly to one PRD item; see
``.trellis/tasks/09-20-pipeline-bug-sweep/prd.md``.
"""

from __future__ import annotations

from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from socionics_agent.adapters import AdapterError
from socionics_agent.facts import RawElementObservation
from socionics_agent.interview.conversation import ConversationRoute
from socionics_agent.interview.conversation_provider import ProviderConversationPolicy
from socionics_agent.interview.extractor import (
    DeterministicFactExtractor,
    DeterministicFactProvider,
    _bounded_retry_count,
)
from socionics_agent.interview.judge import DeterministicJudge
from socionics_agent.interview.observation_extractor import DeterministicObservationExtractor
from socionics_agent.interview.orchestrator import InterviewCoordinator

from tests.probe_bank_fixtures import contrast_probe_for_pair, full_coverage_bank
from tests.test_accepted_fact_correction import _StubPolicy
from tests.test_conversation_provider import StructuredClient, route as route_dict
from tests.test_deferred_judge_planner import (
    TOP1,
    TOP2,
    _EVENT_PLAN,
    _EventDriver,
    _coordinator as _judge_coordinator,
    _judge_response,
)
from tests.test_fact_interview import NARRATIVE, _RecordingTheory
from tests.test_observation_extractor import _wait_until


NARRATIVE_2 = (
    "情境：周末朋友聚会有人临时取消。\n"
    "行动：我重新联系了备选朋友。\n"
    "因素：时间，人数。\n"
    "结果：聚会照常举行。"
)


class FinalReviewStatementOnlyTests(unittest.TestCase):
    """B1: a conversational reply during ``awaiting_final_review`` may be
    statement-only; the appended review question is the turn's single
    question."""

    def test_statement_only_conversation_reply_during_review_is_accepted(self) -> None:
        with TemporaryDirectory() as root:
            client = StructuredClient([
                route_dict("conversation"),
                {"text": "明白了，这种情况确实挺常见的。"},
            ])
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="review-statement-only",
                conversation_policy=ProviderConversationPolicy(client, model="fixture"),
            )
            # ``:finish``/final-review composition is not what B1 is about;
            # force the renderer's local fallback wording for it so the
            # fixture client only has to script the ``route``/``respond``
            # calls this test actually exercises.
            coordinator.renderer.composer = None
            coordinator.submit_narrative(NARRATIVE)
            finished = coordinator.handle_user_input(":finish")
            self.assertEqual(finished.status, "awaiting_final_review")

            result = coordinator.handle_user_input("这个我明白了")

            self.assertIsNone(result.error_code)
            self.assertEqual(result.status, "awaiting_final_review")
            self.assertEqual(client.responses, [])
            text = result.response.text
            self.assertIn("明白了，这种情况确实挺常见的。", text)
            # Exactly one question in the whole reply: the appended review
            # question, never a second one from the conversational half.
            self.assertEqual(text.count("?") + text.count("？"), 1)
            self.assertTrue(text.endswith(("?", "？")))


class BoundedRetryCountTests(unittest.TestCase):
    """B2: honour the full documented 0-5 range instead of silently
    clamping every validated value above 1 down to 1."""

    def test_default_is_one(self) -> None:
        with patch.dict("os.environ", {}, clear=False):
            import os

            os.environ.pop("SOCIONICS_OPENAI_MAX_RETRIES", None)
            self.assertEqual(_bounded_retry_count(), 1)

    def test_values_above_one_are_honoured_not_clamped(self) -> None:
        for value in (2, 3, 5):
            with patch.dict("os.environ", {"SOCIONICS_OPENAI_MAX_RETRIES": str(value)}):
                self.assertEqual(_bounded_retry_count(), value)

    def test_zero_is_honoured(self) -> None:
        with patch.dict("os.environ", {"SOCIONICS_OPENAI_MAX_RETRIES": "0"}):
            self.assertEqual(_bounded_retry_count(), 0)

    def test_out_of_range_still_rejected(self) -> None:
        with patch.dict("os.environ", {"SOCIONICS_OPENAI_MAX_RETRIES": "6"}):
            with self.assertRaises(AdapterError):
                _bounded_retry_count()

    def test_retries_gt_1_is_observed(self) -> None:
        with patch.dict("os.environ", {"SOCIONICS_OPENAI_MAX_RETRIES": "3"}):
            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                _bounded_retry_count()
            self.assertTrue(any("retries_gt_1" in line for line in captured.output))


class DenialOutOfRangeTargetIndexTests(unittest.TestCase):
    """B3: an out-of-range ``target_index`` on a denial refuses (asks for
    clarification) instead of falling back to the newest active fact."""

    def _two_accepted_events(self, root: str):
        coordinator = InterviewCoordinator(
            checkpoint_dir=root, run_id="denial-out-of-range", theory_adapter=_RecordingTheory(),
        )
        first = coordinator.submit_narrative(NARRATIVE)
        first_id = first.state.confirmed_facts.active_facts()[0].candidate_id
        second = coordinator.submit_narrative(NARRATIVE_2, new_event=True)
        second_id = next(
            fact.candidate_id
            for fact in second.state.confirmed_facts.active_facts()
            if fact.candidate_id != first_id
        )
        return coordinator, first_id, second_id

    def test_out_of_range_target_index_refuses_instead_of_withdrawing_newest(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, first_id, second_id = self._two_accepted_events(root)
            # Only two active facts exist; target_index=5 names nothing.
            coordinator.conversation_policy = _StubPolicy(ConversationRoute("denial", target_index=5))

            result = coordinator.handle_user_input("不对，那件事没发生")

            self.assertIsNone(result.error_code)
            active_ids = {fact.candidate_id for fact in result.state.confirmed_facts.active_facts()}
            self.assertEqual(active_ids, {first_id, second_id})
            self.assertTrue(result.response.text.endswith(("?", "？")))

    def test_in_range_target_index_still_withdraws(self) -> None:
        """Regression guard: the fix must not break the in-range case."""

        with TemporaryDirectory() as root:
            coordinator, first_id, second_id = self._two_accepted_events(root)
            coordinator.conversation_policy = _StubPolicy(ConversationRoute("denial", target_index=1))

            result = coordinator.handle_user_input("不对，第二件事没发生")

            self.assertIsNone(result.error_code)
            active_ids = {fact.candidate_id for fact in result.state.confirmed_facts.active_facts()}
            self.assertEqual(active_ids, {first_id})


class ObservationDrainCommitFailureTests(unittest.TestCase):
    """B5: ``store.save`` raising during ``_drain_observation_runner`` leaves
    ``coordinator.state`` unchanged and the pending id re-submits on resume."""

    def test_commit_failure_leaves_state_unchanged_and_resume_resubmits(self) -> None:
        fixture_observations = (
            RawElementObservation("Ti", "acted_with", "situational_adaptation", "重新安排了工作", 0.9),
        )
        with TemporaryDirectory() as root:
            extractor = DeterministicObservationExtractor([fixture_observations])
            coordinator = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-drain-commit-failure", observation_extractor=extractor,
            )
            coordinator.submit_narrative(NARRATIVE)
            confirmation_id = coordinator.state.confirmed_facts.active_facts()[0].confirmation_id
            self.assertIn(confirmation_id, coordinator.state.pending_observation_ids)

            # Wait for the background extraction to actually finish, without
            # consuming it (peeking the future directly; ``poll()`` would
            # consume the one-shot result before the patched drain does).
            def _future_done() -> bool:
                future = coordinator._observation_runner._futures.get(confirmation_id)
                return future is not None and future.done()

            self.assertTrue(_wait_until(_future_done))

            state_before = coordinator.state
            with patch.object(coordinator.store, "save", side_effect=OSError("save failure")):
                coordinator._drain_observation_runner()

            # The commit failed before ``self.state`` was reassigned, so
            # nothing changed: the pending id is still there and no
            # observation was merged.
            self.assertIs(coordinator.state, state_before)
            self.assertIn(confirmation_id, coordinator.state.pending_observation_ids)
            self.assertEqual(coordinator.state.element_observations, ())
            coordinator.close()

            second_extractor = DeterministicObservationExtractor([fixture_observations])
            resumed = InterviewCoordinator(
                checkpoint_dir=root, run_id="obs-drain-commit-failure",
                observation_extractor=second_extractor, resume=True,
            )
            self.addCleanup(resumed.close)

            def _resumed_result_ready() -> bool:
                resumed._drain_observation_runner()
                return not resumed.state.pending_observation_ids

            self.assertTrue(_wait_until(_resumed_result_ready))
            observations = [
                item for item in resumed.state.element_observations
                if item.confirmation_id == confirmation_id
            ]
            self.assertEqual({item.element for item in observations}, {"Ti"})


class JudgeDrainCommitFailureTests(unittest.TestCase):
    """B5: the same commit-failure trade-off for ``_drain_judge_runner``."""

    def test_commit_failure_leaves_state_unchanged_and_resume_resubmits(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = _judge_coordinator(root, run_id="judge-drain-commit-failure")
            driver = _EventDriver(coordinator)
            for life_domain, elements in _EVENT_PLAN:
                driver.submit(life_domain=life_domain, elements=elements)
            self.assertIsNotNone(coordinator.state.pending_judge_trigger)
            self.assertEqual(coordinator.state.judgements, ())

            def _future_done() -> bool:
                future = coordinator._judge_runner._future
                return future is not None and future.done()

            self.assertTrue(_wait_until(_future_done))

            state_before = coordinator.state
            with patch.object(coordinator.store, "save", side_effect=OSError("save failure")):
                coordinator._drain_judge_runner()

            self.assertIs(coordinator.state, state_before)
            self.assertEqual(coordinator.state.judgements, ())
            self.assertIsNotNone(coordinator.state.pending_judge_trigger)
            coordinator.close()

            calls = []

            def _counting(request):
                calls.append(request)
                return _judge_response(request)

            resumed_bank = full_coverage_bank(extra_contrasts=[contrast_probe_for_pair(TOP1, TOP2)])
            resumed = InterviewCoordinator.resume(
                checkpoint_dir=root, run_id="judge-drain-commit-failure",
                extractor=DeterministicFactExtractor(DeterministicFactProvider()),
                judge=DeterministicJudge(function=_counting),
                probe_bank=resumed_bank,
            )
            self.addCleanup(resumed.close)
            deadline = time.monotonic() + 2.0
            while not calls and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(calls, "resume must re-submit the persisted pending judge trigger")


if __name__ == "__main__":
    unittest.main()
