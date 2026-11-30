"""Judge contract v2, its background runner, and the deterministic test double.

See ``.trellis/tasks/09-19-deferred-judge-planner/prd.md`` acceptance criteria
and ``implement.md``'s test-list mapping.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import threading
import time
import unittest

from socionics_agent import model_a
from socionics_agent.errors import SchemaError, ValidationError
from socionics_agent.facts import ConfirmedFacts
from socionics_agent.interview.judge import (
    DeterministicJudge,
    JudgeRunner,
    Judgement,
    PairwiseNote,
    _validate_judgement,
    build_request,
    prune_stale_citations,
)
from socionics_agent.interview.observations import ElementObservation


@dataclass(frozen=True, slots=True)
class _StubState:
    """A minimal duck-typed stand-in for ``InterviewState`` (judge.py takes no such import)."""

    element_observations: tuple
    confirmed_facts: ConfirmedFacts


def _observation(observation_id: str, *, element: str = "Ti", confirmation_id: str = "confirmation-1") -> ElementObservation:
    return ElementObservation(
        observation_id=observation_id,
        confirmation_id=confirmation_id,
        element=element,
        attitude="acted_with",
        dimension_marker="situational_adaptation",
        evidence_span="示例证据",
        confidence=0.8,
        source_kind="event_fact",
        probe_item_id=None,
        extraction_version="fixture.v1",
    )


def _pairwise(a: str, b: str, *, observation_ids=("obs-1",)) -> PairwiseNote:
    element, pos_a, pos_b = model_a.contrast(a, b)[0]
    return PairwiseNote(a=a, b=b, distinguishing_element=element, contrast=(pos_a, pos_b),
                         evidence_observation_ids=tuple(observation_ids))


def _judgement(top3=(("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3)), *, observation_ids=("obs-1",)) -> Judgement:
    pairwise = (_pairwise(top3[0][0], top3[1][0], observation_ids=observation_ids),
                _pairwise(top3[1][0], top3[2][0], observation_ids=observation_ids))
    return Judgement(
        judgement_id="judgement-1", top3=top3, pairwise=pairwise, confidence=0.6,
        undecided_between=None, cited_observation_ids=tuple(observation_ids),
        notes_zh="示例判断", source_profile_digest="digest-1",
    )


class JudgementValidationTests(unittest.TestCase):
    def test_top1_top2_satisfy_the_previous_judgement_protocol(self) -> None:
        judgement = _judgement()
        self.assertEqual(judgement.top1, "ILE")
        self.assertEqual(judgement.top2, "LII")

    def test_rejects_duplicate_types_in_top3(self) -> None:
        with self.assertRaises(SchemaError):
            _judgement(top3=(("ILE", 0.7), ("ILE", 0.5), ("ESE", 0.3)))

    def test_rejects_increasing_scores(self) -> None:
        with self.assertRaises(ValidationError):
            _judgement(top3=(("ILE", 0.3), ("LII", 0.5), ("ESE", 0.7)))

    def test_pairwise_must_cover_top3s_two_adjacent_pairs_in_order(self) -> None:
        top3 = (("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3))
        # First entry does not cover top1/top2 at all.
        wrong_pairwise = (_pairwise("ILE", "ESE"), _pairwise("LII", "ESE"))
        with self.assertRaisesRegex(ValidationError, r"top1/top2 \(ILE/LII\).*got ILE/ESE"):
            Judgement(
                judgement_id="j", top3=top3, pairwise=wrong_pairwise, confidence=0.5,
                undecided_between=None, cited_observation_ids=("obs-1",),
                notes_zh="x", source_profile_digest="d",
            )

    def test_pairwise_accepts_top1_top3_as_the_second_entry(self) -> None:
        # A live judge may find (top1, top3) more informative than the
        # adjacent (top2, top3); this shape must be accepted (defect 1).
        top3 = (("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3))
        pairwise = (_pairwise("ILE", "LII"), _pairwise("ILE", "ESE"))
        judgement = Judgement(
            judgement_id="j", top3=top3, pairwise=pairwise, confidence=0.5,
            undecided_between=None, cited_observation_ids=("obs-1",),
            notes_zh="x", source_profile_digest="d",
        )
        self.assertEqual(judgement.top1, "ILE")

    def test_pairwise_second_entry_must_be_drawn_from_top3(self) -> None:
        top3 = (("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3))
        # First entry is correct (top1/top2); second names a type outside top3.
        wrong_pairwise = (_pairwise("ILE", "LII"), _pairwise("LII", "SEI"))
        with self.assertRaisesRegex(
            ValidationError, r"top2/top3 \(LII/ESE\) or top1/top3 \(ILE/ESE\).*got LII/SEI"
        ):
            Judgement(
                judgement_id="j", top3=top3, pairwise=wrong_pairwise, confidence=0.5,
                undecided_between=None, cited_observation_ids=("obs-1",),
                notes_zh="x", source_profile_digest="d",
            )

    def test_cited_observation_ids_is_normalised_to_cover_pairwise_citations(self) -> None:
        # A judgement that lists a pairwise note's evidence only inside that
        # note (never at the top level) is accepted rather than rejected;
        # the effective top-level citation set is the union with every
        # pairwise note's evidence (live finding: ~20/72 24Q calibration
        # judgements were otherwise-sound but shaped exactly like this).
        top3 = (("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3))
        pairwise = (_pairwise("ILE", "LII", observation_ids=("obs-only-here",)),
                    _pairwise("LII", "ESE", observation_ids=("obs-1",)))
        judgement = Judgement(
            judgement_id="j", top3=top3, pairwise=pairwise, confidence=0.5,
            undecided_between=None, cited_observation_ids=("obs-1",),
            notes_zh="x", source_profile_digest="d",
        )
        self.assertEqual(judgement.cited_observation_ids, ("obs-1", "obs-only-here"))

    def test_cited_observation_ids_still_rejects_a_malformed_entry(self) -> None:
        # Normalisation only ever adds pairwise evidence to the top-level
        # set; it never excuses a genuinely bad shape in what was reported.
        top3 = (("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3))
        pairwise = (_pairwise("ILE", "LII", observation_ids=("obs-1",)),
                    _pairwise("LII", "ESE", observation_ids=("obs-1",)))
        with self.assertRaises(SchemaError):
            Judgement(
                judgement_id="j", top3=top3, pairwise=pairwise, confidence=0.5,
                undecided_between=None, cited_observation_ids=("",),
                notes_zh="x", source_profile_digest="d",
            )

    def test_undecided_between_must_be_a_subset_of_top3(self) -> None:
        with self.assertRaises(ValidationError):
            _judgement().__class__(
                judgement_id="j", top3=(("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3)),
                pairwise=(_pairwise("ILE", "LII"), _pairwise("LII", "ESE")), confidence=0.5,
                undecided_between=("ILE", "SEI"), cited_observation_ids=("obs-1",),
                notes_zh="x", source_profile_digest="d",
            )


class ValidateJudgementTests(unittest.TestCase):
    def _payload(self, *, observation_ids=("obs-1",)) -> Mapping:
        pair_1 = _pairwise("ILE", "LII", observation_ids=observation_ids)
        pair_2 = _pairwise("LII", "ESE", observation_ids=observation_ids)
        return {
            "top3": [{"type": "ILE", "score": 0.7}, {"type": "LII", "score": 0.5}, {"type": "ESE", "score": 0.3}],
            "pairwise": [pair_1.to_dict(), pair_2.to_dict()],
            "confidence": 0.6,
            "undecided_between": None,
            "cited_observation_ids": list(observation_ids),
            "notes_zh": "示例判断",
        }

    def test_validates_a_well_formed_payload(self) -> None:
        judgement = _validate_judgement(
            self._payload(), live_observation_ids={"obs-1"}, source_profile_digest="digest-1",
        )
        self.assertEqual(judgement.top1, "ILE")
        self.assertEqual(judgement.source_profile_digest, "digest-1")

    def test_rejects_observation_ids_outside_the_live_set(self) -> None:
        with self.assertRaises(ValidationError):
            _validate_judgement(
                self._payload(observation_ids=("not-live",)),
                live_observation_ids={"obs-1"}, source_profile_digest="digest-1",
            )

    def test_corrects_contrast_inconsistent_with_the_frozen_stacks(self) -> None:
        payload = self._payload()
        # Swap pos_a/pos_b so the reported contrast no longer matches
        # model_a.position_of for (a, distinguishing_element). The frozen
        # stacks are the source of truth, so this is corrected in place
        # rather than rejected (live finding: a handful of otherwise-sound
        # 24Q calibration judgements misreported a stack position).
        note = payload["pairwise"][0]
        expected_pos_a, expected_pos_b = note["contrast"]["pos_a"], note["contrast"]["pos_b"]
        note["contrast"] = {"pos_a": expected_pos_b, "pos_b": expected_pos_a}
        with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as logs:
            judgement = _validate_judgement(
                payload, live_observation_ids={"obs-1"}, source_profile_digest="digest-1",
            )
        self.assertEqual(
            (judgement.pairwise[0].contrast[0], judgement.pairwise[0].contrast[1]),
            (expected_pos_a, expected_pos_b),
        )
        self.assertTrue(any("contrast_corrected" in message for message in logs.output))

    def test_rejects_pairwise_evidence_observation_ids_outside_the_live_set(self) -> None:
        payload = self._payload()
        payload["pairwise"][0]["evidence_observation_ids"] = ["not-live"]
        with self.assertRaises(ValidationError):
            _validate_judgement(payload, live_observation_ids={"obs-1"}, source_profile_digest="digest-1")

    def test_rejects_json_string_that_is_not_an_object(self) -> None:
        with self.assertRaises(SchemaError):
            _validate_judgement("[]", live_observation_ids={"obs-1"}, source_profile_digest="digest-1")

    def test_rejects_unknown_top_level_fields(self) -> None:
        payload = dict(self._payload())
        payload["extra"] = 1
        with self.assertRaises(SchemaError):
            _validate_judgement(payload, live_observation_ids={"obs-1"}, source_profile_digest="digest-1")


class PruneStaleCitationsTests(unittest.TestCase):
    """Citations validated against the request-time live set (live defect fix)
    can still reference an observation that is no longer live by drain time
    (withdrawn/superseded fact, or a reflective row superseded by an event
    row on the same element). ``prune_stale_citations`` drops those rather
    than invalidating the whole judgement, as long as live evidence remains.
    """

    def test_returns_the_same_judgement_when_everything_is_still_live(self) -> None:
        judgement = _judgement(observation_ids=("obs-1",))
        pruned = prune_stale_citations(judgement, live_observation_ids={"obs-1"})
        self.assertIs(pruned, judgement)

    def test_prunes_a_stale_citation_when_a_live_one_remains(self) -> None:
        top3 = (("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3))
        pairwise = (
            _pairwise("ILE", "LII", observation_ids=("obs-1",)),
            _pairwise("LII", "ESE", observation_ids=("obs-1",)),
        )
        judgement = Judgement(
            judgement_id="j", top3=top3, pairwise=pairwise, confidence=0.5,
            undecided_between=None, cited_observation_ids=("obs-1", "obs-2"),
            notes_zh="x", source_profile_digest="d",
        )
        pruned = prune_stale_citations(judgement, live_observation_ids={"obs-1"})
        self.assertEqual(pruned.cited_observation_ids, ("obs-1",))
        self.assertEqual(pruned.pairwise[0].evidence_observation_ids, ("obs-1",))
        self.assertEqual(pruned.judgement_id, judgement.judgement_id)

    def test_rejects_when_no_citation_remains_live(self) -> None:
        judgement = _judgement(observation_ids=("obs-1",))
        with self.assertRaisesRegex(ValidationError, "no citation still live at drain time"):
            prune_stale_citations(judgement, live_observation_ids=set())

    def test_rejects_when_a_pairwise_notes_evidence_is_fully_pruned(self) -> None:
        top3 = (("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3))
        pairwise = (
            _pairwise("ILE", "LII", observation_ids=("obs-2",)),
            _pairwise("LII", "ESE", observation_ids=("obs-1",)),
        )
        judgement = Judgement(
            judgement_id="j", top3=top3, pairwise=pairwise, confidence=0.5,
            undecided_between=None, cited_observation_ids=("obs-1", "obs-2"),
            notes_zh="x", source_profile_digest="d",
        )
        # cited_observation_ids still has a live entry (obs-1), but the
        # ILE/LII pairwise note's only evidence (obs-2) goes stale.
        with self.assertRaisesRegex(ValidationError, r"ILE/LII.*no evidence_observation_ids"):
            prune_stale_citations(judgement, live_observation_ids={"obs-1"})


class BuildRequestTests(unittest.TestCase):
    def test_request_carries_static_theory_tables_and_live_observations(self) -> None:
        state = _StubState(
            element_observations=(_observation("obs-1"),),
            confirmed_facts=ConfirmedFacts(),
        )
        request = build_request(state, _profile_for(state), None)
        self.assertIn("theory_tables", request)
        self.assertIn("output_schema", request)
        self.assertEqual(request["previous_judgement"], None)
        self.assertEqual(
            request["element_profile"]["Ti"]["observations"][0]["observation_id"], "obs-1",
        )

    def test_request_carries_the_previous_judgement_when_supplied(self) -> None:
        state = _StubState(element_observations=(), confirmed_facts=ConfirmedFacts())
        request = build_request(state, _profile_for(state), _judgement())
        self.assertEqual(request["previous_judgement"]["top3"][0]["type"], "ILE")


def _profile_for(state):
    from socionics_agent.interview.observations import build_profile
    return build_profile(state.element_observations, state.confirmed_facts, {})


class DeterministicJudgeTests(unittest.TestCase):
    def test_function_takes_priority_over_responses(self) -> None:
        judge = DeterministicJudge(responses=[{"unused": True}], function=lambda request: {"picked": "function"})
        self.assertEqual(judge.infer({"x": 1}), {"picked": "function"})
        self.assertEqual(judge.requests, [{"x": 1}])

    def test_responses_are_consumed_in_order(self) -> None:
        judge = DeterministicJudge(responses=[{"n": 1}, {"n": 2}])
        self.assertEqual(judge.infer({})["n"], 1)
        self.assertEqual(judge.infer({})["n"], 2)

    def test_raises_when_nothing_is_configured(self) -> None:
        judge = DeterministicJudge()
        with self.assertRaises(SchemaError):
            judge.infer({})


class SleepingJudgeProvider:
    """4-line local fixture proving JudgeRunner.submit never blocks (design §1)."""

    model_version = "sleeping-judge.v1"

    def __init__(self, delay: float) -> None:
        self.delay = delay

    def infer(self, request):
        time.sleep(self.delay)
        return {"slept": self.delay}


class _RecordingJudge:
    """Records call order (keyed by ``request["n"]``); sleeps only for keys in ``delay_for``.

    Used to force a submission to still be "in flight" (unpolled) when a
    later ``submit`` arrives, without depending on real-world provider
    latency (live defect regression fixtures).
    """

    model_version = "recording-judge.v1"

    def __init__(self, delay_for: Mapping[int, float] | None = None) -> None:
        self.delay_for = dict(delay_for or {})
        self.calls: list[int] = []

    def infer(self, request):
        n = request.get("n")
        self.calls.append(n)
        delay = self.delay_for.get(n, 0.0)
        if delay:
            time.sleep(delay)
        return {"ok": n}


class _BlockingStartJudge:
    """Signals via ``started`` the instant ``infer`` actually begins running."""

    model_version = "blocking-start.v1"

    def __init__(self, run_seconds: float = 1.0) -> None:
        self.started = threading.Event()
        self.run_seconds = run_seconds

    def infer(self, request):
        self.started.set()
        time.sleep(self.run_seconds)
        return {"ok": True}


def _poll_until(runner: JudgeRunner, *, timeout: float = 2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = runner.poll()
        if result is not None:
            return result
        time.sleep(0.01)
    return None


class JudgeRunnerTests(unittest.TestCase):
    def test_submit_never_blocks_even_with_a_slow_judge(self) -> None:
        runner = JudgeRunner(SleepingJudgeProvider(5.0))
        self.addCleanup(runner.close)
        started = time.monotonic()
        runner.submit("trigger-1", {})
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1.0)
        self.assertIsNone(runner.poll())

    def test_poll_returns_a_completed_result_exactly_once(self) -> None:
        runner = JudgeRunner(DeterministicJudge(function=lambda request: {"ok": True}))
        self.addCleanup(runner.close)
        runner.submit("trigger-1", {}, ("obs-1",))
        result = _poll_until(runner)
        self.assertIsNotNone(result)
        trigger, payload, live_ids = result
        self.assertEqual(trigger, "trigger-1")
        self.assertEqual(payload, {"ok": True})
        self.assertEqual(live_ids, ("obs-1",))
        self.assertIsNone(runner.poll())

    def test_submit_while_running_stashes_the_newest_as_wanted_never_abandoning_it(self) -> None:
        """Live defect regression: a submit arriving while one is running must
        never cancel/abandon the running future nor start a second one
        concurrently -- it is stashed as ``wanted`` until the runner is free."""
        judge = _RecordingJudge(delay_for={1: 0.3})
        runner = JudgeRunner(judge)
        self.addCleanup(runner.close)
        runner.submit("trigger-1", {"n": 1})
        self.assertTrue(runner.in_flight)
        runner.submit("trigger-2", {"n": 2})
        self.assertEqual(runner.wanted_trigger, "trigger-2")
        self.assertTrue(runner.in_flight)
        # trigger-2's infer must not have been called yet: it is only
        # stashed, never run concurrently with trigger-1.
        self.assertEqual(judge.calls, [1])

    def test_poll_delivers_the_running_result_then_starts_the_wanted_submission(self) -> None:
        judge = _RecordingJudge(delay_for={1: 0.3})
        runner = JudgeRunner(judge)
        self.addCleanup(runner.close)
        runner.submit("trigger-1", {"n": 1}, ("obs-a",))
        runner.submit("trigger-2", {"n": 2}, ("obs-b",))
        first = _poll_until(runner)
        self.assertEqual(first, ("trigger-1", {"ok": 1}, ("obs-a",)))
        # Delivering trigger-1 must immediately start the stashed trigger-2
        # (design amendment): nothing is lost to a stale/abandoned slot.
        self.assertIsNone(runner.wanted_trigger)
        self.assertTrue(runner.in_flight)
        second = _poll_until(runner)
        self.assertEqual(second, ("trigger-2", {"ok": 2}, ("obs-b",)))
        self.assertFalse(runner.in_flight)
        self.assertEqual(judge.calls, [1, 2])

    def test_three_rapid_submits_lose_nothing_and_call_the_judge_exactly_twice(self) -> None:
        """Only the first (already running) and the last (newest wanted) are
        ever actually judged; the middle one is superseded before it starts,
        which is fine -- but the first and last must both always land."""
        judge = _RecordingJudge(delay_for={1: 0.3})
        runner = JudgeRunner(judge)
        self.addCleanup(runner.close)
        runner.submit("trigger-1", {"n": 1})
        runner.submit("trigger-2", {"n": 2})
        runner.submit("trigger-3", {"n": 3})
        self.assertEqual(runner.wanted_trigger, "trigger-3")
        first = _poll_until(runner)
        self.assertEqual(first, ("trigger-1", {"ok": 1}, ()))
        second = _poll_until(runner)
        self.assertEqual(second, ("trigger-3", {"ok": 3}, ()))
        self.assertEqual(judge.calls, [1, 3])

    def test_close_cancels_a_not_yet_started_future_when_nothing_is_in_flight(self) -> None:
        # Occupy the single worker thread directly (bypassing JudgeRunner,
        # whose own bookkeeping never has two futures at once) so the
        # runner's own submission is queued but provably not yet started
        # when ``close`` runs -- a deterministic version of "nothing is in
        # flight [for this runner], cancel a not-yet-started future".
        block = threading.Event()
        judge = _BlockingStartJudge(run_seconds=1.0)
        runner = JudgeRunner(judge)
        busy = runner._executor.submit(block.wait)
        try:
            runner.submit("trigger-1", {})
            runner.close()
            self.assertFalse(judge.started.is_set())
        finally:
            block.set()
            busy.result(timeout=2.0)

    def test_poll_surfaces_an_exception_from_infer_without_raising(self) -> None:
        def _raise(request):
            raise RuntimeError("boom")

        runner = JudgeRunner(DeterministicJudge(function=_raise))
        self.addCleanup(runner.close)
        runner.submit("trigger-1", {})
        result = _poll_until(runner)
        self.assertIsNotNone(result)
        trigger, payload, live_ids = result
        self.assertEqual(trigger, "trigger-1")
        self.assertIsInstance(payload, RuntimeError)
        self.assertEqual(live_ids, ())

    def test_wanted_submission_keeps_its_own_live_observation_ids(self) -> None:
        """Each stashed/started submission carries its own request-time live
        set -- a later submission's ids must never leak onto an earlier
        (already in-flight) one, or vice versa."""
        judge = _RecordingJudge(delay_for={1: 0.3})
        runner = JudgeRunner(judge)
        self.addCleanup(runner.close)
        runner.submit("trigger-1", {"n": 1}, ("obs-old",))
        runner.submit("trigger-2", {"n": 2}, ("obs-new",))
        first = _poll_until(runner)
        self.assertEqual(first, ("trigger-1", {"ok": 1}, ("obs-old",)))
        second = _poll_until(runner)
        self.assertEqual(second, ("trigger-2", {"ok": 2}, ("obs-new",)))

    def test_close_is_idempotent_and_prevents_further_submissions(self) -> None:
        runner = JudgeRunner(DeterministicJudge(function=lambda request: {"ok": True}))
        runner.close()
        runner.close()
        runner.submit("trigger-1", {})
        self.assertIsNone(runner.poll())


if __name__ == "__main__":
    unittest.main()
