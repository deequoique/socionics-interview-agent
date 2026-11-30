from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import unittest
from unittest.mock import patch

import socionics_agent as package
from socionics_agent.errors import FactGateError, SchemaError, ValidationError
from socionics_agent.facts import (
    AuxiliarySignals,
    ConfirmedFacts,
    EventFact,
    FactCandidate,
    FactCandidates,
    FactVerificationRequest,
    FactVerifier,
)
from socionics_agent.inference import (
    InferenceEngine,
    InferenceState,
    QuestionPlanner,
    TheoryRulesIdentity,
)


def _candidate(candidate_id: str, *, outcome: str = "done") -> FactCandidate:
    fact = EventFact(
        event_id=f"event-{candidate_id}",
        situation="a deadline changed",
        actual_action="replanned the work",
        decision_factors=("scope", "time"),
        outcome=outcome,
        source_turns=("source-turn-1",),
        alternative_explanations=("external constraint",),
        counterevidence=("the plan changed twice",),
        evidence_grade="moderate",
        conversation_id="conversation-1",
        raw_narrative="I changed the plan after the deadline moved.",
    )
    return FactCandidate(
        candidate_id=candidate_id,
        fact=fact,
        field_confidence={"outcome": 0.9},
        extraction_confidence=0.8,
        raw_narrative="I changed the plan after the deadline moved.",
        auxiliary_signals=AuxiliarySignals(
            emotion_intensity=0.7,
            language_style="direct",
            narrative_completeness=0.9,
        ),
    )


class _CaptureRules:
    version = "rules.test.v1"

    def __init__(self) -> None:
        self.calls = 0
        self.received = ()
        self.identity = TheoryRulesIdentity(self.version, {"fixture": "capture"})

    def infer(self, facts):
        self.calls += 1
        self.received = facts
        return {
            "candidate_ranking": ["EIE"],
            "candidate_scores": {"EIE": 1.0},
            "supporting_evidence": {
                "EIE": [facts[0]["confirmation_id"]],
            },
        }


class _VolatileRules:
    version = "rules.volatile.v1"
    digest = "caller-supplied-static-digest"

    def __init__(self) -> None:
        self.calls = 0

    def infer(self, facts):
        self.calls += 1
        return {
            "candidate_ranking": ["EIE"],
            "candidate_scores": {"EIE": float(self.calls)},
            "supporting_evidence": {"EIE": [facts[0]["confirmation_id"]]},
        }


class _MutableConfigRules:
    version = "rules.mutable.v1"

    def __init__(self) -> None:
        self.config = {"weight": 1}
        self.calls = 0

    def infer(self, facts):
        self.calls += 1
        return {
            "candidate_ranking": ["EIE"],
            "candidate_scores": {"EIE": float(self.config["weight"])},
            "supporting_evidence": {"EIE": [facts[0]["confirmation_id"]]},
        }


