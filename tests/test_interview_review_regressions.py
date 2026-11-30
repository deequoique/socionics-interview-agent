from copy import deepcopy
from dataclasses import replace
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from socionics_agent.interview.extractor import (
    FACT_EXTRACTION_JSON_SCHEMA, DeterministicFactExtractor, DeterministicFactProvider, _deterministic_payload,
)
from socionics_agent.interview.candidate_validation import validate_provider_payload
from socionics_agent.errors import SchemaError
from socionics_agent.facts import FactCandidate, FactCandidates
from socionics_agent.interview.models import ConversationTurn, Dialogue, InterviewState
from socionics_agent.interview.orchestrator import InterviewCoordinator
from socionics_agent.interview.progress import ConversationProgress
from tests.test_fact_interview import NARRATIVE, _RecordingTheory


def _settle_pending_observations(coordinator, *, attempts=200, delay=0.005):
    """Drain the background observation runner until nothing is left pending.

    The deterministic observation extractor resolves near-instantly, but its
    worker thread's completion is still racy against the test's own control
    flow; bound-poll it so a checkpoint snapshot taken right after this call
    is stable regardless of scheduling.
    """
    for _ in range(attempts):
        coordinator._drain_observation_runner()
        if not coordinator.state.pending_observation_ids:
            return
        time.sleep(delay)


