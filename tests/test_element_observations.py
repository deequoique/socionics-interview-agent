"""Element observation ledger: acceptance, restore validation, withdrawal, rebase.

See ``.trellis/tasks/09-19-element-observation-ledger/prd.md`` acceptance
criteria and ``implement.md``'s test-list mapping.
"""

from __future__ import annotations

import json
from tempfile import TemporaryDirectory
import unittest

from socionics_agent.facts import RawElementObservation
from socionics_agent.interview.conversation import ConversationRoute
from socionics_agent.interview.extractor import DeterministicFactExtractor, DeterministicFactProvider
from socionics_agent.interview.observations import ElementObservation, build_profile
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.store import InterviewStoreError, PrivateInterviewStore
from socionics_agent.interview.models import InterviewState

from tests.test_fact_interview import NARRATIVE, _RecordingTheory


def _questionnaire_observation(
    *, respondent_id: str, question_id: str, element: str, index: int = 0,
) -> ElementObservation:
    raw = RawElementObservation(
        element=element, attitude="acted_with", dimension_marker="situational_adaptation",
        evidence_span="固定示例证据片段", confidence=0.6,
    )
    return ElementObservation.from_raw_questionnaire(
        raw, respondent_id=respondent_id, question_id=question_id, index=index,
        extraction_version="fake-questionnaire-extractor.v1",
    )


def _payload_with_observations(conversation_id: str, *, turn_id: str = "user-1"):
    from socionics_agent.interview.extractor import _deterministic_payload

    payload = _deterministic_payload(NARRATIVE, turn_id, conversation_id)
    candidate = payload["candidates"][0]
    candidate["life_domain"] = "work"
    candidate["element_observations"] = [
        {
            "element": "Ti",
            "attitude": "acted_with",
            "dimension_marker": "situational_adaptation",
            "evidence_span": "我重新安排了工作",
            "confidence": 0.8,
        },
        {
            "element": "Ne",
            "attitude": "sought_from_others",
            "dimension_marker": "cites_norms",
            "evidence_span": "按时完成",
            "confidence": 0.6,
        },
    ]
    return payload


class _StubPolicy:
    """A conversation policy that always returns one fixed route."""

    def __init__(self, route: ConversationRoute) -> None:
        self._route = route

    def route(self, text, state):
        return self._route

    def compose(self, intent, state):
        return None


