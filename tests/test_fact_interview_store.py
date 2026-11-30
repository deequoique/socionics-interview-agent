from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from socionics_agent.interview import InterviewStoreError, PrivateInterviewStore
from socionics_agent.interview import store as store_module
from socionics_agent.interview.models import ConversationTurn, InterviewState


RUN_ID = "store-run"
CONVERSATION_ID = "conversation-1"


def _state(
    *,
    run_id: str = RUN_ID,
    conversation_id: str = CONVERSATION_ID,
    turn_texts: tuple[str, ...] = ("first narrative",),
) -> InterviewState:
    state = InterviewState(run_id=run_id, conversation_id=conversation_id)
    for sequence, text in enumerate(turn_texts, start=1):
        state = state.with_turn(
            ConversationTurn(
                turn_id=f"user-{sequence}",
                speaker="user",
                text=text,
                sequence=sequence,
                conversation_id=conversation_id,
                created_at=f"2026-09-10T00:00:{sequence:02d}+00:00",
                turn_kind="narrative",
            )
        )
    return state


def _read_json(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, value: dict[str, object]) -> None:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8") + b"\n"
    path.write_bytes(payload)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PrivateInterviewStoreTests(unittest.TestCase):
    def test_initial_save_and_load_round_trip(self) -> None:
        with TemporaryDirectory() as root:
            state = _state()
            store = PrivateInterviewStore(root, RUN_ID)

            self.assertFalse(store.exists)
            store.save(state)

            restored_store = PrivateInterviewStore(root, RUN_ID)
            restored = restored_store.load()

            self.assertEqual(restored, state)
            self.assertEqual(restored.to_checkpoint_dict(), state.to_checkpoint_dict())
            self.assertEqual(store.expected_generation, 1)
            self.assertEqual(restored_store.expected_generation, 1)
            self.assertEqual(
                restored_store.narrative_path.name,
                "narratives-00000000000000000001.json",
            )

    def test_second_instance_must_load_before_overwrite(self) -> None:
        with TemporaryDirectory() as root:
            first = PrivateInterviewStore(root, RUN_ID)
            first_state = _state()
            first.save(first_state)

            second = PrivateInterviewStore(root, RUN_ID)
            with self.assertRaisesRegex(
                InterviewStoreError,
                "load before saving an overwrite",
            ):
                second.save(_state(turn_texts=("first narrative", "second narrative")))

            self.assertIsNone(second.expected_generation)
            self.assertEqual(PrivateInterviewStore(root, RUN_ID).load(), first_state)

    def test_stale_generation_is_rejected_by_compare_and_swap(self) -> None:
        with TemporaryDirectory() as root:
            first = PrivateInterviewStore(root, RUN_ID)
            first_state = _state()
            first.save(first_state)

            stale = PrivateInterviewStore(root, RUN_ID)
            current = PrivateInterviewStore(root, RUN_ID)
            stale.load()
            current.load()

            next_state = _state(turn_texts=("first narrative", "second narrative"))
            current.save(next_state)

            with self.assertRaisesRegex(InterviewStoreError, "generation CAS conflict"):
                stale.save(next_state)

            self.assertEqual(stale.expected_generation, 1)
            self.assertEqual(PrivateInterviewStore(root, RUN_ID).load(), next_state)

    def test_failed_manifest_replace_leaves_previous_checkpoint_loadable(self) -> None:
        with TemporaryDirectory() as root:
            writer = PrivateInterviewStore(root, RUN_ID)
            first_state = _state()
            writer.save(first_state)
            writer.load()

            checkpoint_before = writer.checkpoint_path.read_bytes()
            narrative_before = writer.narrative_path.read_bytes()
            real_replace = store_module.os.replace
            replace_calls: list[tuple[Path, Path]] = []

            def replace_with_manifest_failure(source: os.PathLike[str], destination: os.PathLike[str]) -> None:
                replace_calls.append((Path(source), Path(destination)))
                if len(replace_calls) == 2:
                    raise OSError("manifest replace failed")
                real_replace(source, destination)

            with patch.object(
                store_module.os,
                "replace",
                side_effect=replace_with_manifest_failure,
            ):
                with self.assertRaisesRegex(OSError, "manifest replace failed"):
                    writer.save(_state(turn_texts=("first narrative", "second narrative")))

            self.assertEqual(len(replace_calls), 2)
            self.assertEqual(replace_calls[1][1], writer.checkpoint_path)
            self.assertEqual(writer.checkpoint_path.read_bytes(), checkpoint_before)
            self.assertEqual(writer.narrative_path.read_bytes(), narrative_before)
            self.assertEqual(writer.expected_generation, 1)
            self.assertEqual(PrivateInterviewStore(root, RUN_ID).load(), first_state)

    def test_session_directory_and_private_files_have_restricted_modes(self) -> None:
        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(_state())

            self.assertEqual(stat.S_IMODE(store.directory.stat().st_mode), 0o700)
            for path in (store.lock_path, store.checkpoint_path, store.narrative_path):
                with self.subTest(path=path.name):
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_rejects_legacy_manifest_schema(self) -> None:
        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(_state())
            manifest = _read_json(store.checkpoint_path)
            manifest["schema_version"] = "fact-gated-interview-store.v1"
            _write_json(store.checkpoint_path, manifest)

            with self.assertRaisesRegex(InterviewStoreError, "manifest schema"):
                PrivateInterviewStore(root, RUN_ID).load()

    def test_rejects_legacy_checkpoint_payload_schema(self) -> None:
        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(_state())
            manifest = _read_json(store.checkpoint_path)
            payload = manifest["payload"]
            self.assertIsInstance(payload, dict)
            payload["schema_version"] = "fact-gated-interview.v0"
            _write_json(store.checkpoint_path, manifest)

            with self.assertRaisesRegex(InterviewStoreError, "checkpoint schema"):
                PrivateInterviewStore(root, RUN_ID).load()

    def test_rejects_legacy_narrative_schema(self) -> None:
        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(_state())
            narrative = _read_json(store.narrative_path)
            narrative["schema_version"] = "fact-gated-interview-store.v1"
            _write_json(store.narrative_path, narrative)

            manifest = _read_json(store.checkpoint_path)
            manifest["narrative_sha256"] = _sha256(store.narrative_path)
            _write_json(store.checkpoint_path, manifest)

            with self.assertRaisesRegex(InterviewStoreError, "narrative schema"):
                PrivateInterviewStore(root, RUN_ID).load()

    def test_rejects_invalid_manifest_kind(self) -> None:
        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(_state())
            manifest = _read_json(store.checkpoint_path)
            manifest["manifest_kind"] = "not-a-checkpoint"
            _write_json(store.checkpoint_path, manifest)

            with self.assertRaisesRegex(InterviewStoreError, "manifest kind is invalid"):
                PrivateInterviewStore(root, RUN_ID).load()

    def test_rejects_narrative_digest_mismatch(self) -> None:
        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(_state())
            narrative = _read_json(store.narrative_path)
            turns = narrative["turns"]
            self.assertIsInstance(turns, list)
            turns[0]["text"] = "tampered narrative"
            _write_json(store.narrative_path, narrative)

            with self.assertRaisesRegex(InterviewStoreError, "integrity check failed"):
                PrivateInterviewStore(root, RUN_ID).load()

    def test_rejects_manifest_and_narrative_source_identity_mismatches(self) -> None:
        for location in ("manifest", "narrative"):
            with self.subTest(location=location), TemporaryDirectory() as root:
                store = PrivateInterviewStore(root, RUN_ID)
                store.save(_state())
                manifest = _read_json(store.checkpoint_path)

                if location == "manifest":
                    manifest["run_id"] = "other-run"
                    _write_json(store.checkpoint_path, manifest)
                    expected_message = "checkpoint identity mismatch"
                else:
                    narrative = _read_json(store.narrative_path)
                    narrative["run_id"] = "other-run"
                    _write_json(store.narrative_path, narrative)
                    manifest["narrative_sha256"] = _sha256(store.narrative_path)
                    _write_json(store.checkpoint_path, manifest)
                    expected_message = "narrative identity mismatch"

                with self.assertRaisesRegex(InterviewStoreError, expected_message):
                    PrivateInterviewStore(root, RUN_ID).load()

    def test_rejects_tampered_source_turn_digest(self) -> None:
        with TemporaryDirectory() as root:
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(_state())
            manifest = _read_json(store.checkpoint_path)
            payload = manifest["payload"]
            self.assertIsInstance(payload, dict)
            narrative_refs = payload["narrative_refs"]
            self.assertIsInstance(narrative_refs, dict)
            narrative_refs["user-1"] = "0" * 64
            _write_json(store.checkpoint_path, manifest)

            with self.assertRaisesRegex(InterviewStoreError, "narrative reference digest is invalid"):
                PrivateInterviewStore(root, RUN_ID).load()

    def test_a_populated_judgement_round_trips_through_save_and_load(self) -> None:
        """Checker-flagged gap: ``InterviewState.judgements`` must survive a
        real on-disk save/load cycle, not just ``to_dict``/``from_dict``."""

        from dataclasses import replace

        from socionics_agent import model_a
        from socionics_agent.interview.judge import Judgement, PairwiseNote

        def _pairwise(a: str, b: str) -> PairwiseNote:
            element, pos_a, pos_b = model_a.contrast(a, b)[0]
            return PairwiseNote(
                a=a, b=b, distinguishing_element=element, contrast=(pos_a, pos_b),
                evidence_observation_ids=("obs-1",),
            )

        judgement = Judgement(
            judgement_id="judgement-store-1",
            top3=(("ILE", 0.7), ("LII", 0.5), ("ESE", 0.3)),
            pairwise=(_pairwise("ILE", "LII"), _pairwise("LII", "ESE")),
            confidence=0.6,
            undecided_between=None,
            cited_observation_ids=("obs-1",),
            notes_zh="示例判断",
            source_profile_digest="digest-1",
        )
        with TemporaryDirectory() as root:
            state = replace(
                _state(),
                judgements=(judgement,),
                pending_judge_trigger="judge:digest-1",
                last_judge_attempt_digest="digest-1",
            )
            store = PrivateInterviewStore(root, RUN_ID)
            store.save(state)

            restored = PrivateInterviewStore(root, RUN_ID).load()

            self.assertEqual(restored.judgements, (judgement,))
            self.assertEqual(restored.pending_judge_trigger, "judge:digest-1")
            self.assertEqual(restored.last_judge_attempt_digest, "digest-1")
            self.assertEqual(restored, state)


