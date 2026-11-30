"""Checkpoint persistence for the provider-neutral tool loop.

The store is intentionally small: a run has one atomically replaced latest
snapshot, while the snapshot's state contains the immutable tool-call and
checkpoint history.  No provider SDK or database is required for the pilot.
"""

from __future__ import annotations

from copy import deepcopy
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Protocol

from .errors import ValidationError
from .schemas import Checkpoint


_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class CheckpointStore(Protocol):
    """Minimal persistence seam used by :class:`ToolExecutor` and the loop."""

    def save(self, checkpoint: Checkpoint) -> None:
        """Atomically save a checkpoint."""

    def load(self, run_id: str) -> Checkpoint | None:
        """Load the latest checkpoint for a run, if it exists."""


def _validate_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ValidationError("invalid run_id for checkpoint path")
    return run_id


class AtomicCheckpointStore:
    """Filesystem-backed latest-checkpoint store using ``os.replace``.

    A temporary file is created in the destination directory, flushed and
    fsynced, then atomically renamed.  A stale checkpoint cannot overwrite a
    newer sequence number, which is useful when a caller resumes after a
    process interruption.
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def path_for(self, run_id: str) -> Path:
        return self.directory / f"{_validate_run_id(run_id)}.checkpoint.json"

    def save(self, checkpoint: Checkpoint) -> None:
        path = self.path_for(checkpoint.run_id)
        if path.exists():
            try:
                existing = self._read(path)
            except (OSError, json.JSONDecodeError, ValidationError) as exc:
                raise ValidationError("existing checkpoint is unreadable") from exc
            if existing.sequence > checkpoint.sequence:
                raise ValidationError("checkpoint sequence would move backwards")
            if existing.sequence == checkpoint.sequence:
                if existing.to_dict(include_reasoning=True) == checkpoint.to_dict(include_reasoning=True):
                    return
                raise ValidationError("checkpoint sequence collision")

        payload = json.dumps(
            checkpoint.to_dict(include_reasoning=True),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{checkpoint.run_id}.",
            suffix=".tmp",
            dir=self.directory,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
            # Best-effort directory fsync; not all test filesystems expose a
            # directory descriptor, and the rename itself remains atomic.
            try:
                directory_fd = os.open(self.directory, os.O_RDONLY)
            except OSError:
                directory_fd = None
            if directory_fd is not None:
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()

    def load(self, run_id: str) -> Checkpoint | None:
        path = self.path_for(run_id)
        if not path.exists():
            return None
        checkpoint = self._read(path)
        if checkpoint.run_id != run_id:
            raise ValidationError("checkpoint run_id does not match requested run")
        return checkpoint

    def load_latest(self, run_id: str) -> Checkpoint | None:
        return self.load(run_id)

    latest = load_latest

    @staticmethod
    def _read(path: Path) -> Checkpoint:
        value = json.loads(path.read_text(encoding="utf-8"))
        return Checkpoint.from_dict(value)


class InMemoryCheckpointStore:
    """Deterministic store for tests and callers that do not need disk I/O."""

    def __init__(self) -> None:
        self._checkpoints: dict[str, Checkpoint] = {}

    def save(self, checkpoint: Checkpoint) -> None:
        existing = self._checkpoints.get(checkpoint.run_id)
        if existing is not None and existing.sequence > checkpoint.sequence:
            raise ValidationError("checkpoint sequence would move backwards")
        if existing is not None and existing.sequence == checkpoint.sequence:
            if existing.to_dict(include_reasoning=True) == checkpoint.to_dict(include_reasoning=True):
                return
            raise ValidationError("checkpoint sequence collision")
        # Checkpoint contains mutable RunState lists.  Round-tripping through
        # the public serializer gives the store an independent snapshot and
        # exercises the same contract as filesystem persistence.
        self._checkpoints[checkpoint.run_id] = Checkpoint.from_dict(
            deepcopy(checkpoint.to_dict(include_reasoning=True))
        )

    def load(self, run_id: str) -> Checkpoint | None:
        checkpoint = self._checkpoints.get(run_id)
        if checkpoint is None:
            return None
        return Checkpoint.from_dict(deepcopy(checkpoint.to_dict(include_reasoning=True)))

    def load_latest(self, run_id: str) -> Checkpoint | None:
        return self.load(run_id)

    latest = load_latest


# Friendly aliases for callers that prefer an explicit backend name.
FileCheckpointStore = AtomicCheckpointStore
JsonCheckpointStore = AtomicCheckpointStore


__all__ = [
    "AtomicCheckpointStore",
    "CheckpointStore",
    "FileCheckpointStore",
    "InMemoryCheckpointStore",
    "JsonCheckpointStore",
]
