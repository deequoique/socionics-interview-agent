"""Ephemeral answer hand-offs for interrupt/resume transports.

LangGraph persists a ``Command(resume=...)`` value while it is waiting for
the interrupted node to run again.  Respondent answers must therefore never
be used as that value: even a private checkpointer can retain the pending
write before the node consumes it.  This module provides the small
process-local bridge used by the local CLI and Agent Server adapters.

The bridge is deliberately keyed by both an opaque random token and the
LangGraph ``thread_id``.  It is bounded by entry count and total answer bytes,
and consumption is atomic.  It is not a recovery store: a process restart or
an eviction invalidates an outstanding token and the caller must report a
safe resume failure.  Only the transport layer should hold the returned raw
submission; graph state receives the token and safe ID metadata.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import json
import secrets
from threading import Lock, Timer
from typing import Any, Mapping


# These limits are intentionally conservative.  ``AnswerSubmission`` already
# bounds an individual answer, while this cap prevents many concurrent Web
# resumes from turning process memory into an unbounded answer buffer.
MAX_HANDOFFS = 128
MAX_TOTAL_ANSWER_BYTES = 8 * 1024 * 1024
_TOKEN_PREFIX = "resume_"
REPLAY_CASE_TOKEN_PREFIX = "replay_"
MAX_REPLAY_CASES = 32
MAX_TOTAL_REPLAY_CASE_BYTES = 32 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _Entry:
    thread_id: str
    value: Any
    answer_bytes: int


class AnswerHandoffStore:
    """Thread-scoped, single-consumer in-memory answer hand-off store."""

    def __init__(
        self,
        *,
        max_entries: int = MAX_HANDOFFS,
        max_total_answer_bytes: int = MAX_TOTAL_ANSWER_BYTES,
        max_age_seconds: float = 120,
    ) -> None:
        if max_entries < 1 or max_total_answer_bytes < 1 or max_age_seconds <= 0:
            raise ValueError("handoff limits must be positive")
        self.max_entries = max_entries
        self.max_total_answer_bytes = max_total_answer_bytes
        self.max_age_seconds = max_age_seconds
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._expiry_timers: dict[str, Timer] = {}
        self._total_answer_bytes = 0
        self._lock = Lock()

    def _cancel_timer(self, token: str) -> None:
        timer = self._expiry_timers.pop(token, None)
        if timer is not None:
            timer.cancel()

    def _expire(self, token: str, timer: Timer) -> None:
        with self._lock:
            if self._expiry_timers.get(token) is not timer:
                return
            self._expiry_timers.pop(token, None)
            entry = self._entries.pop(token, None)
            if entry is not None:
                self._total_answer_bytes -= entry.answer_bytes

    @staticmethod
    def _size(value: Any) -> int:
        # The public AnswerSubmission validates its one-answer bound.  Keep
        # this helper generic for node/unit callers while avoiding a copy of
        # the actual text in any token or diagnostic.
        if isinstance(value, str):
            return len(value.encode("utf-8"))
        if isinstance(value, dict):
            answer = value.get("answer")
            return len(answer.encode("utf-8")) if isinstance(answer, str) else 0
        answer = getattr(value, "answer", None)
        return len(answer.encode("utf-8")) if isinstance(answer, str) else 0

    @staticmethod
    def _new_token() -> str:
        # ``secrets`` makes the token unguessable without deriving anything
        # from respondent prose (including a dictionary-testable digest).
        return _TOKEN_PREFIX + secrets.token_urlsafe(24)

    def put(self, thread_id: str, value: Any) -> str:
        """Store ``value`` and return an opaque one-shot token.

        The entry is rejected when it cannot fit the configured total budget.
        Older entries are evicted first when the count/total budget is full;
        eviction is an expected transient failure, not a persistence fallback.
        """

        if not isinstance(thread_id, str) or not thread_id:
            raise ValueError("handoff thread_id is required")
        answer_bytes = self._size(value)
        if answer_bytes > self.max_total_answer_bytes:
            raise ValueError("answer handoff is too large")
        with self._lock:
            while self._entries and (
                len(self._entries) >= self.max_entries
                or self._total_answer_bytes + answer_bytes > self.max_total_answer_bytes
            ):
                _token, old = self._entries.popitem(last=False)
                self._cancel_timer(_token)
                self._total_answer_bytes -= old.answer_bytes
            token = self._new_token()
            self._entries[token] = _Entry(thread_id, value, answer_bytes)
            self._total_answer_bytes += answer_bytes
            timer: Timer
            timer = Timer(self.max_age_seconds, lambda: self._expire(token, timer))
            timer.daemon = True
            self._expiry_timers[token] = timer
            timer.start()
            return token

    def consume(self, thread_id: str, token: str) -> Any | None:
        """Atomically consume a token for its owning thread.

        A wrong-thread token is discarded as a fail-closed action and returns
        ``None``.  This prevents token probing from retaining an answer and
        prevents an answer from crossing thread boundaries.
        """

        if not isinstance(thread_id, str) or not thread_id:
            return None
        if not isinstance(token, str) or not token.startswith(_TOKEN_PREFIX):
            return None
        with self._lock:
            entry = self._entries.pop(token, None)
            if entry is None:
                return None
            self._cancel_timer(token)
            self._total_answer_bytes -= entry.answer_bytes
            if entry.thread_id != thread_id:
                return None
            return entry.value

    def contains(self, thread_id: str, token: str) -> bool:
        """Return whether a token belongs to ``thread_id`` without reading it."""

        if not isinstance(thread_id, str) or not thread_id:
            return False
        if not isinstance(token, str) or not token.startswith(_TOKEN_PREFIX):
            return False
        with self._lock:
            entry = self._entries.get(token)
            return entry is not None and entry.thread_id == thread_id

    def discard(self, token: str, *, thread_id: str | None = None) -> None:
        """Drop a pending token, optionally only for its owning thread."""

        if not isinstance(token, str) or not token.startswith(_TOKEN_PREFIX):
            return
        with self._lock:
            entry = self._entries.get(token)
            if entry is None or (thread_id is not None and entry.thread_id != thread_id):
                return
            self._entries.pop(token, None)
            self._cancel_timer(token)
            self._total_answer_bytes -= entry.answer_bytes

    def discard_thread(self, thread_id: str) -> None:
        """Drop all outstanding hand-offs for one thread."""

        if not isinstance(thread_id, str) or not thread_id:
            return
        with self._lock:
            for token, entry in tuple(self._entries.items()):
                if entry.thread_id == thread_id:
                    self._entries.pop(token, None)
                    self._cancel_timer(token)
                    self._total_answer_bytes -= entry.answer_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


@dataclass(frozen=True, slots=True)
class _ReplayCaseEntry:
    """One process-local replay case capability.

    The case itself is deliberately retained only in this ephemeral store.
    The graph request carries ``metadata`` and the opaque token, never this
    value.  ``metadata`` is computed at insertion time so callers can rebuild
    a safe request without inspecting the answer text.
    """

    thread_id: str
    case: Any
    metadata: dict[str, Any]
    case_bytes: int


class ReplayCaseHandoffError(ValueError):
    """Safe, stable error raised when replay input cannot be recovered."""

    code = "replay_case_handoff_unavailable"

    def __init__(self, message: str = code) -> None:
        super().__init__(message)


def _serialized_case_size(value: Any) -> int:
    """Measure the complete JSON case retained by the transient store."""

    payload = (
        value.to_public_dict(include_text=True)
        if hasattr(value, "to_public_dict")
        else value
    )
    try:
        return len(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        )
    except (TypeError, ValueError) as exc:
        raise ReplayCaseHandoffError() from exc


def replay_case_metadata(value: Any) -> dict[str, Any]:
    """Return only non-answer metadata for an ``AgentCase`` value.

    Full cases are parsed through the domain schema before they enter the
    store.  Already-sanitized metadata is validated structurally here so an
    opaque token cannot be paired with arbitrary caller metadata.  Neither
    branch copies an answer's text into the returned mapping.
    """

    # Import lazily: schemas has no dependency on graph.transport, and this
    # keeps the transport module usable while the package is importing.
    from ..schemas import AgentCase, normalize_question_id

    if isinstance(value, AgentCase):
        return value.to_public_dict(include_text=False)
    if not isinstance(value, Mapping):
        raise ReplayCaseHandoffError()

    raw_answers = value.get("answers")
    # Accept a full serialized case for this helper as well, but immediately
    # normalize it through the domain schema so generated answer IDs and
    # questionnaire defaults are handled consistently.  The returned value
    # still contains metadata only.
    if isinstance(raw_answers, (list, tuple)) and any(
        isinstance(item, Mapping)
        and ("text" in item or "answer" in item)
        for item in raw_answers
    ):
        try:
            return AgentCase.from_dict(value).to_public_dict(include_text=False)
        except Exception as exc:
            raise ReplayCaseHandoffError() from exc
    if isinstance(raw_answers, Mapping):
        # The legacy mapping form is ``question_id -> answer text`` and is
        # not safe metadata.  A mapping is accepted here only when each value
        # is itself a metadata object; raw answer strings are rejected.
        converted: list[dict[str, Any]] = []
        for question_id, answer_value in raw_answers.items():
            if not isinstance(answer_value, Mapping):
                raise ReplayCaseHandoffError()
            item = dict(answer_value)
            item.setdefault("question_id", question_id)
            converted.append(item)
        raw_answers = converted
    if not isinstance(raw_answers, (list, tuple)):
        raise ReplayCaseHandoffError()
    respondent_id = value.get("respondent_id", value.get("id"))
    questionnaire_version = value.get(
        "questionnaire_version", value.get("version", "core_24q.v1")
    )
    if not isinstance(respondent_id, str) or not respondent_id.strip():
        raise ReplayCaseHandoffError()
    if not isinstance(questionnaire_version, str) or not questionnaire_version.strip():
        raise ReplayCaseHandoffError()

    metadata_answers: list[dict[str, Any]] = []
    question_ids: set[str] = set()
    answer_ids: set[str] = set()
    for item in raw_answers:
        if not isinstance(item, Mapping):
            raise ReplayCaseHandoffError()
        try:
            question_id = normalize_question_id(
                item.get("question_id", item.get("question"))
            )
        except Exception as exc:
            raise ReplayCaseHandoffError() from exc
        answer_id = item.get("answer_id", item.get("id"))
        if not isinstance(answer_id, str) or not answer_id.strip():
            raise ReplayCaseHandoffError()
        if question_id in question_ids or answer_id in answer_ids:
            raise ReplayCaseHandoffError()
        question_ids.add(question_id)
        answer_ids.add(answer_id)
        safe_answer: dict[str, Any] = {
            "answer_id": answer_id,
            "question_id": question_id,
        }
        for key in ("source_start", "source_end"):
            child = item.get(key)
            if child is not None:
                if not isinstance(child, int) or isinstance(child, bool) or child < 0:
                    raise ReplayCaseHandoffError()
                safe_answer[key] = child
        metadata_answers.append(safe_answer)
    return {
        "respondent_id": respondent_id,
        "questionnaire_version": questionnaire_version,
        "answers": metadata_answers,
    }


class ReplayCaseHandoffStore:
    """Bounded, expiring, thread-scoped replay case capability store.

    Replay needs to read several answers over the lifetime of one graph run,
    so this capability is intentionally not a one-shot value like
    :class:`AnswerHandoffStore`.  It is equivalent in safety: tokens are
    random, bound to one thread, never derived from answer text, and the
    immutable entry is removed on expiry, eviction, terminal cleanup, or a
    wrong-thread access.
    """

    def __init__(
        self,
        *,
        max_entries: int = MAX_REPLAY_CASES,
        max_total_case_bytes: int = MAX_TOTAL_REPLAY_CASE_BYTES,
        max_age_seconds: float = 120,
        max_total_answer_bytes: int | None = None,
    ) -> None:
        # ``max_total_answer_bytes`` is accepted as a compatibility alias for
        # callers that initially modeled this store after AnswerHandoffStore.
        if max_total_answer_bytes is not None:
            max_total_case_bytes = max_total_answer_bytes
        if max_entries < 1 or max_total_case_bytes < 1 or max_age_seconds <= 0:
            raise ValueError("replay case handoff limits must be positive")
        self.max_entries = max_entries
        self.max_total_case_bytes = max_total_case_bytes
        self.max_total_answer_bytes = max_total_case_bytes
        self.max_age_seconds = max_age_seconds
        self._entries: OrderedDict[str, _ReplayCaseEntry] = OrderedDict()
        self._expiry_timers: dict[str, Timer] = {}
        self._total_case_bytes = 0
        self._lock = Lock()

    @staticmethod
    def _new_token() -> str:
        return REPLAY_CASE_TOKEN_PREFIX + secrets.token_urlsafe(24)

    def _cancel_timer(self, token: str) -> None:
        timer = self._expiry_timers.pop(token, None)
        if timer is not None:
            timer.cancel()

    def _touch(self, token: str) -> None:
        """Refresh the idle TTL after a successful capability read.

        Callers invoke this while holding ``_lock``.  Refreshing on access
        lets a legitimate long replay stay alive while preserving an idle
        expiry bound for abandoned runs.
        """

        self._cancel_timer(token)
        timer: Timer
        timer = Timer(self.max_age_seconds, lambda: self._expire(token, timer))
        timer.daemon = True
        self._expiry_timers[token] = timer
        timer.start()

    def _expire(self, token: str, timer: Timer) -> None:
        with self._lock:
            if self._expiry_timers.get(token) is not timer:
                return
            self._expiry_timers.pop(token, None)
            entry = self._entries.pop(token, None)
            if entry is not None:
                self._total_case_bytes -= entry.case_bytes

    def put(self, thread_id: str, case: Any) -> str:
        if not isinstance(thread_id, str) or not thread_id:
            raise ReplayCaseHandoffError()
        try:
            from ..schemas import AgentCase

            normalized_case = (
                case
                if isinstance(case, AgentCase)
                else AgentCase.from_dict(case)
            )
        except Exception as exc:
            raise ReplayCaseHandoffError() from exc
        metadata = replay_case_metadata(normalized_case)
        case_bytes = _serialized_case_size(normalized_case)
        if case_bytes > self.max_total_case_bytes:
            raise ReplayCaseHandoffError()
        with self._lock:
            while self._entries and (
                len(self._entries) >= self.max_entries
                or self._total_case_bytes + case_bytes > self.max_total_case_bytes
            ):
                old_token, old = self._entries.popitem(last=False)
                self._cancel_timer(old_token)
                self._total_case_bytes -= old.case_bytes
            token = self._new_token()
            self._entries[token] = _ReplayCaseEntry(
                thread_id=thread_id,
                case=normalized_case,
                metadata=metadata,
                case_bytes=case_bytes,
            )
            self._total_case_bytes += case_bytes
            timer: Timer
            timer = Timer(self.max_age_seconds, lambda: self._expire(token, timer))
            timer.daemon = True
            self._expiry_timers[token] = timer
            timer.start()
            return token

    def get(self, thread_id: str, token: str) -> Any | None:
        """Read a case capability without making the case graph-visible."""

        if not isinstance(thread_id, str) or not thread_id:
            return None
        if not is_replay_case_token(token):
            return None
        with self._lock:
            entry = self._entries.get(token)
            if entry is None:
                return None
            if entry.thread_id != thread_id:
                # A token probe must not leave the entry available to another
                # caller after a failed cross-thread access.
                self._entries.pop(token, None)
                self._cancel_timer(token)
                self._total_case_bytes -= entry.case_bytes
                return None
            self._entries.move_to_end(token)
            self._touch(token)
            return entry.case

    def metadata(self, thread_id: str, token: str) -> dict[str, Any] | None:
        if not isinstance(thread_id, str) or not thread_id:
            return None
        if not is_replay_case_token(token):
            return None
        with self._lock:
            entry = self._entries.get(token)
            if entry is None:
                return None
            if entry.thread_id != thread_id:
                self._entries.pop(token, None)
                self._cancel_timer(token)
                self._total_case_bytes -= entry.case_bytes
                return None
            self._entries.move_to_end(token)
            self._touch(token)
            return dict(entry.metadata)

    def contains(self, thread_id: str, token: str) -> bool:
        return self.metadata(thread_id, token) is not None

    def discard(self, token: str, *, thread_id: str | None = None) -> None:
        if not is_replay_case_token(token):
            return
        with self._lock:
            entry = self._entries.get(token)
            if entry is None or (thread_id is not None and entry.thread_id != thread_id):
                return
            self._entries.pop(token, None)
            self._cancel_timer(token)
            self._total_case_bytes -= entry.case_bytes

    def discard_thread(self, thread_id: str) -> None:
        if not isinstance(thread_id, str) or not thread_id:
            return
        with self._lock:
            for token, entry in tuple(self._entries.items()):
                if entry.thread_id == thread_id:
                    self._entries.pop(token, None)
                    self._cancel_timer(token)
                    self._total_case_bytes -= entry.case_bytes

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


# One process-local store is shared by local runtime and the exported graph.
# The graph itself remains free of raw answers; this object is never injected
# into or serialized as GraphState.
_DEFAULT_STORE = AnswerHandoffStore()
_DEFAULT_REPLAY_CASE_STORE = ReplayCaseHandoffStore()


def put_answer_handoff(thread_id: str, value: Any) -> str:
    return _DEFAULT_STORE.put(thread_id, value)


def consume_answer_handoff(thread_id: str, token: str) -> Any | None:
    return _DEFAULT_STORE.consume(thread_id, token)


def has_answer_handoff(thread_id: str, token: str) -> bool:
    return _DEFAULT_STORE.contains(thread_id, token)


def is_answer_handoff_token(value: Any) -> bool:
    """Recognize the opaque token shape without consulting or exposing data."""

    return isinstance(value, str) and value.startswith(_TOKEN_PREFIX)


def discard_answer_handoff(token: str, *, thread_id: str | None = None) -> None:
    _DEFAULT_STORE.discard(token, thread_id=thread_id)


def discard_thread_answer_handoffs(thread_id: str) -> None:
    _DEFAULT_STORE.discard_thread(thread_id)


def is_replay_case_token(value: Any) -> bool:
    """Recognize a replay capability without inspecting its contents."""

    return (
        isinstance(value, str)
        and value.startswith(REPLAY_CASE_TOKEN_PREFIX)
        and len(value) <= 128
    )


def put_replay_case_handoff(thread_id: str, case: Any) -> str:
    return _DEFAULT_REPLAY_CASE_STORE.put(thread_id, case)


def get_replay_case_handoff(thread_id: str, token: str) -> Any | None:
    return _DEFAULT_REPLAY_CASE_STORE.get(thread_id, token)


def replay_case_handoff_metadata(thread_id: str, token: str) -> dict[str, Any] | None:
    return _DEFAULT_REPLAY_CASE_STORE.metadata(thread_id, token)


def has_replay_case_handoff(thread_id: str, token: str) -> bool:
    return _DEFAULT_REPLAY_CASE_STORE.contains(thread_id, token)


def discard_replay_case_handoff(token: str, *, thread_id: str | None = None) -> None:
    _DEFAULT_REPLAY_CASE_STORE.discard(token, thread_id=thread_id)


def discard_thread_replay_case_handoffs(thread_id: str) -> None:
    _DEFAULT_REPLAY_CASE_STORE.discard_thread(thread_id)


def prepare_replay_request(request: Mapping[str, Any], thread_id: str) -> dict[str, Any]:
    """Store a full replay case and return a checkpoint-safe request.

    This is the shared initial-input boundary for the CLI, local runtime, and
    Agent Server.  A request that already carries a live token is preserved
    after validating its thread binding; a full case is inserted once and
    replaced with metadata plus the new token.  A metadata-only request with
    no recoverable token fails closed.
    """

    if not isinstance(request, Mapping):
        raise ReplayCaseHandoffError()
    operation = request.get("operation")
    if operation not in {"tool_replay", "single_turn_replay"}:
        return dict(request)

    normalized = dict(request)
    token = normalized.get("case_token")
    if is_replay_case_token(token) and has_replay_case_handoff(thread_id, token):
        metadata = replay_case_handoff_metadata(thread_id, token)
        if metadata is None:
            raise ReplayCaseHandoffError()
        normalized["case"] = metadata
        normalized["case_token"] = token
        return normalized

    case_value = normalized.get("case")
    try:
        from ..schemas import AgentCase

        case = case_value if isinstance(case_value, AgentCase) else AgentCase.from_dict(case_value)
    except Exception as exc:
        raise ReplayCaseHandoffError() from exc
    try:
        token = put_replay_case_handoff(thread_id, case)
    except ReplayCaseHandoffError:
        raise
    normalized["case"] = case.to_public_dict(include_text=False)
    normalized["case_token"] = token
    return normalized


__all__ = [
    "AnswerHandoffStore",
    "MAX_REPLAY_CASES",
    "MAX_TOTAL_REPLAY_CASE_BYTES",
    "MAX_HANDOFFS",
    "MAX_TOTAL_ANSWER_BYTES",
    "REPLAY_CASE_TOKEN_PREFIX",
    "ReplayCaseHandoffError",
    "ReplayCaseHandoffStore",
    "consume_answer_handoff",
    "discard_answer_handoff",
    "discard_thread_answer_handoffs",
    "discard_replay_case_handoff",
    "discard_thread_replay_case_handoffs",
    "get_replay_case_handoff",
    "has_answer_handoff",
    "has_replay_case_handoff",
    "is_answer_handoff_token",
    "is_replay_case_token",
    "prepare_replay_request",
    "put_answer_handoff",
    "put_replay_case_handoff",
    "replay_case_handoff_metadata",
    "replay_case_metadata",
]