class AcceptedFactVerificationTurnTests(unittest.TestCase):
    """A default acceptance records a system, not user, verification turn."""

    def test_checkpoint_with_a_default_acceptance_turn_loads(self) -> None:
        from socionics_agent.interview.orchestrator import InterviewCoordinator
        from tests.test_fact_interview import NARRATIVE

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="accept-store-run")
            coordinator.submit_narrative(NARRATIVE)
            active = coordinator.state.confirmed_facts.active_facts()
            self.assertEqual(len(active), 1)
            acceptance_turn = next(
                turn for turn in coordinator.state.turns if turn.turn_id == active[0].verification_turn_id
            )
            self.assertEqual(acceptance_turn.speaker, "system")
            self.assertTrue(
                acceptance_turn.text.startswith("[fact_verification] accepted_by_default ")
            )

            restored = PrivateInterviewStore(root, "accept-store-run").load()

            self.assertEqual(restored.confirmed_facts.active_facts()[0].fact.outcome, "按时完成。")

    def test_checkpoint_with_a_plain_system_turn_is_rejected(self) -> None:
        from dataclasses import replace as dc_replace

        from socionics_agent.interview.orchestrator import InterviewCoordinator
        from tests.test_fact_interview import NARRATIVE

        with TemporaryDirectory() as root:
            coordinator = InterviewCoordinator(checkpoint_dir=root, run_id="accept-store-run-2")
            coordinator.submit_narrative(NARRATIVE)
            active = coordinator.state.confirmed_facts.active_facts()
            acceptance_turn_id = active[0].verification_turn_id
            tampered_turns = tuple(
                dc_replace(turn, text="[fact_verification] not_an_acceptance")
                if turn.turn_id == acceptance_turn_id
                else turn
                for turn in coordinator.state.turns
            )
            tampered_state = dc_replace(coordinator.state, turns=tampered_turns)

            with self.assertRaisesRegex(InterviewStoreError, "not a user verification turn"):
                PrivateInterviewStore(root, "accept-store-run-2")._validate_state(tampered_state)


if __name__ == "__main__":
    unittest.main()
