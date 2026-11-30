"""Typed, serializable state carried by the LangGraph orchestration layer."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any, Literal, Mapping, TypedDict
from uuid import uuid4


GRAPH_SCHEMA_VERSION = "a1-langgraph.v1"
# This is intentionally separate from ``GRAPH_SCHEMA_VERSION``.  The schema
# describes the checkpoint envelope; the engine marker proves that an
# evaluation observation came from the supported compiled graph boundary.
GRAPH_ENGINE_ID = "compiled_langgraph:socionics_a1"
GRAPH_RESULT_SCHEMA_VERSION = "a1-langgraph-result.v1"
GRAPH_AUDIT_SCHEMA_VERSION = "a1-evaluation-audit.v1"
ANSWER_SUBMISSION_SCHEMA_VERSION = "a1-answer-submission.v1"
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


@dataclass(frozen=True, slots=True)
class GraphIdentity:
    """Behavior identity that must match before a thread can resume."""

    run_id: str
    respondent_id: str
    protocol_version: str
    question_bank_version: str
    question_bank_digest: str
    model_version: str
    policy_name: str
    policy_version: str
    policy_digest: str
    tool_schema_digest: str
    graph_schema_version: str = GRAPH_SCHEMA_VERSION

    def __post_init__(self) -> None:
        for name in ("run_id", "respondent_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
                raise ValueError(f"invalid graph identity {name}")
        for name in (
            "protocol_version", "question_bank_version", "question_bank_digest",
            "model_version", "policy_name", "policy_version", "policy_digest",
            "tool_schema_digest", "graph_schema_version",
        ):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(f"graph identity {name} is required")

    def to_dict(self) -> dict[str, str]:
        return {name: str(getattr(self, name)) for name in self.__dataclass_fields__}

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "GraphIdentity":
        if not isinstance(value, Mapping):
            raise ValueError("graph identity must be an object")
        return cls(**{name: value.get(name) for name in cls.__dataclass_fields__})

    @property
    def digest(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class AnswerSubmission:
    """Versioned respondent answer envelope used by remote transports.

    ``answer`` is intentionally a transport-only field.  The graph adapter
    may use it while processing an interrupt, but graph checkpoints and safe
    event projections retain only the durable IDs in :meth:`safe_dict`.

    ``thread_id``/``run_id`` and ``identity_digest`` are optional transport
    bindings.  A Web client may send them when it has the values; when they
    are omitted, the server derives and validates the binding from the saved
    interrupt and graph identity.  Keeping these fields in the envelope lets
    a caller fail closed when it accidentally sends an answer from another
    thread without making respondent text part of the durable contract.

    The durable receipt uses ``submission_id`` together with ``question_id``
    as its idempotency key.  Reusing an ID for the same question is accepted
    as an idempotent retry even if the raw answer differs: the answer and an
    answer digest are intentionally not persisted, so the runtime cannot
    compare those two payloads.  Reusing an ID for a different question is a
    stable ``submission_id_conflict`` error.
    """

    question_id: str
    submission_id: str
    answer: str
    schema_version: str = ANSWER_SUBMISSION_SCHEMA_VERSION
    thread_id: str | None = None
    run_id: str | None = None
    identity_digest: str | None = None

    def __post_init__(self) -> None:
        if self.schema_version != ANSWER_SUBMISSION_SCHEMA_VERSION:
            raise ValueError("unsupported answer submission schema")
        for name in ("question_id", "submission_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
                raise ValueError(f"invalid answer submission {name}")
        if not isinstance(self.answer, str) or not self.answer.strip():
            raise ValueError("answer must not be empty")
        # A malformed request should not be allowed to make an unbounded
        # transient provider input.  This is deliberately generous for the
        # CLI's multiline draft while still putting a transport upper bound
        # in place.
        if len(self.answer) > 1_000_000:
            raise ValueError("answer is too large")
        for name in ("thread_id", "run_id"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value)
            ):
                raise ValueError(f"invalid answer submission {name}")
        if self.identity_digest is not None and (
            not isinstance(self.identity_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.identity_digest)
        ):
            raise ValueError("invalid answer submission identity digest")

    @property
    def version(self) -> str:
        """Compatibility accessor for clients that call the field ``version``."""

        return self.schema_version

    def to_dict(self, *, include_answer: bool = True) -> dict[str, Any]:
        value: dict[str, Any] = {
            "schema_version": self.schema_version,
            "question_id": self.question_id,
            "submission_id": self.submission_id,
        }
        if include_answer:
            value["answer"] = self.answer
        for name in ("thread_id", "run_id", "identity_digest"):
            child = getattr(self, name)
            if child is not None:
                value[name] = child
        return value

    def safe_dict(self) -> dict[str, Any]:
        """Return the checkpoint/event-safe portion of this submission."""

        return self.to_dict(include_answer=False)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "AnswerSubmission":
        if not isinstance(value, Mapping):
            raise ValueError("answer submission must be an object")
        version = value.get("schema_version", value.get("version"))
        if version is None:
            raise ValueError("answer submission schema_version is required")
        return cls(
            question_id=value.get("question_id"),
            submission_id=value.get("submission_id"),
            answer=value.get("answer"),
            schema_version=version,
            thread_id=value.get("thread_id"),
            run_id=value.get("run_id"),
            identity_digest=value.get("identity_digest"),
        )

    @classmethod
    def from_value(
        cls,
        value: Any,
        *,
        allow_legacy_string: bool = False,
        current_question_id: str | None = None,
        submission_id: str | None = None,
        thread_id: str | None = None,
        run_id: str | None = None,
        identity_digest: str | None = None,
    ) -> "AnswerSubmission":
        """Parse a structured value, or a deliberately local-only string.

        A bare string is never accepted by the remote/server contract.  The
        local runtime sets ``allow_legacy_string`` and supplies the current
        interrupt question so its compatibility wrapper still emits the
        same structured envelope before invoking the graph.
        """

        if isinstance(value, cls):
            return value
        if isinstance(value, Mapping):
            return cls.from_mapping(value)
        if allow_legacy_string and isinstance(value, str):
            if not current_question_id:
                raise ValueError("current answer question is required")
            if submission_id is None:
                # Never derive an identifier from respondent prose.  A random
                # nonce avoids dictionary-testable answer hashes and remains
                # safe to persist if the caller retries the same envelope.
                submission_id = f"sub_{uuid4().hex}"
            return cls(
                question_id=current_question_id,
                submission_id=submission_id,
                answer=value,
                thread_id=thread_id,
                run_id=run_id,
                identity_digest=identity_digest,
            )
        raise ValueError("answer submission must be a versioned object")


class GraphEvent(TypedDict, total=False):
    """Safe lifecycle event shared by CLI and future HTTP/SSE clients."""

    kind: str
    phase: str
    status: str
    message: str
    error_code: str


class GraphState(TypedDict, total=False):
    """Checkpointable envelope around a domain run.

    ``request`` is intentionally a private operational field. It is never
    rendered as a safe result or emitted as a progress event. Dependencies
    such as adapters and stores are closure-injected into graph nodes and are
    therefore not part of this state.
    """

    graph_schema_version: str
    graph_provenance: dict[str, str]
    thread_id: str
    run_id: str
    status: Literal["pending", "running", "paused", "completed", "failed"]
    phase: str
    request: dict[str, Any]
    identity: dict[str, str]
    identity_digest: str
    result: dict[str, Any]
    domain_checkpoint: dict[str, Any]
    error_code: str
    error_message: str
    events: list[GraphEvent]
    # The graph-phase fields make the orchestration lifecycle visible without
    # putting provider SDK objects in a checkpoint.  ``execution_result`` and
    # ``execution_checkpoint`` are short-lived hand-off fields between the
    # domain call, normalization, and persistence nodes; the persistence node
    # clears them before a paused/terminal state is returned.
    node: str
    orchestration_phase: str
    execution_result: dict[str, Any]
    execution_checkpoint: dict[str, Any]
    normalized_result: dict[str, Any]
    answer_ingested: bool
    resume_without_answer: bool
    # Safe durable receipt metadata for Web idempotency.  The answer text is
    # intentionally absent; only the question/submission IDs are retained.
    answer_submission_history: list[dict[str, str]]
    pending_answer_submission: dict[str, str]
    # Durable orchestration markers for the extracted live single-turn path.
    # Provider request bodies and answer text deliberately do not belong here.
    provider_attempt: int
    provider_error_code: str
    provider_retryable: bool
    orchestration_outcome: str
    decision_repair_attempt: int
    pending_tool_call: dict[str, Any]
    pending_tool_calls: list[dict[str, Any]]
    action_valid: bool
    validation_result: dict[str, Any]
    last_tool_results: list[dict[str, Any]]
    # Evaluator-only, privacy-safe audit of provider opportunities.  Entries
    # contain tool names/statuses/IDs and booleans only; raw arguments and
    # argument digests never cross the graph boundary.
    evaluation_audit: list[dict[str, Any]]


def safe_event(kind: str, *, phase: str = "", status: str = "", message: str = "", error_code: str = "") -> GraphEvent:
    event: GraphEvent = {"kind": kind}
    if phase:
        event["phase"] = phase
    if status:
        event["status"] = status
    if message:
        event["message"] = message
    if error_code:
        event["error_code"] = error_code
    return event


__all__ = [
    "ANSWER_SUBMISSION_SCHEMA_VERSION",
    "GRAPH_AUDIT_SCHEMA_VERSION",
    "GRAPH_ENGINE_ID",
    "GRAPH_RESULT_SCHEMA_VERSION",
    "GRAPH_SCHEMA_VERSION",
    "AnswerSubmission",
    "GraphEvent",
    "GraphIdentity",
    "GraphState",
    "safe_event",
]