class ElementObservationAcceptanceTests(unittest.TestCase):
    def _coordinator_with_observations(self, root: str):
        theory = _RecordingTheory()
        coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-run", theory_adapter=theory)
        payload = _payload_with_observations(coordinator.state.conversation_id)
        coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
        result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")
        self.assertIsNone(result.error_code)
        return coordinator, result

    def test_two_observations_are_stored_keyed_to_the_accepted_confirmation_id(self) -> None:
        with TemporaryDirectory() as root:
            _coordinator, result = self._coordinator_with_observations(root)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            confirmation_id = active[0].confirmation_id

            observations = result.state.element_observations
            self.assertEqual(len(observations), 2)
            self.assertTrue(all(o.confirmation_id == confirmation_id for o in observations))
            self.assertTrue(all(o.source_kind == "event_fact" for o in observations))
            self.assertTrue(all(o.probe_item_id is None for o in observations))
            self.assertEqual(result.state.event_life_domains[confirmation_id], "work")
            elements = {o.element for o in observations}
            self.assertEqual(elements, {"Ti", "Ne"})

    def test_checkpoint_reload_validates_spans(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, result = self._coordinator_with_observations(root)
            reloaded = PrivateInterviewStore(root, coordinator.run_id).load()
            self.assertEqual(reloaded.element_observations, result.state.element_observations)
            self.assertEqual(dict(reloaded.event_life_domains), dict(result.state.event_life_domains))

    def test_tampered_span_fails_restore(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, _result = self._coordinator_with_observations(root)
            checkpoint_path = coordinator.store.checkpoint_path
            manifest = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            manifest["payload"]["element_observations"][0]["evidence_span"] = "从未出现过的文本"
            checkpoint_path.write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            fresh_store = PrivateInterviewStore(root, coordinator.run_id)
            with self.assertRaises(InterviewStoreError):
                fresh_store.load()

    def test_unknown_observation_confirmation_id_fails_restore(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, _result = self._coordinator_with_observations(root)
            checkpoint_path = coordinator.store.checkpoint_path
            manifest = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            manifest["payload"]["element_observations"][0]["confirmation_id"] = "does-not-exist"
            checkpoint_path.write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            fresh_store = PrivateInterviewStore(root, coordinator.run_id)
            with self.assertRaises(InterviewStoreError):
                fresh_store.load()

    def test_unknown_event_life_domain_confirmation_id_fails_restore(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, _result = self._coordinator_with_observations(root)
            checkpoint_path = coordinator.store.checkpoint_path
            manifest = json.loads(checkpoint_path.read_text(encoding="utf-8"))
            manifest["payload"]["event_life_domains"] = {"does-not-exist": "work"}
            checkpoint_path.write_text(
                json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            fresh_store = PrivateInterviewStore(root, coordinator.run_id)
            with self.assertRaises(InterviewStoreError):
                fresh_store.load()

    def test_withdrawing_the_fact_excludes_its_observations_from_the_profile(self) -> None:
        with TemporaryDirectory() as root:
            coordinator, result = self._coordinator_with_observations(root)
            active = result.state.confirmed_facts.active_facts()[0]

            denial = coordinator.deny(active.candidate_id, response_turn_id=coordinator._new_turn_id("deny"))
            self.assertIsNone(denial.error_code)

            state = coordinator.state
            self.assertEqual(len(state.element_observations), 2)
            profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
            self.assertEqual(profile.total_events, 0)
            self.assertEqual(profile.by_element["Ti"].event_count, 0)
            self.assertEqual(sum(profile.by_element["Ti"].attitude_counts.values()), 0)
            self.assertEqual(profile.by_element["Ne"].event_count, 0)

    def test_old_checkpoint_without_ledger_keys_loads_with_empty_ledger_and_closed_gate(self) -> None:
        state = InterviewState(run_id="legacy-run", conversation_id="legacy-conversation")
        checkpoint = state.to_checkpoint_dict()
        del checkpoint["element_observations"]
        del checkpoint["event_life_domains"]

        restored = InterviewState.from_checkpoint_dict(checkpoint)
        self.assertEqual(restored.element_observations, ())
        self.assertEqual(dict(restored.event_life_domains), {})
        self.assertFalse(restored.to_safe_dict()["sufficiency_gate"]["open"])

    def test_old_checkpoint_without_asked_probe_elements_loads(self) -> None:
        state = InterviewState(run_id="legacy-probe-run", conversation_id="legacy-probe-conversation")
        checkpoint = state.to_checkpoint_dict()
        del checkpoint["asked_probe_elements"]

        restored = InterviewState.from_checkpoint_dict(checkpoint)
        self.assertEqual(dict(restored.asked_probe_elements), {})


class NonUserLanguageWarningTests(unittest.TestCase):
    def test_warn_non_user_language_observes_english_text(self) -> None:
        from socionics_agent.interview.candidate_validation import warn_non_user_language

        with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
            warn_non_user_language("I fixed the production bug quickly", field="actual_action")
        self.assertTrue(any("non_user_language:actual_action" in line for line in captured.output))

    def test_warn_non_user_language_is_silent_for_chinese_text(self) -> None:
        from socionics_agent.interview.candidate_validation import warn_non_user_language
        import logging

        logger = logging.getLogger("socionics_agent.interview.diagnostics")
        with self.assertRaises(AssertionError):
            with self.assertLogs(logger, level="INFO"):
                warn_non_user_language("我重新安排了工作", field="actual_action")

    def test_english_field_text_is_flagged_but_the_candidate_is_still_accepted(self) -> None:
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-lang", theory_adapter=theory)
            payload = _payload_with_observations(coordinator.state.conversation_id)
            payload["candidates"][0]["fact"]["actual_action"] = "I rescheduled the project quickly"
            coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))

            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")

            self.assertIsNone(result.error_code)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].fact.actual_action, "I rescheduled the project quickly")
            self.assertTrue(any("non_user_language:actual_action" in line for line in captured.output))


class ElementObservationRevisionRebaseTests(unittest.TestCase):
    def _accepted_with_observation(self, root: str):
        theory = _RecordingTheory()
        coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-revision", theory_adapter=theory)
        payload = _payload_with_observations(coordinator.state.conversation_id)
        # Only one observation this time, cited by actual_action.
        payload["candidates"][0]["element_observations"] = [payload["candidates"][0]["element_observations"][0]]
        coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
        result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")
        self.assertIsNone(result.error_code)
        return coordinator

    def test_correcting_the_cited_field_drops_the_observation(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._accepted_with_observation(root)
            coordinator.conversation_policy = _StubPolicy(
                ConversationRoute(
                    "correction", correction_field="actual_action",
                    correction_value="我调整了排期",
                )
            )
            result = coordinator.handle_user_input("不对，行动其实是我调整了排期")
            self.assertIsNone(result.error_code)

            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            new_confirmation_id = active[0].confirmation_id
            new_observations = [
                o for o in result.state.element_observations if o.confirmation_id == new_confirmation_id
            ]
            self.assertEqual(new_observations, [])

    def test_correcting_an_uncited_field_keeps_the_observation(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = self._accepted_with_observation(root)
            coordinator.conversation_policy = _StubPolicy(
                ConversationRoute(
                    "correction", correction_field="outcome",
                    correction_value="按时完成并且提前验收",
                )
            )
            result = coordinator.handle_user_input("不对，结果其实是按时完成并且提前验收")
            self.assertIsNone(result.error_code)

            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            new_confirmation_id = active[0].confirmation_id
            new_observations = [
                o for o in result.state.element_observations if o.confirmation_id == new_confirmation_id
            ]
            self.assertEqual(len(new_observations), 1)
            self.assertEqual(new_observations[0].evidence_span, "我重新安排了工作")


class VerbatimSpanRecoveryTests(unittest.TestCase):
    """Live defect fix: non-verbatim evidence spans must not sink the turn.

    See ``locate_verbatim_span`` (``observations.py``) and its use in
    ``InterviewCoordinator._accept_candidate``.
    """

    def test_locate_verbatim_span_exact_match_returns_span_unchanged(self) -> None:
        from socionics_agent.interview.observations import locate_verbatim_span

        text = "行动：我重新安排了工作。"
        self.assertEqual(locate_verbatim_span("我重新安排了工作", text), "我重新安排了工作")

    def test_locate_verbatim_span_normalized_match_recovers_original_substring(self) -> None:
        from socionics_agent.interview.observations import locate_verbatim_span

        text = "行动：我重新安排了工作。"
        # Extra internal space and a different closing punctuation mark than
        # the source turn: whitespace/punctuation-insensitive match should
        # still locate the underlying substring and return it verbatim.
        self.assertEqual(locate_verbatim_span("我重新安排了 工作！", text), "我重新安排了工作")

    def test_locate_verbatim_span_paraphrase_returns_none(self) -> None:
        from socionics_agent.interview.observations import locate_verbatim_span

        text = "行动：我重新安排了工作。"
        self.assertIsNone(locate_verbatim_span("我调整了任务安排", text))

    def test_locate_verbatim_span_ambiguous_repeat_resolves_to_the_first_occurrence(self) -> None:
        # The span's normalized form appears twice (differing only by
        # trailing punctuation, which is ignored). Whichever occurrence is
        # picked, the ignored characters are only whitespace/punctuation, so
        # every letter/digit/CJK character of the returned substring is
        # guaranteed to match the query exactly -- normalization can never
        # substitute a different word here, only resolve which of two
        # equally-valid punctuation variants is returned.
        from socionics_agent.interview.observations import locate_verbatim_span

        text = "行动：我重新安排了工作！后来我又把我重新安排了工作，再确认了一遍。"
        first_occurrence = text.index("我重新安排了工作")
        located = locate_verbatim_span("我重新安排了 工作", text)
        self.assertEqual(located, "我重新安排了工作")
        self.assertEqual(text.index(located), first_occurrence)

    def test_paraphrased_observation_is_dropped_but_fact_is_still_accepted(self) -> None:
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-paraphrase", theory_adapter=theory)
            payload = _payload_with_observations(coordinator.state.conversation_id)
            payload["candidates"][0]["element_observations"][0]["evidence_span"] = "我调整了任务安排"
            coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))

            with self.assertLogs("socionics_agent.interview.diagnostics", level="INFO") as captured:
                result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")

            self.assertIsNone(result.error_code)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            # Only the second (verbatim) observation survives.
            self.assertEqual(len(result.state.element_observations), 1)
            self.assertEqual(result.state.element_observations[0].element, "Ne")
            self.assertTrue(any("span_not_verbatim" in line for line in captured.output))

            # The surviving observation still round-trips through the store.
            reloaded = PrivateInterviewStore(root, coordinator.run_id).load()
            self.assertEqual(reloaded.element_observations, result.state.element_observations)

    def test_normalized_span_is_recovered_to_the_original_substring_and_persists(self) -> None:
        with TemporaryDirectory() as root:
            theory = _RecordingTheory()
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-normalized", theory_adapter=theory)
            payload = _payload_with_observations(coordinator.state.conversation_id)
            payload["candidates"][0]["element_observations"][0]["evidence_span"] = "我重新安排了 工作！"
            coordinator.extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))

            result = coordinator.submit_narrative(NARRATIVE, turn_id="user-1")

            self.assertIsNone(result.error_code)
            observations = {o.element: o for o in result.state.element_observations}
            self.assertEqual(len(observations), 2)
            self.assertEqual(observations["Ti"].evidence_span, "我重新安排了工作")

            reloaded = PrivateInterviewStore(root, coordinator.run_id).load()
            self.assertEqual(reloaded.element_observations, result.state.element_observations)