class InterviewReviewRegressionTests(unittest.TestCase):
    def coordinator(self, root):
        self.theory = _RecordingTheory()
        return InterviewCoordinator(checkpoint_dir=root, run_id="review", theory_adapter=self.theory)

    @staticmethod
    def _seed_pending_candidate(coordinator, *, turn_id="seed-1", text=NARRATIVE):
        """Seed one pending candidate directly (legacy explicit-API path).

        ``submit_narrative`` now accepts a complete event immediately
        (present-and-continue); several regressions here specifically cover
        the explicit confirm/deny/correct API and topic-suspend behavior
        against a candidate that is still pending, so it is seeded directly
        through the verifier instead.
        """
        turn = ConversationTurn(
            turn_id=turn_id, speaker="user", text=text,
            sequence=coordinator.state.sequence + 1, conversation_id=coordinator.state.conversation_id,
        )
        dialogue = Dialogue(coordinator.state.conversation_id, (turn,))
        extracted = coordinator.extractor.extract(dialogue)
        candidate = extracted.candidates[0]
        verifier = coordinator._verifier_from_state(coordinator.state)
        verifier.add_candidates(FactCandidates(candidates=(candidate,), conversation_id=coordinator.state.conversation_id))
        state = coordinator.state.with_turn(turn)
        state = replace(
            state, candidates=verifier.candidates,
            pending_candidate_ids=state.pending_candidate_ids + (candidate.candidate_id,),
            status="awaiting_confirmation",
        )
        coordinator._commit(state, verifier)
        return candidate

    def test_malformed_partial_candidate_is_rejected_before_state_mutation(self):
        changes = [
            lambda c: c.pop("candidate_id"),
            lambda c: c.update(field_confidence="invalid"),
            lambda c: c.update(field_confidence=["invalid"]),
            lambda c: c.update(field_confidence={"outcome": 3}),
            lambda c: c.update(extraction_confidence=True),
            lambda c: c.update(confirmation_questions="invalid"),
            lambda c: c["fact"].update(situation=123),
            lambda c: c["fact"].pop("event_id"),
            lambda c: (c.pop("candidate_id"), c.update(field_confidence="invalid")),
            lambda c: c.pop("candidate_kind"),
            lambda c: c["fact"].update(unsupported="must not be ignored"),
        ]
        for change in changes:
            with self.subTest(change=change), TemporaryDirectory() as root:
                payload = _deterministic_payload("我买了键盘", "user", "conversation_review")
                change(payload["candidates"][0])
                extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
                coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="review", extractor=extractor)
                before = coordinator.state.to_checkpoint_dict()
                result = coordinator.submit_narrative("我买了键盘", turn_id="user")
                self.assertEqual(result.error_code, "fact_extraction_invalid")
                self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
                self.assertEqual(coordinator.store.load().turns[-2].text, "我买了键盘")
                self.assertFalse(coordinator.state.turns[-2].is_source_turn)
                self.assertEqual(coordinator.state.candidates, ())

    def test_provider_schema_rejects_all_recursive_missing_and_unknown_keys(self):
        def object_nodes(value, schema, path=()):
            if "anyOf" in schema:
                if value is None:
                    return
                wanted = "object" if isinstance(value, dict) else "array" if isinstance(value, list) else None
                schema = next((item for item in schema["anyOf"] if item.get("type") == wanted), None)
                if schema is None:
                    return
            if isinstance(value, dict):
                yield path, schema
                for key, child in value.items():
                    yield from object_nodes(child, schema["properties"][key], path + (key,))
            elif isinstance(value, list):
                for index, child in enumerate(value):
                    yield from object_nodes(child, schema["items"], path + (index,))

        for text in ("我买了键盘", NARRATIVE):
            payload = _deterministic_payload(text, "user", "conversation_review")
            validate_provider_payload(payload, FACT_EXTRACTION_JSON_SCHEMA)
            for path, schema in object_nodes(payload, FACT_EXTRACTION_JSON_SCHEMA):
                self.assertFalse(schema["additionalProperties"])
                for missing in (*schema["required"], None):
                    with self.subTest(partial=text != NARRATIVE, path=path, missing=missing):
                        malformed = deepcopy(payload)
                        node = malformed
                        for key in path:
                            node = node[key]
                        if missing is None:
                            node["unsupported"] = "must reject"
                        else:
                            del node[missing]
                        with self.assertRaises(SchemaError):
                            validate_provider_payload(malformed, FACT_EXTRACTION_JSON_SCHEMA)

    def test_full_provider_schema_runs_before_normalization_for_complete_candidates(self):
        with TemporaryDirectory() as root:
            payload = _deterministic_payload(NARRATIVE, "user", "conversation_review")
            payload["candidates"][0]["field_confidence"] = {"outcome": 0.9}
            extractor = DeterministicFactExtractor(DeterministicFactProvider([payload]))
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="review", extractor=extractor)
            before = coordinator.state.to_checkpoint_dict()
            result = coordinator.submit_narrative(NARRATIVE, turn_id="user")
            self.assertEqual(result.error_code, "fact_extraction_invalid")
            self.assertEqual(coordinator.state.to_checkpoint_dict()["confirmed_facts"], before["confirmed_facts"])
            self.assertEqual(coordinator.store.load().turns[-2].text, NARRATIVE)
            self.assertFalse(coordinator.state.turns[-2].is_source_turn)

    def test_structured_legacy_api_is_separate_from_provider_wire_schema(self):
        payload = _deterministic_payload(NARRATIVE, "user", "conversation_review")["candidates"][0]
        payload.pop("candidate_kind")
        payload["field_confidence"] = {"outcome": 0.9}
        candidate = FactCandidate.from_dict(payload)
        self.assertEqual(candidate.candidate_kind, "event_fact")
        class StructuredExtractor:
            def extract(self, dialogue):
                return FactCandidates(candidates=(candidate,), conversation_id=dialogue.conversation_id)
        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="review", extractor=StructuredExtractor())
            result = coordinator.submit_narrative(NARRATIVE, turn_id="user")
            self.assertIsNone(result.error_code)
            active = result.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            self.assertEqual(active[0].candidate_id, candidate.candidate_id)

    def legacy_state(self, coordinator):
        # Simulate a pre-present-and-continue checkpoint directly through
        # extraction (bypassing acceptance/inference): the candidate is
        # still pending and nothing is confirmed or inferred yet.
        turn = ConversationTurn(
            turn_id="legacy-1", speaker="user", text=NARRATIVE,
            sequence=coordinator.state.sequence + 1, conversation_id=coordinator.state.conversation_id,
        )
        dialogue = Dialogue(coordinator.state.conversation_id, (turn,))
        extracted = coordinator.extractor.extract(dialogue)
        candidate = extracted.candidates[0]
        candidate = replace(candidate, fact=replace(candidate.fact, outcome="旧版未说明结果"),
                            missing_fields=("outcome",))
        state = coordinator.state.with_turn(turn)
        legacy = replace(
            state,
            candidates=(candidate,),
            pending_candidate_ids=(candidate.candidate_id,),
            status="awaiting_confirmation",
            progress=ConversationProgress(),
        )
        payload = legacy.to_checkpoint_dict()
        payload.pop("conversation_progress")
        return InterviewState.from_checkpoint_dict(payload, private_turns=legacy.turns)

    def test_legacy_incomplete_pending_recovers_on_resume_start_and_review(self):
        for entry in ("resume", "start", "review"):
            with self.subTest(entry=entry), TemporaryDirectory() as root:
                coordinator = self.coordinator(root)
                legacy = self.legacy_state(coordinator)
                coordinator._commit(legacy, coordinator._verifier_from_state(legacy))
                if entry == "resume":
                    coordinator = InterviewCoordinator.resume(checkpoint_dir=root, run_id="review", theory_adapter=self.theory)
                    result = coordinator.start()
                elif entry == "start":
                    result = coordinator.start()
                else:
                    result = coordinator.handle_user_input("继续核对")
                self.assertIsNone(result.error_code)
                self.assertEqual(result.response.kind, "question")
                self.assertEqual(result.state.pending_candidate_ids, ())
                self.assertIsNone(result.state.progress.confirmation)
                self.assertIsNone(result.state.progress.draft.outcome)
                self.assertEqual(result.state.progress.requested_field, "outcome")
                self.assertEqual(self.theory.calls, 0)
                self.assertNotIn("旧版未说明结果", result.response.text)
                coordinator.handle_user_input("后来按时完成")
                # The recovered draft's last field completes the event; it
                # accepts immediately instead of waiting for assent. The
                # synchronous per-acceptance theory call is retired (PRD R3).
                self.assertEqual(len(coordinator.confirmed_facts.active_facts()), 1)
                self.assertEqual(self.theory.calls, 0)
                coordinator.handle_user_input("yes")
                self.assertEqual(self.theory.calls, 0)

    def test_nonobject_correction_json_is_recoverable(self):
        for payload in ("[]", "3", "null", '"text"'):
            with self.subTest(payload=payload), TemporaryDirectory() as root:
                coordinator = self.coordinator(root)
                submitted = coordinator.submit_narrative(NARRATIVE)
                cid = submitted.state.confirmed_facts.active_facts()[0].candidate_id
                _settle_pending_observations(coordinator)
                before = coordinator.state.to_checkpoint_dict()
                result = coordinator.handle_user_input(f":correct {cid} {payload}")
                self.assertEqual(result.error_code, "correction_object_required")
                self.assertEqual(coordinator.store.load().to_checkpoint_dict(), before)
                self.assertIsNone(coordinator.handle_user_input("继续核对").error_code)
                self.assertIsNone(coordinator.handle_user_input("yes").error_code)

    def test_cli_survives_nonobject_correction_and_accepts_next_command(self):
        for payload in ("[]", "3"):
            with self.subTest(payload=payload), TemporaryDirectory() as root:
                cli = InterviewCoordinator(checkpoint_dir=root, run_id="cli-review")
                submitted = cli.submit_narrative(NARRATIVE)
                cid = submitted.state.confirmed_facts.active_facts()[0].candidate_id
                env = {
                    **os.environ,
                    "SOCIONICS_INTERVIEW_ADAPTER": "fake",
                    "SOCIONICS_CHECKPOINT_DIR": root,
                }
                result = subprocess.run(
                    [sys.executable, "-m", "socionics_agent", "interview",
                     "--run-id", "cli-review", "--resume"],
                    input=f":correct {cid} {payload}\n:confirm {cid}\n:quit\n",
                    capture_output=True, text=True, cwd=Path(__file__).parents[1],
                    env=env,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                restored = InterviewCoordinator.resume(checkpoint_dir=root, run_id="cli-review")
                self.assertEqual(len(restored.confirmed_facts.active_facts()), 1)

    def test_topic_switch_suspends_a_pending_candidate_and_does_not_block_new_inference(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            # A pending candidate here comes from the legacy explicit-API
            # surface (e.g. a pre-change resumed checkpoint); the natural
            # path itself never leaves one pending.
            a = self._seed_pending_candidate(coordinator, turn_id="seed-a").candidate_id
            coordinator.handle_user_input("换个话题")
            self.assertEqual(coordinator.state.pending_candidate_ids, ())
            b_result = coordinator.submit_narrative(NARRATIVE.replace("按时", "提前"), turn_id="seed-b")
            b = b_result.state.confirmed_facts.active_facts()[0].candidate_id
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(self.theory.calls, 0)
            self.assertEqual(b_result.state.inference_status, "pending")
            self.assertEqual(b_result.response.kind, "question")
            self.assertEqual(b_result.state.progress.suspended_candidate_ids, (a,))
            self.assertEqual(b_result.state.confirmed_facts.active_facts()[0].candidate_id, b)
            coordinator = InterviewCoordinator.resume(checkpoint_dir=root, run_id="review", theory_adapter=self.theory)
            self.assertNotEqual(coordinator.start().response.kind, "fact_confirmation")
            result = coordinator.handle_user_input("继续核对")
            self.assertEqual(result.response.candidate_ids, (a,))
            self.assertEqual(result.state.progress.suspended_candidate_ids, ())
            coordinator.handle_user_input("yes")
            # The synchronous per-acceptance theory call is retired (PRD R3).
            self.assertEqual(self.theory.calls, 0)

    def test_explicit_id_api_can_verify_suspended_candidate(self):
        with TemporaryDirectory() as root:
            coordinator = self.coordinator(root)
            cid = self._seed_pending_candidate(coordinator).candidate_id
            coordinator.handle_user_input("换个话题")
            result = coordinator.confirm(cid, response_turn_id="explicit")
            self.assertIsNone(result.error_code)
            self.assertEqual(len(result.state.confirmed_facts.active_facts()), 1)
            self.assertEqual(result.state.progress.suspended_candidate_ids, ())

    def test_correction_save_rollback_from_fresh_pending_and_active_targets(self):
        # A correction now accepts its revision immediately regardless of
        # whether the target was already active or still pending; the save
        # failure must roll back durable state identically either way.
        for active in (False, True):
            with self.subTest(active=active), TemporaryDirectory() as root:
                coordinator = self.coordinator(root)
                self._seed_pending_candidate(coordinator)
                coordinator.start()
                if active:
                    coordinator.handle_user_input("yes")
                else:
                    self.assertIsNotNone(coordinator._bound_candidate())
                before = coordinator.state.to_checkpoint_dict()
                prior_theory_calls = self.theory.calls
                saved = []

                def fail_save(state):
                    saved.append(state)
                    raise OSError("failed")

                with patch.object(coordinator.store, "save", side_effect=fail_save):
                    result = coordinator.handle_user_input("不对，结果：延期了")
                self.assertEqual(result.error_code, "interview_persistence_failed")
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0].confirmed_facts.active_facts()[0].fact.outcome, "延期了")
                self.assertEqual(saved[0].audit_events[-1].event_type, "fact_accepted_by_default")
                self.assertEqual(coordinator.state.to_checkpoint_dict(), before)
                self.assertEqual(coordinator.store.load().to_checkpoint_dict(), before)
                self.assertEqual(self.theory.calls, prior_theory_calls)
