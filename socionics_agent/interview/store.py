"""Private, versioned persistence for fact-gated interview sessions.

The checkpoint manifest is the only commit pointer.  Each manifest points to
an immutable, versioned narrative file, so a failed manifest replacement can
leave an unreferenced narrative but cannot make the previous checkpoint point
at new text.  This module is a private-storage restore boundary: external
JSON belongs at the candidate or verification request boundaries, while a
restored ledger must still pass the typed audit and provenance checks below.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Iterator

from ..errors import SchemaError, ValidationError
from .models import INTERVIEW_SCHEMA_VERSION, ConversationTurn, InterviewState


PRIVATE_STORE_SCHEMA_VERSION = "fact-gated-interview-store.v2"
_MANIFEST_KIND = "checkpoint_manifest"
_NARRATIVE_PREFIX = "narratives-"
_NARRATIVE_SUFFIX = ".json"
_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


class InterviewStoreError(ValidationError):
    """Raised when a private interview checkpoint is missing or invalid."""


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SchemaError("interview state is not JSON-compatible") from exc


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _safe_session_id(value: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."}:
        raise ValueError("interview run_id is invalid")
    if any(
        character
        not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.:-"
        for character in value
    ):
        raise ValueError("interview run_id is invalid")
    return value


def _narrative_filename(generation: int) -> str:
    return f"{_NARRATIVE_PREFIX}{generation:020d}{_NARRATIVE_SUFFIX}"


def _write_atomic(path: Path, payload: bytes, *, mode: int = 0o600) -> None:
    """Write one private file and replace its destination atomically.

    The parent directory is prepared by :class:`PrivateInterviewStore`; this
    helper deliberately does not chmod it, because the store root belongs to
    the caller and must retain its existing permissions.
    """

    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary_path = Path(temporary)
    owned_fd = True
    try:
        os.chmod(temporary_path, mode)
        with os.fdopen(fd, "wb") as handle:
            owned_fd = False
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    except Exception:
        if owned_fd:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass
        raise


class PrivateInterviewStore:
    """Store one interview as a private checkpoint manifest plus raw turns.

    ``checkpoint.json`` is a versioned manifest containing the typed
    checkpoint payload and a reference/digest for
    ``narratives-<generation>.json``.  A store instance may create a new
    session, or it may overwrite an existing session only after ``load()`` has
    established its expected generation.  Writes are serialized with an
    advisory inter-process lock and use a compare-and-swap check on the
    manifest generation.
    """

    def __init__(self, root: str | Path, run_id: str) -> None:
        self.root = Path(root)
        self.run_id = _safe_session_id(run_id)
        self.directory = self.root / self.run_id
        self.checkpoint_path = self.directory / "checkpoint.json"
        self.lock_path = self.directory / ".store.lock"
        self._expected_generation: int | None = None
        self._committed_narrative_path: Path | None = None

    @property
    def exists(self) -> bool:
        """Whether a committed manifest exists.

        Versioned narrative files can be left orphaned after an interrupted
        save.  They are not a resumable session without the manifest pointer.
        """

        return self.checkpoint_path.exists()

    @property
    def expected_generation(self) -> int | None:
        """The generation loaded or successfully saved by this instance."""

        return self._expected_generation

    @property
    def generation(self) -> int | None:
        """Compatibility/readability alias for the instance's loaded version."""

        return self._expected_generation

    @property
    def narrative_path(self) -> Path:
        """Path of the narrative referenced by this instance's last commit.

        Before the first successful commit there is no current narrative; the
        historical path is returned only as a stable compatibility placeholder.
        """

        return self._committed_narrative_path or self.directory / "narratives.json"

    def save(self, state: InterviewState) -> None:
        """Persist ``state`` with an atomic manifest commit and CAS check."""

        checkpoint_payload = self._validate_state(state)
        narrative_payload = {
            "schema_version": PRIVATE_STORE_SCHEMA_VERSION,
            "run_id": state.run_id,
            "conversation_id": state.conversation_id,
            "generation": None,
            "turns": [turn.to_dict(include_text=True) for turn in state.turns],
        }

        with self._locked(exclusive=True):
            current = self._read_committed_unlocked()
            if current is None:
                if self._expected_generation is not None:
                    raise InterviewStoreError(
                        "interview generation CAS failed: committed checkpoint is missing"
                    )
                # A legacy narrative without a manifest is not a safe commit
                # point and must not be silently overwritten.
                if (self.directory / "narratives.json").exists():
                    raise InterviewStoreError(
                        "unsupported legacy interview narrative without manifest"
                    )
                current_generation = 0
            else:
                current_manifest, current_state, _ = current
                current_generation = current_manifest["generation"]
                if self._expected_generation is None:
                    raise InterviewStoreError(
                        "interview checkpoint exists; load before saving an overwrite"
                    )
                if self._expected_generation != current_generation:
                    raise InterviewStoreError(
                        "interview generation CAS conflict: checkpoint changed since load"
                    )
                if current_state.conversation_id != state.conversation_id:
                    raise InterviewStoreError(
                        "interview conversation identity does not match committed checkpoint"
                    )

            generation = current_generation + 1
            narrative_filename = _narrative_filename(generation)
            narrative_path = self.directory / narrative_filename
            narrative_payload["generation"] = generation
            narrative_bytes = _canonical_json(narrative_payload) + b"\n"
            manifest = {
                "schema_version": PRIVATE_STORE_SCHEMA_VERSION,
                "manifest_kind": _MANIFEST_KIND,
                "run_id": state.run_id,
                "conversation_id": state.conversation_id,
                "generation": generation,
                "narrative_generation": generation,
                "narrative_filename": narrative_filename,
                "narrative_sha256": _sha256(narrative_bytes),
                "payload": checkpoint_payload,
            }
            manifest_bytes = _canonical_json(manifest) + b"\n"

            # The narrative is immutable once named.  Only the following
            # manifest replacement makes it visible as the committed state.
            _write_atomic(narrative_path, narrative_bytes)
            _write_atomic(self.checkpoint_path, manifest_bytes)

        # Do not update in-memory commit metadata until both replacements have
        # succeeded.  An orphan narrative therefore cannot poison this object.
        self._expected_generation = generation
        self._committed_narrative_path = narrative_path

    def load(self) -> InterviewState:
        """Load the manifest-selected state and establish its CAS generation."""

        if not self.checkpoint_path.exists():
            raise InterviewStoreError("interview checkpoint is incomplete")
        with self._locked(exclusive=False):
            current = self._read_committed_unlocked()
            if current is None:  # pragma: no cover - guarded by the pre-check
                raise InterviewStoreError("interview checkpoint is incomplete")
            manifest, state, narrative_path = current

        # Only a fully validated read changes the instance's expected version
        # and current narrative pointer.
        self._expected_generation = manifest["generation"]
        self._committed_narrative_path = narrative_path
        return state

    def delete(self) -> None:
        """Remove this session's private files when explicitly requested."""

        if not self.directory.exists():
            self._expected_generation = None
            self._committed_narrative_path = None
            return

        with self._locked(exclusive=True):
            paths = [self.checkpoint_path, self.directory / "narratives.json"]
            paths.extend(self.directory.glob(f"{_NARRATIVE_PREFIX}*{_NARRATIVE_SUFFIX}"))
            for path in dict.fromkeys(paths):
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass

        self._expected_generation = None
        self._committed_narrative_path = None

    @contextmanager
    def _locked(self, *, exclusive: bool) -> Iterator[None]:
        self._ensure_session_directory(create=exclusive)
        if not self.directory.is_dir():
            raise InterviewStoreError("interview session directory is unavailable")
        if self.lock_path.is_symlink():
            raise InterviewStoreError("interview lock path must not be a symlink")

        fd: int | None = None
        try:
            fd = os.open(self.lock_path, os.O_RDWR | os.O_CREAT, 0o600)
            os.chmod(self.lock_path, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            yield
        finally:
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(fd)

    def _ensure_session_directory(self, *, create: bool) -> None:
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
            self.directory.mkdir(mode=0o700, exist_ok=True)
        elif not self.directory.is_dir():
            raise InterviewStoreError("interview checkpoint is incomplete")
        if self.directory.is_symlink():
            raise InterviewStoreError("interview session directory must not be a symlink")
        # Restrict only the session directory.  In particular, never chmod the
        # caller-selected root, which may be shared with other applications.
        os.chmod(self.directory, 0o700)

    def _read_committed_unlocked(
        self,
    ) -> tuple[dict[str, Any], InterviewState, Path] | None:
        if not self.checkpoint_path.exists():
            return None
        try:
            manifest_bytes = self.checkpoint_path.read_bytes()
            manifest_value = json.loads(manifest_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InterviewStoreError("interview checkpoint is unreadable") from exc

        if not isinstance(manifest_value, Mapping):
            raise InterviewStoreError("interview checkpoint manifest is invalid")
        manifest = dict(manifest_value)
        if manifest.get("schema_version") != PRIVATE_STORE_SCHEMA_VERSION:
            raise InterviewStoreError("unsupported interview checkpoint manifest schema")
        if manifest.get("manifest_kind") != _MANIFEST_KIND:
            raise InterviewStoreError("interview checkpoint manifest kind is invalid")
        if manifest.get("run_id") != self.run_id:
            raise InterviewStoreError("interview checkpoint identity mismatch")

        generation = manifest.get("generation")
        if (
            not isinstance(generation, int)
            or isinstance(generation, bool)
            or generation < 1
        ):
            raise InterviewStoreError("interview checkpoint generation is invalid")
        if manifest.get("narrative_generation") != generation:
            raise InterviewStoreError("interview narrative generation does not match manifest")
        narrative_filename = manifest.get("narrative_filename")
        expected_filename = _narrative_filename(generation)
        if narrative_filename != expected_filename:
            raise InterviewStoreError("interview narrative filename is invalid")
        narrative_digest = manifest.get("narrative_sha256")
        if not isinstance(narrative_digest, str) or not _HEX_DIGEST_RE.fullmatch(narrative_digest):
            raise InterviewStoreError("interview narrative digest is invalid")

        conversation_id = manifest.get("conversation_id")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise InterviewStoreError("interview checkpoint conversation identity is invalid")
        payload = manifest.get("payload")
        if not isinstance(payload, Mapping):
            raise InterviewStoreError("interview checkpoint payload is invalid")
        if payload.get("schema_version") != INTERVIEW_SCHEMA_VERSION:
            raise InterviewStoreError("unsupported interview checkpoint schema")
        if payload.get("run_id") != self.run_id or payload.get("conversation_id") != conversation_id:
            raise InterviewStoreError("interview checkpoint identity mismatch")

        narrative_path = self.directory / narrative_filename
        try:
            narrative_bytes = narrative_path.read_bytes()
            narrative_value = json.loads(narrative_bytes.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise InterviewStoreError("interview narrative is unreadable") from exc
        if narrative_digest != _sha256(narrative_bytes):
            raise InterviewStoreError("interview narrative integrity check failed")
        if not isinstance(narrative_value, Mapping):
            raise InterviewStoreError("interview narrative is invalid")
        narrative = dict(narrative_value)
        if narrative.get("schema_version") != PRIVATE_STORE_SCHEMA_VERSION:
            raise InterviewStoreError("unsupported interview narrative schema")
        if narrative.get("run_id") != self.run_id:
            raise InterviewStoreError("interview narrative identity mismatch")
        if narrative.get("conversation_id") != conversation_id:
            raise InterviewStoreError("interview narrative conversation identity mismatch")
        if narrative.get("generation") != generation:
            raise InterviewStoreError("interview narrative generation is invalid")

        raw_turns = narrative.get("turns")
        checkpoint_turns = payload.get("turns")
        if (
            isinstance(raw_turns, (str, bytes, bytearray))
            or not isinstance(raw_turns, list)
            or isinstance(checkpoint_turns, (str, bytes, bytearray))
            or not isinstance(checkpoint_turns, list)
        ):
            raise InterviewStoreError("interview narrative turns are invalid")
        try:
            turns = tuple(ConversationTurn.from_dict(item) for item in raw_turns)
            checkpoint_turn_values = tuple(
                ConversationTurn.from_dict(item) for item in checkpoint_turns
            )
        except (SchemaError, ValidationError, TypeError, ValueError) as exc:
            raise InterviewStoreError("interview narrative turn validation failed") from exc
        if len(turns) != len(checkpoint_turn_values) or any(
            narrative_turn.to_dict(include_text=False)
            != checkpoint_turn.to_dict(include_text=False)
            for narrative_turn, checkpoint_turn in zip(turns, checkpoint_turn_values)
        ):
            raise InterviewStoreError("interview narrative turn metadata does not match checkpoint")

        try:
            state = InterviewState.from_checkpoint_dict(payload, private_turns=turns)
        except (SchemaError, ValidationError, TypeError, ValueError, KeyError) as exc:
            raise InterviewStoreError("interview checkpoint validation failed") from exc
        self._validate_state(state)
        return manifest, state, narrative_path

    def _validate_state(self, state: InterviewState) -> dict[str, Any]:
        """Validate typed state and all private provenance associations."""

        if not isinstance(state, InterviewState):
            raise InterviewStoreError("interview state must be an InterviewState")
        try:
            checkpoint_payload = state.to_checkpoint_dict()
        except (SchemaError, ValidationError, TypeError, ValueError, KeyError) as exc:
            raise InterviewStoreError("interview checkpoint schema validation failed") from exc
        if not isinstance(checkpoint_payload, Mapping):
            raise InterviewStoreError("interview checkpoint payload is invalid")
        if checkpoint_payload.get("schema_version") != INTERVIEW_SCHEMA_VERSION:
            raise InterviewStoreError("unsupported interview checkpoint schema")
        if state.run_id != self.run_id or checkpoint_payload.get("run_id") != self.run_id:
            raise InterviewStoreError("interview state run_id does not match store")
        if checkpoint_payload.get("conversation_id") != state.conversation_id:
            raise InterviewStoreError("interview checkpoint conversation identity mismatch")

        turns_by_id: dict[str, ConversationTurn] = {}
        for turn in state.turns:
            if turn.turn_id in turns_by_id:
                raise InterviewStoreError("interview turn IDs must be unique")
            if turn.conversation_id != state.conversation_id:
                raise InterviewStoreError("interview turn conversation identity mismatch")
            turns_by_id[turn.turn_id] = turn

        source_turn_ids = {
            turn.turn_id for turn in state.turns if turn.is_source_turn
        }
        for turn in state.turns:
            span = turn.source_span
            if span is None:
                continue
            parent = turns_by_id.get(span.parent_turn_id)
            if (parent is None or parent.speaker != "user" or parent.turn_kind != "conversation_control"
                    or parent.sequence >= turn.sequence or span.end > len(parent.text)
                    or parent.text[span.start:span.end] != turn.text):
                raise InterviewStoreError("narrative excerpt does not match its original user message")
        refs = state.narrative_refs
        if not isinstance(refs, Mapping) or set(refs) != source_turn_ids:
            raise InterviewStoreError(
                "interview narrative references do not match private source turns"
            )
        for turn_id in source_turn_ids:
            digest = refs.get(turn_id)
            if not isinstance(digest, str) or digest != _sha256(
                turns_by_id[turn_id].text.encode("utf-8")
            ):
                raise InterviewStoreError("interview narrative reference digest is invalid")

        progress = state.progress
        if (set(progress.suspended_candidate_ids) & set(state.pending_candidate_ids)
                or set(progress.suspended_candidate_ids) - {c.candidate_id for c in state.candidates}
                or set(progress.suspended_candidate_ids) & {f.candidate_id for f in state.confirmed_facts.active_facts()}):
            raise InterviewStoreError("invalid suspended candidate scope")
        drafts = progress.suspended_drafts + progress.completed_drafts + ((progress.draft,) if progress.draft else ())
        for draft in drafts:
            if any(source not in source_turn_ids for source in draft.source_turns):
                raise InterviewStoreError("draft cites a non-narrative source")
        if progress.requested_field is not None and (
            progress.draft is None or progress.requested_field not in progress.draft.missing_fields
        ):
            raise InterviewStoreError("draft question does not match missing fields")
        binding = progress.confirmation
        if binding is not None:
            candidate = next((c for c in state.pending_candidates if c.candidate_id == binding.candidate_id), None)
            if (candidate is None or candidate.missing_fields or candidate.candidate_kind != "event_fact"
                    or not binding.matches(candidate) or state.status != "awaiting_confirmation"
                    or not state.turns or state.turns[-1].turn_id != binding.presentation_turn_id
                    or state.turns[-1].speaker != "assistant" or state.last_response_kind != "fact_confirmation"):
                raise InterviewStoreError("invalid confirmation presentation binding")
            from .renderer import ConversationRenderer
            expected = ConversationRenderer().render_confirmation((candidate,), state.conversation_context,
                                                                   presentation_version=binding.presentation_version)
            if state.turns[-1].text != expected.text:
                raise InterviewStoreError("confirmation presentation does not match bound content")
        if progress.recent_candidate_id is not None and progress.recent_candidate_id not in {c.candidate_id for c in state.candidates}:
            raise InterviewStoreError("unknown recent candidate")

        candidate_by_id: dict[str, Any] = {}
        for candidate in state.candidates:
            if candidate.candidate_id in candidate_by_id:
                raise InterviewStoreError("interview fact candidate IDs must be unique")
            candidate_by_id[candidate.candidate_id] = candidate
            self._validate_fact_sources(
                candidate.fact,
                source_turn_ids,
                state.conversation_id,
                f"fact candidate {candidate.candidate_id}",
            )

        confirmed = state.confirmed_facts
        for candidate_id in confirmed.denied_candidate_ids:
            if candidate_id not in candidate_by_id:
                raise InterviewStoreError("interview denied candidate is not registered")

        operations_by_id = {
            operation.operation_id: operation
            for operation in confirmed.verification_history
        }
        used_verification_turns: set[str] = set()
        for operation in confirmed.verification_history:
            if operation.candidate_id not in candidate_by_id:
                raise InterviewStoreError(
                    "interview verification operation candidate is not registered"
                )
            self._require_verification_turn(
                operation.response_turn_id,
                turns_by_id,
                state.conversation_id,
                "interview verification response turn",
            )
            if operation.response_turn_id in used_verification_turns:
                raise InterviewStoreError(
                    "interview verification response turns must be unique"
                )
            used_verification_turns.add(operation.response_turn_id)

        for fact in confirmed.all_facts():
            candidate = candidate_by_id.get(fact.candidate_id)
            if candidate is None:
                raise InterviewStoreError("interview confirmed fact candidate is not registered")
            self._validate_fact_sources(
                fact.fact,
                source_turn_ids,
                state.conversation_id,
                f"confirmed fact {fact.confirmation_id}",
            )
            for field_name in (
                "source_turns",
                "conversation_id",
                "raw_narrative",
                "evidence_grade",
            ):
                if getattr(fact.fact, field_name) != getattr(candidate.fact, field_name):
                    raise InterviewStoreError(
                        f"confirmed fact {field_name} does not match candidate provenance"
                    )
            operation = operations_by_id.get(fact.verification_operation_id)
            if operation is None:
                raise InterviewStoreError("confirmed fact is missing its verification operation")
            self._require_verification_turn(
                fact.verification_turn_id,
                turns_by_id,
                state.conversation_id,
                "confirmed fact verification turn",
            )
            if fact.verification_turn_id != operation.response_turn_id:
                raise InterviewStoreError("confirmed fact verification turn does not match operation")

        confirmed_fact_by_confirmation_id = {fact.confirmation_id: fact for fact in confirmed.all_facts()}
        for observation in state.element_observations:
            if observation.source_kind == "event_fact":
                fact = confirmed_fact_by_confirmation_id.get(observation.confirmation_id)
                if fact is None:
                    raise InterviewStoreError("element observation confirmation id is unavailable")
                source_texts = [
                    turns_by_id[turn_id].text for turn_id in fact.fact.source_turns if turn_id in turns_by_id
                ]
                if not any(observation.evidence_span in text for text in source_texts):
                    raise InterviewStoreError("element observation evidence span is not a source turn substring")
            elif observation.source_kind == "reflective_probe":
                # reflective_probe: no owning fact -- anchored to a user turn instead
                # (design.md's Amendment).
                anchor = turns_by_id.get(observation.anchor_turn_id)
                if (
                    anchor is None
                    or anchor.speaker != "user"
                    or anchor.turn_kind not in {"narrative", "conversation_control"}
                    or observation.evidence_span not in anchor.text
                ):
                    raise InterviewStoreError("reflective element observation anchor turn is invalid")
            else:
                # questionnaire (09-26-questionnaire-import): also no owning
                # fact, but ``anchor_turn_id`` names a source ``question_id``
                # from the private import, never a live interview turn --
                # there is nothing in ``state.turns`` to cross-check it
                # against. Its span was already verified verbatim against
                # the imported answer's own text at extraction time
                # (``ElementObservation.__post_init__`` already enforces the
                # shape: non-empty ``anchor_turn_id``, ``confirmation_id is
                # None``); restore has nothing further to validate here.
                pass
        if set(state.event_life_domains) - set(confirmed_fact_by_confirmation_id):
            raise InterviewStoreError("event life domain references an unknown confirmation id")
        if set(state.pending_observation_ids) - set(confirmed_fact_by_confirmation_id):
            raise InterviewStoreError("pending observation id references an unknown confirmation id")

        inference = state.inference_state
        if inference is not None:
            active = state.confirmed_facts.active_facts()
            active_ids = tuple(item.confirmation_id for item in active)
            active_versions = {
                item.confirmation_id: item.revision for item in active
            }
            if tuple(inference.confirmed_fact_ids) != active_ids:
                raise InterviewStoreError("inference snapshot confirmed fact IDs are stale")
            if dict(inference.confirmed_fact_versions) != active_versions:
                raise InterviewStoreError("inference snapshot confirmed fact versions are stale")
            if inference.fact_ledger_version != confirmed.ledger_version:
                raise InterviewStoreError("inference snapshot ledger version is stale")
            expected_ledger_digest = _sha256(
                _canonical_json(
                    {"facts": [item.inference_dict() for item in active]}
                )
            )
            if inference.fact_ledger_digest != expected_ledger_digest:
                raise InterviewStoreError("inference snapshot ledger digest is stale")
            if state.question_intent is not None and (
                state.question_intent.source_inference_snapshot_id
                != inference.snapshot_id
            ):
                raise InterviewStoreError("question intent does not match inference snapshot")
        elif state.question_intent is not None:
            raise InterviewStoreError("question intent requires an inference snapshot")

        return dict(checkpoint_payload)

    @staticmethod
    def _validate_fact_sources(
        fact: Any,
        source_turn_ids: set[str],
        conversation_id: str,
        label: str,
    ) -> None:
        if fact.conversation_id != conversation_id:
            raise InterviewStoreError(f"{label} conversation identity does not match interview")
        sources = tuple(fact.source_turns)
        if not sources:
            raise InterviewStoreError(f"{label} requires at least one source turn")
        if len(sources) != len(set(sources)):
            raise InterviewStoreError(f"{label} source turns must be unique")
        if any(turn_id not in source_turn_ids for turn_id in sources):
            raise InterviewStoreError(f"{label} source turn is unavailable")

    @staticmethod
    def _require_verification_turn(
        turn_id: str | None,
        turns_by_id: Mapping[str, ConversationTurn],
        conversation_id: str,
        label: str,
    ) -> ConversationTurn:
        if turn_id is None or turn_id not in turns_by_id:
            raise InterviewStoreError(f"{label} is unavailable")
        turn = turns_by_id[turn_id]
        is_user_verification = turn.speaker == "user"
        is_default_acceptance = turn.speaker == "system" and turn.text.startswith(
            "[fact_verification] accepted_by_default "
        )
        if (
            turn.conversation_id != conversation_id
            or turn.turn_kind != "verification"
            or not (is_user_verification or is_default_acceptance)
        ):
            raise InterviewStoreError(f"{label} is not a user verification turn")
        return turn


__all__ = ["InterviewStoreError", "PRIVATE_STORE_SCHEMA_VERSION", "PrivateInterviewStore"]