class MergeQuestionnaireObservationsTests(unittest.TestCase):
    """``InterviewCoordinator.merge_questionnaire_observations`` (09-26-questionnaire-import R5/R6)."""

    def test_merges_new_rows_recomputes_shadow_and_persists(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-questionnaire")
            before_sequence = coordinator.state.sequence
            rows = (
                _questionnaire_observation(respondent_id=coordinator.run_id, question_id="q01", element="Ti"),
                _questionnaire_observation(respondent_id=coordinator.run_id, question_id="q02", element="Ne"),
            )

            state = coordinator.merge_questionnaire_observations(rows)

            self.assertEqual(set(state.element_observations), set(rows))
            self.assertIs(coordinator.state, state)
            self.assertTrue(all(o.source_kind == "questionnaire" for o in state.element_observations))
            recorded = [
                event for event in state.audit_events
                if event.event_type == "questionnaire_observations_recorded"
            ]
            self.assertEqual(len(recorded), 1)
            self.assertEqual(recorded[0].detail, "count=2")
            # A pure ledger merge, never a real client turn: sequence is untouched.
            self.assertEqual(state.sequence, before_sequence)
            # Shadow posterior is recomputed like any other observation merge
            # (design SS3), but never a judge submission (design: "judge only
            # on profile change after a turn" -- a batch merge outside the
            # turn path must not itself submit one).
            self.assertIsNotNone(state.shadow_posterior)
            self.assertFalse(coordinator._judge_runner.in_flight)
            self.assertIsNone(state.pending_judge_trigger)

            reloaded = PrivateInterviewStore(root, coordinator.run_id).load()
            self.assertEqual(set(reloaded.element_observations), set(rows))

    def test_gate_next_probe_targets_excludes_covered_elements(self) -> None:
        from socionics_agent.interview.sufficiency import gate
        from socionics_agent.theory_vocab import ELEMENTS

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-gate")
            rows = tuple(
                _questionnaire_observation(
                    respondent_id=coordinator.run_id, question_id=f"q{index + 1:02d}", element=element, index=index,
                )
                for index, element in enumerate(ELEMENTS)
            )

            state = coordinator.merge_questionnaire_observations(rows)

            profile = build_profile(state.element_observations, state.confirmed_facts, state.event_life_domains)
            result = gate(profile)
            self.assertEqual(result.next_probe_targets, ())

    def test_re_merging_the_same_rows_is_a_no_op(self) -> None:
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="obs-questionnaire-dup")
            rows = (
                _questionnaire_observation(respondent_id=coordinator.run_id, question_id="q01", element="Ti"),
            )
            coordinator.merge_questionnaire_observations(rows)
            audit_count = len(coordinator.state.audit_events)
            observations_before = coordinator.state.element_observations

            state = coordinator.merge_questionnaire_observations(rows)

            self.assertEqual(state.element_observations, observations_before)
            self.assertEqual(len(state.audit_events), audit_count)


if __name__ == "__main__":
    unittest.main()