class FactGateContractTests(unittest.TestCase):
    def test_models_round_trip_and_preserve_provenance_and_version(self) -> None:
        candidate = _candidate("candidate-1")
        candidates = FactCandidates(
            candidates=(candidate,),
            conversation_id="conversation-1",
            raw_dialogue="full private dialogue",
            auxiliary_signals=candidate.auxiliary_signals,
        )

        restored = FactCandidates.from_dict(candidates.to_dict())

        self.assertEqual(restored.to_dict(), candidates.to_dict())
        self.assertEqual(restored.candidates[0].fact.revision, 1)
        self.assertEqual(restored.candidates[0].fact.source_turns, ("source-turn-1",))
        self.assertEqual(restored.raw_dialogue, "full private dialogue")

    def test_confirm_deny_and_correct_keep_audit_history(self) -> None:
        candidate = _candidate("candidate-1")
        verifier = FactVerifier([candidate])

        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        confirmed_fact = confirmed.active_facts()[0]
        self.assertEqual(confirmed_fact.fact.verification_status, "user_confirmed")
        self.assertEqual(len(confirmed.verification_history), 1)
        self.assertEqual(
            confirmed.verification_history[0].operation_id,
            confirmed_fact.verification_operation_id,
        )

        corrected = verifier.correct(
            "candidate-1",
            {"outcome": "done after a revised deadline"},
            response_turn_id="response-2",
        )
        active = corrected.active_facts()[0]
        self.assertEqual(len(corrected.all_facts()), 2)
        self.assertEqual(active.fact.revision, 2)
        self.assertNotEqual(active.event_id, confirmed_fact.event_id)
        self.assertEqual(active.fact.outcome, "done after a revised deadline")
        self.assertEqual(active.fact.situation, confirmed_fact.fact.situation)
        self.assertEqual(active.fact.source_turns, confirmed_fact.fact.source_turns)
        self.assertEqual(active.fact.raw_narrative, confirmed_fact.fact.raw_narrative)
        self.assertEqual(corrected.superseded_confirmation_ids, (confirmed_fact.confirmation_id,))
        self.assertEqual(corrected.verification_history[1].corrected_fields, ("outcome",))

        denied = verifier.deny("candidate-1", response_turn_id="response-3")
        self.assertEqual(denied.active_facts(), ())
        self.assertEqual(denied.denied_candidate_ids, ("candidate-1",))
        self.assertEqual(len(denied.verification_history), 3)

    def test_reconfirm_after_denial_creates_a_new_fact_version_and_id(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        first = verifier.confirm("candidate-1", response_turn_id="response-1")
        verifier.deny("candidate-1", response_turn_id="response-2")

        reconfirmed = verifier.confirm("candidate-1", response_turn_id="response-3")

        active = reconfirmed.active_facts()[0]
        self.assertEqual(active.fact.revision, first.all_facts()[0].revision + 1)
        self.assertNotEqual(active.confirmation_id, first.all_facts()[0].confirmation_id)
        self.assertNotEqual(active.event_id, first.all_facts()[0].event_id)
        self.assertEqual(reconfirmed.denied_candidate_ids, ())
        self.assertEqual(len(reconfirmed.verification_history), 3)
        self.assertEqual(len(reconfirmed.all_facts()), 2)

    def test_restore_preserves_denial_history_when_no_fact_is_active(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        verifier.confirm("candidate-1", response_turn_id="response-1")
        denied = verifier.deny("candidate-1", response_turn_id="response-2")

        restored = FactVerifier.from_dict(verifier.to_dict())

        self.assertEqual(restored.confirmed_facts.to_dict(), denied.to_dict())
        self.assertEqual(restored.confirmed_facts.active_facts(), ())
        self.assertEqual(restored.confirmed_facts.denied_candidate_ids, ("candidate-1",))
        self.assertEqual(len(restored.confirmed_facts.verification_history), 2)

    def test_correction_after_denial_links_the_denied_version_in_audit(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        first = verifier.confirm("candidate-1", response_turn_id="response-1")
        verifier.deny("candidate-1", response_turn_id="response-2")

        corrected = verifier.correct(
            "candidate-1",
            {"outcome": "corrected after denial"},
            response_turn_id="response-3",
        )
        active = corrected.active_facts()[0]
        correction_operation = corrected.verification_history[-1]

        self.assertEqual(active.supersedes_confirmation_id, first.active_facts()[0].confirmation_id)
        self.assertEqual(correction_operation.previous_fact_id, first.active_facts()[0].event_id)
        self.assertEqual(corrected.denied_candidate_ids, ())
        self.assertEqual(FactVerifier.from_dict(verifier.to_dict()).confirmed_facts, corrected)

    def test_final_ledger_validation_failure_rolls_back_all_mutations(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        before = verifier.to_dict()
        original_getter = FactVerifier.confirmed_facts.fget
        calls = 0

        def failing_getter(instance):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValidationError("injected final ledger validation failure")
            return original_getter(instance)

        with patch.object(FactVerifier, "confirmed_facts", new=property(failing_getter)):
            with self.assertRaisesRegex(ValidationError, "final ledger"):
                verifier.confirm("candidate-1", response_turn_id="response-1")

        self.assertEqual(verifier.to_dict(), before)
        self.assertEqual(verifier.confirmed_facts.all_facts(), ())

    def test_correction_rejects_internal_or_unknown_fields(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        before = verifier.to_dict()

        with self.assertRaisesRegex(ValidationError, "event_id"):
            verifier.correct(
                "candidate-1",
                {"event_id": "forged-event"},
                response_turn_id="response-1",
            )
        with self.assertRaisesRegex(ValidationError, "unknown_field"):
            verifier.correct(
                "candidate-1",
                {"unknown_field": "bad"},
                response_turn_id="response-2",
            )
        with self.assertRaisesRegex(ValidationError, "at least one correction field"):
            verifier.correct("candidate-1", {}, response_turn_id="response-3")

        self.assertEqual(verifier.to_dict(), before)

    def test_correction_rejects_provenance_and_evidence_metadata_fields(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])

        for field_name in (
            "source_turns",
            "conversation_id",
            "raw_narrative",
            "evidence_grade",
        ):
            with self.subTest(field_name=field_name):
                with self.assertRaisesRegex(ValidationError, field_name):
                    verifier.correct(
                        "candidate-1",
                        {field_name: "caller-controlled"},
                        response_turn_id=f"response-{field_name}",
                    )

    def test_inline_correction_fields_reject_unknown_provenance(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])

        with self.assertRaisesRegex(ValidationError, "source_turns"):
            verifier.verify(
                None,
                {
                    "action": "correct",
                    "candidate_id": "candidate-1",
                    "source_turns": ["caller-controlled"],
                    "response_turn_id": "response-1",
                },
            )

    def test_correction_accepts_action_alias_but_stores_canonical_field(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])

        corrected = verifier.correct(
            "candidate-1",
            {"action": "took a different action"},
            response_turn_id="response-1",
        )

        self.assertEqual(corrected.active_facts()[0].fact.actual_action, "took a different action")
        self.assertEqual(corrected.verification_history[0].corrected_fields, ("actual_action",))

    def test_confirmation_requires_a_source_turn(self) -> None:
        candidate = _candidate("candidate-1")
        candidate = replace(candidate, fact=replace(candidate.fact, source_turns=()))
        verifier = FactVerifier([candidate])

        with self.assertRaisesRegex(ValidationError, "source turn"):
            verifier.confirm("candidate-1", response_turn_id="response-1")

    def test_fact_candidates_require_consistent_conversation_ids(self) -> None:
        with self.assertRaisesRegex(ValidationError, "conversation"):
            FactCandidates(
                candidates=(_candidate("candidate-1"),),
                conversation_id="conversation-2",
            )

    def test_typed_event_correction_gets_a_new_event_version(self) -> None:
        candidate = _candidate("candidate-1")
        verifier = FactVerifier([candidate])
        verifier.confirm("candidate-1", response_turn_id="response-1")

        typed_correction = EventFact(
            event_id="caller-supplied-id",
            situation=candidate.fact.situation,
            actual_action=candidate.fact.actual_action,
            decision_factors=candidate.fact.decision_factors,
            outcome="new outcome",
            source_turns=candidate.fact.source_turns,
            alternative_explanations=candidate.fact.alternative_explanations,
            counterevidence=candidate.fact.counterevidence,
            evidence_grade=candidate.fact.evidence_grade,
            conversation_id=candidate.fact.conversation_id,
            raw_narrative=candidate.fact.raw_narrative,
        )
        result = verifier.correct(
            "candidate-1",
            typed_correction,
            response_turn_id="response-2",
        )

        self.assertNotEqual(result.active_facts()[0].event_id, "caller-supplied-id")
        self.assertEqual(result.active_facts()[0].fact.outcome, "new outcome")

    def test_batch_verification_is_atomic_including_candidate_additions(self) -> None:
        verifier = FactVerifier()
        before = verifier.to_dict()
        candidates = (_candidate("candidate-1"), _candidate("candidate-2"))
        requests = (
            FactVerificationRequest(
                "confirm", "candidate-1", response_turn_id="response-1"
            ),
            FactVerificationRequest(
                "confirm", "missing-candidate", response_turn_id="response-2"
            ),
        )

        with self.assertRaisesRegex(ValidationError, "unknown fact candidate"):
            verifier.verify(
                (candidate for candidate in candidates),
                (request for request in requests),
            )

        self.assertEqual(verifier.to_dict(), before)
        self.assertEqual(verifier.candidates, ())

    def test_batch_candidate_registration_is_atomic_on_conflict(self) -> None:
        original = _candidate("candidate-1")
        changed = _candidate("candidate-1", outcome="different")
        verifier = FactVerifier([original])
        before = verifier.to_dict()

        with self.assertRaisesRegex(ValidationError, "different candidate"):
            verifier.add_candidates((candidate for candidate in (original, changed)))

        self.assertEqual(verifier.to_dict(), before)

    def test_confirmed_facts_reject_forged_or_incomplete_audit_records(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        payload = confirmed.to_dict()

        missing_history = deepcopy(payload)
        missing_history["verification_history"] = []
        missing_history["ledger_version"] = 0
        with self.assertRaisesRegex(ValidationError, "verification operation"):
            ConfirmedFacts.from_dict(missing_history)

        missing_source = deepcopy(payload)
        missing_source["facts"][0].pop("verification_turn_id")
        with self.assertRaisesRegex(ValidationError, "verification_turn_id"):
            ConfirmedFacts.from_dict(missing_source)

        forged_denial = deepcopy(payload)
        forged_denial["denied_candidate_ids"] = ["candidate-1"]
        with self.assertRaisesRegex(ValidationError, "denied candidates"):
            ConfirmedFacts.from_dict(forged_denial)

    def test_confirmed_facts_reject_two_active_versions_for_one_candidate(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        verifier.confirm("candidate-1", response_turn_id="response-1")
        corrected = verifier.correct(
            "candidate-1", {"outcome": "changed"}, response_turn_id="response-2"
        )
        payload = corrected.to_dict()
        payload["facts"][1]["supersedes_confirmation_id"] = None
        payload["verification_history"][1]["previous_fact_id"] = None
        payload["superseded_confirmation_ids"] = []

        with self.assertRaisesRegex(ValidationError, "one version per candidate"):
            ConfirmedFacts.from_dict(payload)

    def test_confirmed_facts_reject_duplicate_result_operations(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        payload = confirmed.to_dict()
        duplicate = deepcopy(payload["verification_history"][0])
        duplicate["operation_id"] = "operation-extra"
        duplicate["response_turn_id"] = "response-extra"
        payload["verification_history"].append(duplicate)
        payload["ledger_version"] = 2

        with self.assertRaisesRegex(ValidationError, "result operation"):
            ConfirmedFacts.from_dict(payload)

    def test_verifier_restore_requires_registered_candidates_for_confirmed_facts(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        verifier.confirm("candidate-1", response_turn_id="response-1")
        payload = verifier.to_dict()
        payload["candidates"] = []
        payload["candidate_statuses"] = {}

        with self.assertRaisesRegex(ValidationError, "candidate is not registered"):
            FactVerifier.from_dict(payload)

    def test_frozen_models_do_not_expose_mutable_mapping_state(self) -> None:
        confidence = {"outcome": 0.9}
        candidate = FactCandidate(
            candidate_id="candidate-1",
            fact=EventFact(
                event_id="event-1",
                situation="situation",
                actual_action="action",
                outcome="outcome",
                source_turns=("source-1",),
            ),
            field_confidence=confidence,
        )
        confidence["outcome"] = 0.1

        self.assertEqual(candidate.field_confidence["outcome"], 0.9)
        with self.assertRaises(TypeError):
            candidate.field_confidence["outcome"] = 0.1

        verifier = FactVerifier([candidate])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        state = InferenceEngine().update(confirmed)
        with self.assertRaises(TypeError):
            state.confirmed_fact_versions["forged"] = 2

    def test_inference_gate_rejects_unconfirmed_inputs_and_precomputed_rules(self) -> None:
        candidate = _candidate("candidate-1")
        engine = InferenceEngine()

        for value in (candidate, candidate.fact, candidate.auxiliary_signals, {"candidate_ranking": ["EIE"]}):
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaises(FactGateError):
                    engine.update(value)

        verifier = FactVerifier([candidate])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        with self.assertRaises(FactGateError):
            engine.update(confirmed, {"candidate_ranking": ["EIE"]})

    def test_inference_rejects_unbacked_or_stale_ranking_evidence(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")

        class MissingSupportRules:
            version = "rules.missing-support.v1"
            identity = TheoryRulesIdentity(version, {"fixture": "missing-support"})

            def infer(self, facts):
                return {"candidate_ranking": ["EIE"]}

        with self.assertRaisesRegex(FactGateError, "supporting"):
            InferenceEngine().update(confirmed, MissingSupportRules())

        class StaleSupportRules:
            version = "rules.stale-support.v1"
            identity = TheoryRulesIdentity(version, {"fixture": "stale-support"})

            def infer(self, facts):
                return {
                    "candidate_ranking": ["EIE"],
                    "candidate_scores": {"EIE": 1.0},
                    "supporting_evidence": {"EIE": ["cf_stale"]},
                }

        with self.assertRaisesRegex(ValidationError, "confirmed fact reference"):
            InferenceEngine().update(confirmed, StaleSupportRules())

    def test_inference_rejects_rankings_when_no_confirmed_facts_exist(self) -> None:
        class RankingWithoutFacts:
            version = "rules.no-facts.v1"
            identity = TheoryRulesIdentity(version, {"fixture": "no-facts"})

            def infer(self, facts):
                return {
                    "candidate_ranking": ["EIE"],
                    "supporting_evidence": {"EIE": ["cf_missing"]},
                }

        with self.assertRaises(FactGateError):
            InferenceEngine().update(ConfirmedFacts(), RankingWithoutFacts())

    def test_inference_validates_counterevidence_and_alternative_references(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        current_id = confirmed.active_facts()[0].confirmation_id

        class InvalidEvidenceRules:
            version = "rules.invalid-evidence.v1"
            identity = TheoryRulesIdentity(version, {"fixture": "invalid-evidence"})

            def infer(self, facts):
                return {
                    "candidate_ranking": ["EIE"],
                    "supporting_evidence": {"EIE": [current_id]},
                    "counterevidence": {"EIE": ["cf_stale"]},
                }

        with self.assertRaisesRegex(ValidationError, "confirmed fact reference"):
            InferenceEngine().update(confirmed, InvalidEvidenceRules())

    def test_inference_projection_excludes_narrative_and_auxiliary_signals(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        rules = _CaptureRules()

        state = InferenceEngine().update(confirmed, rules)

        self.assertTrue(rules.received)
        self.assertNotIn("raw_narrative", rules.received[0])
        self.assertNotIn("emotion_intensity", rules.received[0])
        self.assertNotIn("language_style", rules.received[0])
        self.assertEqual(state.confirmed_fact_versions, {state.confirmed_fact_ids[0]: 1})

    def test_effective_fact_digest_controls_recompute_not_ledger_counter(self) -> None:
        candidate_one = _candidate("candidate-1")
        candidate_two = _candidate("candidate-2")
        verifier = FactVerifier([candidate_one])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        rules = _CaptureRules()
        engine = InferenceEngine()

        first = engine.update(confirmed, rules)
        self.assertIs(engine.update(confirmed, rules), first)

        verifier.add_candidates(candidate_two)
        unchanged_facts = verifier.deny("candidate-2", response_turn_id="response-2")
        same_effective_input = engine.update(unchanged_facts, rules)
        self.assertIs(same_effective_input, first)
        self.assertEqual(same_effective_input.fact_ledger_digest, first.fact_ledger_digest)
        self.assertEqual(rules.calls, 1)

        corrected = verifier.correct(
            "candidate-1", {"outcome": "changed"}, response_turn_id="response-3"
        )
        recomputed = engine.update(corrected, rules)
        self.assertNotEqual(recomputed.snapshot_id, first.snapshot_id)
        self.assertNotEqual(recomputed.fact_ledger_digest, first.fact_ledger_digest)
        self.assertEqual(recomputed.recomputed_from_snapshot_id, first.snapshot_id)
        self.assertEqual(rules.calls, 2)

    def test_rule_identity_is_content_addressed_and_volatile_callbacks_are_not_cached(self) -> None:
        original_config = {"weights": {"event": 1}}
        identity = TheoryRulesIdentity("rules.identity.v1", original_config)
        original_digest = identity.digest
        original_config["weights"]["event"] = 99

        self.assertEqual(identity.config["weights"]["event"], 1)
        self.assertEqual(identity.digest, original_digest)
        with self.assertRaises(TypeError):
            identity.config["weights"]["event"] = 2

        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")

        mutable_rules = _MutableConfigRules()
        engine = InferenceEngine()
        first = engine.update(confirmed, mutable_rules)
        mutable_rules.config["weight"] = 2
        second = engine.update(confirmed, mutable_rules)
        self.assertIsNot(first, second)
        self.assertNotEqual(first.theory_rules_digest, second.theory_rules_digest)
        self.assertEqual(mutable_rules.calls, 2)

        volatile_rules = _VolatileRules()
        volatile_engine = InferenceEngine()
        volatile_first = volatile_engine.update(confirmed, volatile_rules)
        volatile_second = volatile_engine.update(confirmed, volatile_rules)
        self.assertIsNot(volatile_first, volatile_second)
        self.assertEqual(volatile_rules.calls, 2)

    def test_inference_string_validation_materializes_generators(self) -> None:
        state = InferenceState(
            snapshot_id="snapshot-1",
            confirmed_fact_ids=(),
            confirmed_fact_versions={},
            fact_ledger_version=0,
            theory_rules_version="rules.test.v1",
            theory_rules_digest="digest-1",
            unresolved_questions=(item for item in ("need one event",)),
        )

        self.assertEqual(state.unresolved_questions, ("need one event",))

    def test_question_planner_outputs_only_question_intent(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")
        state = InferenceEngine().update(confirmed)

        intent = QuestionPlanner().plan(state)

        self.assertIsInstance(intent, package.QuestionIntent)
        self.assertEqual(intent.source_inference_snapshot_id, state.snapshot_id)
        self.assertNotIn("candidate_ranking", intent.to_dict())
        self.assertNotIn("natural_language_question", intent.to_dict())

    def test_authoritative_restore_requires_schema_and_derivable_statuses(self) -> None:
        verifier = FactVerifier([_candidate("candidate-1")])
        confirmed = verifier.confirm("candidate-1", response_turn_id="response-1")

        for restored_type, payload in (
            ("confirmed facts", confirmed.to_dict()),
            ("fact verifier", verifier.to_dict()),
        ):
            missing_schema = deepcopy(payload)
            missing_schema.pop("schema_version")
            with self.subTest(restored_type=restored_type, case="missing"):
                parser = (
                    ConfirmedFacts.from_dict
                    if restored_type == "confirmed facts"
                    else FactVerifier.from_dict
                )
                with self.assertRaisesRegex(SchemaError, "schema_version"):
                    parser(missing_schema)

            wrong_schema = deepcopy(payload)
            wrong_schema["schema_version"] = "facts.v0"
            with self.subTest(restored_type=restored_type, case="wrong"):
                parser = (
                    ConfirmedFacts.from_dict
                    if restored_type == "confirmed facts"
                    else FactVerifier.from_dict
                )
                with self.assertRaisesRegex(SchemaError, "schema_version"):
                    parser(wrong_schema)

        forged_status = verifier.to_dict()
        forged_status["candidate_statuses"]["candidate-1"] = "candidate"
        with self.assertRaisesRegex(ValidationError, "not derivable"):
            FactVerifier.from_dict(forged_status)

        state = InferenceEngine().update(confirmed)
        missing_state_schema = state.to_dict()
        missing_state_schema.pop("schema_version")
        with self.assertRaisesRegex(SchemaError, "schema_version"):
            InferenceState.from_dict(missing_state_schema)

        intent = QuestionPlanner().plan(state)
        missing_intent_schema = intent.to_dict()
        missing_intent_schema.pop("schema_version")
        with self.assertRaisesRegex(SchemaError, "schema_version"):
            package.QuestionIntent.from_dict(missing_intent_schema)

    def test_public_fact_and_inference_types_are_exported(self) -> None:
        for name in (
            "EventFact",
            "FactCandidate",
            "ConfirmedFact",
            "ConfirmedFacts",
            "QuestionIntent",
            "InferenceState",
            "TheoryRulesIdentity",
        ):
            self.assertIn(name, package.__all__)
            self.assertIsNotNone(getattr(package, name))


if __name__ == "__main__":
    unittest.main()
